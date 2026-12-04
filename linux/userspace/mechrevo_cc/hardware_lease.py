"""Shared lifecycle core for named, time-limited hardware transactions."""

from __future__ import annotations

import errno
import json
import signal
import threading
import time
from collections.abc import Callable, Mapping
from contextlib import contextmanager
from typing import Any, Protocol, TypeVar

from .backend import SUPPORT_EXPLICIT_LEASE_END


CANCELLED_EXIT_CODE = 130


class HardwareTransactionError(RuntimeError):
    """A guarded transaction or its synchronous rollback could not be confirmed."""


class LeaseBusyError(HardwareTransactionError):
    """Another named transaction already owns this process' lease slot."""


class LeaseClosedError(HardwareTransactionError):
    """The coordinator has entered its terminal closed state."""


class LeaseBackend(Protocol):
    def __enter__(self) -> "LeaseBackend": ...

    def __exit__(self, *_arguments: object) -> None: ...

    def snapshot(self) -> object: ...

    def heartbeat(self) -> None: ...

    def end_lease(self) -> None: ...


T = TypeVar("T")
BackendFactory = Callable[[], LeaseBackend]
SnapshotReader = Callable[[LeaseBackend], dict[str, object]]
RestoreView = Callable[[dict[str, object]], dict[str, object]]
EventSink = Callable[[dict[str, object]], None]
RefusalSink = Callable[[str], None]
Apply = Callable[[LeaseBackend, dict[str, object]], None]
Monitor = Callable[
    [dict[str, object], dict[str, object]], Mapping[str, object]
]
PreApply = Callable[[dict[str, object]], Mapping[str, object]]


def emit_terminal_event(
    *,
    emit: EventSink,
    event: Mapping[str, object],
    primary_error: BaseException | None = None,
) -> None:
    """Emit terminal evidence without hiding an existing transaction error."""

    try:
        emit(dict(event))
    except BaseException as emit_error:
        if primary_error is None:
            raise
        primary_error.add_note(
            "terminal lease evidence could not be emitted: "
            f"{emit_error!r}"
        )


class LeaseCoordinator:
    """Fail-fast, single-operation lifecycle for a future system broker.

    Operations are never queued: a request that arrives while another request
    is active receives a deterministic busy error. Closing is terminal, asks
    the active operation to cancel, and waits until its rollback path drains.
    """

    def __init__(self) -> None:
        self._condition = threading.Condition()
        self._closed = False
        self._active_operation: str | None = None
        self._active_generation = 0
        self._active_thread: int | None = None
        self._active_cancel: threading.Event | None = None

    def status(self) -> dict[str, object]:
        with self._condition:
            return {
                "closed": self._closed,
                "active": self._active_operation is not None,
                "operation": self._active_operation,
                "generation": self._active_generation,
                "cancellation_requested": bool(
                    self._active_cancel and self._active_cancel.is_set()
                ),
            }

    def run(
        self,
        operation: str,
        action: Callable[[threading.Event], T],
    ) -> T:
        if not operation:
            raise ValueError("lease operation name must not be empty")
        with self._condition:
            if self._closed:
                raise LeaseClosedError("hardware lease coordinator is closed")
            if self._active_operation is not None:
                raise LeaseBusyError(
                    "hardware lease is busy with "
                    f"{self._active_operation!r}; requests are not queued"
                )
            self._active_generation += 1
            generation = self._active_generation
            cancel = threading.Event()
            self._active_operation = operation
            self._active_thread = threading.get_ident()
            self._active_cancel = cancel
        try:
            return action(cancel)
        finally:
            with self._condition:
                if (
                    self._active_generation == generation
                    and self._active_thread == threading.get_ident()
                ):
                    self._active_operation = None
                    self._active_thread = None
                    self._active_cancel = None
                    self._condition.notify_all()

    def cancel_active(self) -> bool:
        with self._condition:
            if self._active_cancel is None:
                return False
            self._active_cancel.set()
            return True

    def close(self) -> None:
        with self._condition:
            if (
                self._active_operation is not None
                and self._active_thread == threading.get_ident()
            ):
                raise RuntimeError(
                    "active lease thread cannot wait for its own coordinator"
                )
            self._closed = True
            if self._active_cancel is not None:
                self._active_cancel.set()
            while self._active_operation is not None:
                self._condition.wait()


HANDLED_SIGNALS = (
    signal.SIGINT,
    signal.SIGTERM,
    signal.SIGHUP,
    signal.SIGQUIT,
)


@contextmanager
def signal_cancellation(cancel: threading.Event):
    """Translate process stop signals into cancellation and restore handlers."""

    if threading.current_thread() is not threading.main_thread():
        yield cancel
        return

    previous: dict[signal.Signals, Any] = {}

    def request_stop(_signum: int, _frame: object) -> None:
        cancel.set()

    try:
        for handled_signal in HANDLED_SIGNALS:
            previous[handled_signal] = signal.getsignal(handled_signal)
            signal.signal(handled_signal, request_stop)
        yield cancel
    finally:
        for handled_signal, old_handler in previous.items():
            # Do not overwrite a handler deliberately installed by code that
            # ran inside the scope.
            if signal.getsignal(handled_signal) is request_stop:
                signal.signal(handled_signal, old_handler)


def run_hardware_lease(
    *,
    duration_seconds: float,
    event: Mapping[str, object],
    apply: Apply,
    backend_factory: BackendFactory,
    snapshot_reader: SnapshotReader,
    restore_view: RestoreView,
    emit: EventSink,
    refuse: RefusalSink,
    cancel: threading.Event,
    monitor: Monitor | None = None,
    pre_apply: PreApply | None = None,
    monitor_interval_seconds: float = 1.0,
    monotonic: Callable[[], float] = time.monotonic,
) -> int:
    """Run one named operation and prove synchronous restoration."""

    if duration_seconds <= 0:
        raise ValueError("lease duration must be positive")
    if monitor_interval_seconds <= 0:
        raise ValueError("monitor interval must be positive")
    if cancel.is_set():
        raise HardwareTransactionError(
            "hardware lease was cancelled before opening the backend"
        )

    with backend_factory() as backend:
        before = snapshot_reader(backend)
        if not before["writes_enabled"]:
            refuse(
                "refusing hardware write: module write gate or project ID "
                "gate is closed"
            )
            return 2
        if not int(before["supported"]) & SUPPORT_EXPLICIT_LEASE_END:
            refuse(
                "refusing hardware write: kernel lacks synchronous lease-end "
                "rollback support"
            )
            return 2
        if pre_apply is not None:
            result = dict(pre_apply(before))
            emit({
                "event": "immediate-pre-write-preflight",
                "operation": event.get("operation"),
                **result,
            })
            if not result.get("ready"):
                refuse(
                    "refusing hardware write: immediate pre-write preflight "
                    "failed"
                )
                return 2

        emit({
            **dict(event),
            "event": "lease-start",
            "duration_seconds": duration_seconds,
            "before": before,
        })
        apply_attempted = False
        lease_active = False
        operation_error: BaseException | None = None
        rollback_error: BaseException | None = None
        restored: dict[str, object] | None = None
        termination = "deadline"

        def begin_active_phase() -> float | None:
            nonlocal termination
            monitor_started = monotonic()
            if cancel.is_set():
                termination = "cancelled"
                return None
            active = snapshot_reader(backend)
            if cancel.is_set():
                termination = "cancelled"
                return None
            if monitor is not None:
                monitor_result = dict(monitor(before, active))
                if cancel.is_set():
                    termination = "cancelled"
                    return None
                emit({
                    "event": "lease-monitor",
                    "operation": event.get("operation"),
                    "sample_index": 0,
                    "elapsed_seconds": 0.0,
                    "monitor_interval_seconds": monitor_interval_seconds,
                    **monitor_result,
                })
                blockers = monitor_result.get("blockers") or []
                if blockers:
                    raise HardwareTransactionError(
                        "; ".join(str(value) for value in blockers)
                    )
                if cancel.is_set():
                    termination = "cancelled"
                    return None
            emit({
                "event": "lease-active",
                "operation": event.get("operation"),
                "snapshot": active,
            })
            return monitor_started

        try:
            if cancel.is_set():
                termination = "cancelled-before-apply"
                raise HardwareTransactionError(
                    "hardware lease was cancelled before apply"
                )
            apply_attempted = True
            apply(backend, before)
            lease_active = True
            if cancel.is_set():
                termination = "cancelled"
            else:
                monitor_started = begin_active_phase()
                if monitor_started is not None:
                    deadline = monitor_started + duration_seconds
                    sample_index = 1
                    while True:
                        if cancel.is_set():
                            termination = "cancelled"
                            break
                        now = monotonic()
                        if now >= deadline:
                            # Linearize the terminal decision after observing time:
                            # cancellation that raced the clock read must not turn
                            # into a successful deadline outcome.
                            termination = (
                                "cancelled" if cancel.is_set() else "deadline"
                            )
                            break
                        if cancel.is_set():
                            termination = "cancelled"
                            break
                        backend.heartbeat()
                        if cancel.is_set():
                            termination = "cancelled"
                            break
                        if monitor is not None:
                            sample_time = monotonic()
                            if cancel.is_set():
                                termination = "cancelled"
                                break
                            live = snapshot_reader(backend)
                            if cancel.is_set():
                                termination = "cancelled"
                                break
                            monitor_result = dict(monitor(before, live))
                            if cancel.is_set():
                                termination = "cancelled"
                                break
                            emit({
                                "event": "lease-monitor",
                                "operation": event.get("operation"),
                                "sample_index": sample_index,
                                "elapsed_seconds": round(
                                    sample_time - monitor_started, 6
                                ),
                                "monitor_interval_seconds": monitor_interval_seconds,
                                **monitor_result,
                            })
                            sample_index += 1
                            blockers = monitor_result.get("blockers") or []
                            if blockers:
                                raise HardwareTransactionError(
                                    "; ".join(str(value) for value in blockers)
                                )
                            if cancel.is_set():
                                termination = "cancelled"
                                break
                        remaining = max(0.0, deadline - monotonic())
                        if cancel.wait(min(monitor_interval_seconds, remaining)):
                            termination = "cancelled"
                            break
        except BaseException as error:
            operation_error = error
            if termination == "deadline":
                termination = "operation-error"
        finally:
            if apply_attempted:
                try:
                    backend.end_lease()
                except OSError as error:
                    # A rejected apply that the kernel already rolled back
                    # never owns a lease; END_LEASE then returns EPERM.
                    if not (
                        operation_error is not None
                        and not lease_active
                        and error.errno == errno.EPERM
                    ):
                        rollback_error = error
                except Exception as error:
                    rollback_error = error
                if rollback_error is None:
                    try:
                        restored = snapshot_reader(backend)
                    except Exception as error:
                        rollback_error = error

        def record_end(
            *,
            operation_succeeded: bool,
            rollback_required: bool,
            rollback_confirmed: bool,
            primary_error: BaseException | None = None,
            terminal_error: BaseException | None = None,
            mismatches: Mapping[str, object] | None = None,
            notice: str | None = None,
        ) -> None:
            terminal: dict[str, object] = {
                "event": "lease-end",
                "operation": event.get("operation"),
                "termination": termination,
                "operation_succeeded": operation_succeeded,
                "apply_attempted": apply_attempted,
                "rollback_required": rollback_required,
                "rollback_confirmed": rollback_confirmed,
            }
            if operation_error is not None:
                terminal["operation_error"] = str(operation_error)
            if terminal_error is not None:
                terminal["rollback_error"] = str(terminal_error)
            if restored is not None:
                terminal["restored"] = restored
            if mismatches is not None:
                terminal["mismatches"] = dict(mismatches)
            if notice is not None:
                terminal["notice"] = notice
            emit_terminal_event(
                emit=emit,
                event=terminal,
                primary_error=primary_error,
            )

        if rollback_error is not None:
            terminal_error = HardwareTransactionError(
                f"operation={operation_error!r}; synchronous rollback failed: "
                f"{rollback_error}"
            )
            record_end(
                operation_succeeded=False,
                rollback_required=apply_attempted,
                rollback_confirmed=False,
                primary_error=terminal_error,
                terminal_error=rollback_error,
            )
            raise terminal_error from rollback_error
        if not apply_attempted:
            terminal_error = operation_error or HardwareTransactionError(
                "hardware lease ended before an apply attempt"
            )
            record_end(
                operation_succeeded=False,
                rollback_required=False,
                rollback_confirmed=False,
                primary_error=terminal_error,
                notice="no apply attempt; rollback was not required",
            )
            raise terminal_error
        if restored is None:
            terminal_error = HardwareTransactionError(
                "rollback completed without a snapshot"
            )
            record_end(
                operation_succeeded=False,
                rollback_required=True,
                rollback_confirmed=False,
                primary_error=terminal_error,
                terminal_error=terminal_error,
            )
            raise terminal_error
        try:
            before_view = restore_view(before)
            restored_view = restore_view(restored)
        except BaseException as error:
            terminal_error = HardwareTransactionError(
                f"cannot verify named state after rollback: {error}"
            )
            record_end(
                operation_succeeded=False,
                rollback_required=True,
                rollback_confirmed=False,
                primary_error=terminal_error,
                terminal_error=terminal_error,
            )
            raise terminal_error from error
        if restored_view != before_view:
            missing = "<missing>"
            mismatches = {
                name: {
                    "before": (
                        before_view[name] if name in before_view else missing
                    ),
                    "restored": (
                        restored_view[name]
                        if name in restored_view else missing
                    ),
                }
                for name in sorted(set(before_view) | set(restored_view))
                if (
                    name not in before_view
                    or name not in restored_view
                    or before_view[name] != restored_view[name]
                )
            }
            terminal_error = HardwareTransactionError(
                "kernel reported rollback success but named state differs: "
                + json.dumps(
                    mismatches, ensure_ascii=False, sort_keys=True
                )
            )
            record_end(
                operation_succeeded=False,
                rollback_required=True,
                rollback_confirmed=False,
                primary_error=terminal_error,
                terminal_error=terminal_error,
                mismatches=mismatches,
            )
            raise terminal_error
        if operation_error is not None:
            record_end(
                operation_succeeded=False,
                rollback_required=True,
                rollback_confirmed=True,
                primary_error=operation_error,
                notice=(
                    "kernel synchronously restored the pre-write snapshot "
                    "after an unsuccessful operation"
                ),
            )
            raise operation_error
        record_end(
            operation_succeeded=termination == "deadline",
            rollback_required=True,
            rollback_confirmed=True,
            notice=(
                "kernel synchronously restored the pre-write snapshot"
                if termination == "deadline"
                else "operation was cancelled; kernel synchronously restored "
                "the pre-write snapshot"
            ),
        )
    return CANCELLED_EXIT_CODE if termination == "cancelled" else 0
