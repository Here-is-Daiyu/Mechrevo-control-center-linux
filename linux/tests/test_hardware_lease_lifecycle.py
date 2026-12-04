from __future__ import annotations

import signal
import sys
import threading
import time
import unittest
from pathlib import Path


USERSPACE = Path(__file__).resolve().parents[1] / "userspace"
sys.path.insert(0, str(USERSPACE))

from mechrevo_cc.backend import SUPPORT_EXPLICIT_LEASE_END  # noqa: E402
from mechrevo_cc.hardware_lease import (  # noqa: E402
    CANCELLED_EXIT_CODE,
    HANDLED_SIGNALS,
    HardwareTransactionError,
    LeaseBusyError,
    LeaseClosedError,
    LeaseCoordinator,
    run_hardware_lease,
    signal_cancellation,
)


def state(mode: str = "balanced") -> dict[str, object]:
    return {
        "writes_enabled": True,
        "supported": SUPPORT_EXPLICIT_LEASE_END,
        "mode": mode,
    }


class FakeBackend:
    def __init__(self, snapshots: list[dict[str, object]]) -> None:
        self.snapshots = list(snapshots)
        self.heartbeats = 0
        self.end_calls = 0

    def __enter__(self) -> "FakeBackend":
        return self

    def __exit__(self, *_arguments: object) -> None:
        return None

    def snapshot(self) -> dict[str, object]:
        if not self.snapshots:
            raise AssertionError("unexpected snapshot")
        return self.snapshots.pop(0)

    def heartbeat(self) -> None:
        self.heartbeats += 1

    def end_lease(self) -> None:
        self.end_calls += 1


class HardwareLeaseLifecycleTests(unittest.TestCase):
    def test_signal_scope_requests_cancel_and_restores_every_handler(self) -> None:
        previous = {
            handled_signal: signal.getsignal(handled_signal)
            for handled_signal in HANDLED_SIGNALS
        }
        cancel = threading.Event()

        with signal_cancellation(cancel):
            installed = signal.getsignal(signal.SIGTERM)
            self.assertIsNot(installed, previous[signal.SIGTERM])
            self.assertTrue(callable(installed))
            installed(signal.SIGTERM, None)  # type: ignore[operator]
            self.assertTrue(cancel.is_set())

        self.assertEqual(
            {
                handled_signal: signal.getsignal(handled_signal)
                for handled_signal in HANDLED_SIGNALS
            },
            previous,
        )

    def test_coordinator_rejects_concurrent_request_without_queueing(self) -> None:
        coordinator = LeaseCoordinator()
        entered = threading.Event()
        release = threading.Event()

        def active(_cancel: threading.Event) -> None:
            entered.set()
            if not release.wait(1):
                raise TimeoutError("test active lease was not released")

        running = threading.Thread(
            target=lambda: coordinator.run("set-fixed-mode", active)
        )
        running.start()
        self.assertTrue(entered.wait(1))
        with self.assertRaisesRegex(LeaseBusyError, "not queued"):
            coordinator.run("set-logo", lambda _cancel: None)
        self.assertEqual(
            coordinator.status()["operation"], "set-fixed-mode"
        )
        release.set()
        running.join(1)

        self.assertFalse(running.is_alive())
        self.assertFalse(coordinator.status()["active"])

    def test_close_cancels_then_waits_for_active_action_to_drain(self) -> None:
        coordinator = LeaseCoordinator()
        entered = threading.Event()
        cancelled = threading.Event()
        release = threading.Event()

        def active(cancel: threading.Event) -> None:
            entered.set()
            if not cancel.wait(1):
                raise TimeoutError("coordinator close did not request cancel")
            cancelled.set()
            if not release.wait(1):
                raise TimeoutError("test active action was not released")

        running = threading.Thread(
            target=lambda: coordinator.run("set-fan-boost", active)
        )
        running.start()
        self.assertTrue(entered.wait(1))
        closed = threading.Event()
        closing = threading.Thread(
            target=lambda: (coordinator.close(), closed.set())
        )
        closing.start()
        self.assertTrue(cancelled.wait(1))
        time.sleep(0.025)
        self.assertFalse(closed.is_set())
        release.set()
        running.join(1)
        closing.join(1)

        self.assertTrue(closed.is_set())
        self.assertFalse(running.is_alive())
        self.assertFalse(closing.is_alive())
        with self.assertRaises(LeaseClosedError):
            coordinator.run("set-logo", lambda _cancel: None)

    def test_cancelled_active_lease_wakes_and_confirms_rollback(self) -> None:
        backend = FakeBackend([
            state(),
            state("turbo"),
            state(),
        ])
        cancel = threading.Event()
        active = threading.Event()
        events: list[dict[str, object]] = []
        result: list[int] = []

        def emit(event: dict[str, object]) -> None:
            events.append(event)
            if event.get("event") == "lease-active":
                active.set()

        running = threading.Thread(
            target=lambda: result.append(run_hardware_lease(
                duration_seconds=300,
                event={"operation": "set-fixed-mode"},
                apply=lambda _backend, _before: None,
                backend_factory=lambda: backend,
                snapshot_reader=lambda current: current.snapshot(),
                restore_view=lambda snapshot: {"mode": snapshot["mode"]},
                emit=emit,
                refuse=lambda message: self.fail(message),
                cancel=cancel,
            ))
        )
        running.start()
        self.assertTrue(active.wait(1))
        cancel.set()
        running.join(1)

        self.assertFalse(running.is_alive())
        self.assertEqual(result, [CANCELLED_EXIT_CODE])
        self.assertEqual(backend.end_calls, 1)
        ended = [
            event for event in events if event.get("event") == "lease-end"
        ]
        self.assertEqual(len(ended), 1)
        self.assertEqual(ended[0]["termination"], "cancelled")
        self.assertFalse(ended[0]["operation_succeeded"])
        self.assertTrue(ended[0]["rollback_confirmed"])

    def test_cancel_during_active_event_is_not_mislabeled_deadline(self) -> None:
        backend = FakeBackend([
            state(),
            state("turbo"),
            state(),
        ])
        cancel = threading.Event()
        events: list[dict[str, object]] = []

        def emit(event: dict[str, object]) -> None:
            events.append(event)
            if event.get("event") == "lease-active":
                cancel.set()

        result = run_hardware_lease(
            duration_seconds=300,
            event={"operation": "set-fixed-mode"},
            apply=lambda _backend, _before: None,
            backend_factory=lambda: backend,
            snapshot_reader=lambda current: current.snapshot(),
            restore_view=lambda snapshot: {"mode": snapshot["mode"]},
            emit=emit,
            refuse=lambda message: self.fail(message),
            cancel=cancel,
        )

        self.assertEqual(result, CANCELLED_EXIT_CODE)
        self.assertEqual(backend.heartbeats, 0)
        ended = [
            event for event in events if event.get("event") == "lease-end"
        ]
        self.assertEqual(len(ended), 1)
        self.assertEqual(ended[0]["termination"], "cancelled")
        self.assertFalse(ended[0]["operation_succeeded"])

    def test_cancel_racing_deadline_observation_wins_terminal_status(self) -> None:
        backend = FakeBackend([
            state(),
            state("turbo"),
            state(),
        ])
        cancel = threading.Event()
        events: list[dict[str, object]] = []
        clock_calls = 0

        def monotonic() -> float:
            nonlocal clock_calls
            clock_calls += 1
            if clock_calls == 1:
                return 100.0
            cancel.set()
            return 105.0

        result = run_hardware_lease(
            duration_seconds=5,
            event={"operation": "set-fixed-mode"},
            apply=lambda _backend, _before: None,
            backend_factory=lambda: backend,
            snapshot_reader=lambda current: current.snapshot(),
            restore_view=lambda snapshot: {"mode": snapshot["mode"]},
            emit=events.append,
            refuse=lambda message: self.fail(message),
            cancel=cancel,
            monotonic=monotonic,
        )

        self.assertEqual(result, CANCELLED_EXIT_CODE)
        self.assertEqual(backend.heartbeats, 0)
        ended = [
            event for event in events if event.get("event") == "lease-end"
        ]
        self.assertEqual(len(ended), 1)
        self.assertEqual(ended[0]["termination"], "cancelled")
        self.assertFalse(ended[0]["operation_succeeded"])

    def test_cancel_during_pre_heartbeat_clock_skips_heartbeat(self) -> None:
        backend = FakeBackend([
            state(),
            state("turbo"),
            state(),
        ])
        cancel = threading.Event()
        events: list[dict[str, object]] = []
        clock_calls = 0

        def monotonic() -> float:
            nonlocal clock_calls
            clock_calls += 1
            if clock_calls == 1:
                return 100.0
            cancel.set()
            return 101.0

        result = run_hardware_lease(
            duration_seconds=300,
            event={"operation": "set-fixed-mode"},
            apply=lambda _backend, _before: None,
            backend_factory=lambda: backend,
            snapshot_reader=lambda current: current.snapshot(),
            restore_view=lambda snapshot: {"mode": snapshot["mode"]},
            emit=events.append,
            refuse=lambda message: self.fail(message),
            cancel=cancel,
            monotonic=monotonic,
        )

        self.assertEqual(result, CANCELLED_EXIT_CODE)
        self.assertEqual(backend.heartbeats, 0)
        self.assertEqual(backend.end_calls, 1)
        ended = [
            event for event in events if event.get("event") == "lease-end"
        ]
        self.assertEqual(len(ended), 1)
        self.assertEqual(ended[0]["termination"], "cancelled")
        self.assertFalse(ended[0]["operation_succeeded"])
        self.assertTrue(ended[0]["rollback_confirmed"])

    def test_cancel_during_apply_skips_new_active_observation(self) -> None:
        backend = FakeBackend([
            state(),
            state(),
        ])
        cancel = threading.Event()
        events: list[dict[str, object]] = []

        def apply(_backend: FakeBackend, _before: dict[str, object]) -> None:
            cancel.set()

        result = run_hardware_lease(
            duration_seconds=300,
            event={"operation": "set-logo"},
            apply=apply,
            backend_factory=lambda: backend,
            snapshot_reader=lambda current: current.snapshot(),
            restore_view=lambda snapshot: {"mode": snapshot["mode"]},
            emit=events.append,
            refuse=lambda message: self.fail(message),
            cancel=cancel,
        )

        self.assertEqual(result, CANCELLED_EXIT_CODE)
        self.assertEqual(backend.end_calls, 1)
        self.assertFalse(any(
            event.get("event") in {"lease-active", "lease-monitor"}
            for event in events
        ))
        ended = [
            event for event in events if event.get("event") == "lease-end"
        ]
        self.assertEqual(len(ended), 1)
        self.assertEqual(ended[0]["termination"], "cancelled")
        self.assertTrue(ended[0]["rollback_confirmed"])

    def test_cancel_during_active_preparation_never_publishes_active(self) -> None:
        for stage in ("clock", "snapshot", "monitor", "monitor-event"):
            with self.subTest(stage=stage):
                backend = FakeBackend([
                    state(),
                    *([] if stage == "clock" else [state("turbo")]),
                    state(),
                ])
                cancel = threading.Event()
                events: list[dict[str, object]] = []
                snapshot_calls = 0

                def read_snapshot(current: FakeBackend) -> dict[str, object]:
                    nonlocal snapshot_calls
                    snapshot_calls += 1
                    snapshot = current.snapshot()
                    if stage == "snapshot" and snapshot_calls == 2:
                        cancel.set()
                    return snapshot

                def monotonic() -> float:
                    if stage == "clock":
                        cancel.set()
                    return 100.0

                def monitor(
                    _before: dict[str, object], _active: dict[str, object]
                ) -> dict[str, object]:
                    if stage == "monitor":
                        cancel.set()
                    return {"blockers": []}

                def emit(event: dict[str, object]) -> None:
                    events.append(event)
                    if (
                        stage == "monitor-event"
                        and event.get("event") == "lease-monitor"
                    ):
                        cancel.set()

                result = run_hardware_lease(
                    duration_seconds=300,
                    event={"operation": "set-fixed-mode"},
                    apply=lambda _backend, _before: None,
                    backend_factory=lambda: backend,
                    snapshot_reader=read_snapshot,
                    restore_view=lambda snapshot: {"mode": snapshot["mode"]},
                    emit=emit,
                    refuse=lambda message: self.fail(message),
                    cancel=cancel,
                    monitor=monitor,
                    monotonic=monotonic,
                )

                self.assertEqual(result, CANCELLED_EXIT_CODE)
                self.assertEqual(backend.end_calls, 1)
                self.assertFalse(any(
                    event.get("event") == "lease-active"
                    for event in events
                ))
                monitors = [
                    event for event in events
                    if event.get("event") == "lease-monitor"
                ]
                self.assertEqual(len(monitors), int(stage == "monitor-event"))
                ended = [
                    event for event in events
                    if event.get("event") == "lease-end"
                ]
                self.assertEqual(len(ended), 1)
                self.assertEqual(ended[0]["termination"], "cancelled")
                self.assertFalse(ended[0]["operation_succeeded"])
                self.assertTrue(ended[0]["rollback_confirmed"])

    def test_operation_failure_records_confirmed_terminal_rollback(self) -> None:
        backend = FakeBackend([state(), state()])
        events: list[dict[str, object]] = []
        operation_error = RuntimeError("apply failed after a partial write")

        def fail_apply(
            _backend: FakeBackend, _before: dict[str, object]
        ) -> None:
            raise operation_error

        with self.assertRaises(RuntimeError) as raised:
            run_hardware_lease(
                duration_seconds=5,
                event={"operation": "set-logo"},
                apply=fail_apply,
                backend_factory=lambda: backend,
                snapshot_reader=lambda current: current.snapshot(),
                restore_view=lambda snapshot: {"mode": snapshot["mode"]},
                emit=events.append,
                refuse=lambda message: self.fail(message),
                cancel=threading.Event(),
            )

        self.assertIs(raised.exception, operation_error)
        self.assertEqual(backend.end_calls, 1)
        ended = [
            event for event in events if event.get("event") == "lease-end"
        ]
        self.assertEqual(len(ended), 1)
        self.assertEqual(ended[0]["termination"], "operation-error")
        self.assertFalse(ended[0]["operation_succeeded"])
        self.assertTrue(ended[0]["rollback_confirmed"])
        self.assertEqual(ended[0]["restored"], state())

    def test_terminal_sink_failure_does_not_replace_operation_error(self) -> None:
        backend = FakeBackend([state(), state()])
        operation_error = RuntimeError("original operation failure")

        def fail_apply(
            _backend: FakeBackend, _before: dict[str, object]
        ) -> None:
            raise operation_error

        def emit(event: dict[str, object]) -> None:
            if event.get("event") == "lease-end":
                raise OSError("evidence sink unavailable")

        with self.assertRaises(RuntimeError) as raised:
            run_hardware_lease(
                duration_seconds=5,
                event={"operation": "set-logo"},
                apply=fail_apply,
                backend_factory=lambda: backend,
                snapshot_reader=lambda current: current.snapshot(),
                restore_view=lambda snapshot: {"mode": snapshot["mode"]},
                emit=emit,
                refuse=lambda message: self.fail(message),
                cancel=threading.Event(),
            )

        self.assertIs(raised.exception, operation_error)
        self.assertTrue(any(
            "terminal lease evidence could not be emitted" in note
            for note in getattr(raised.exception, "__notes__", [])
        ))

    def test_rollback_failure_records_terminal_failure(self) -> None:
        class RollbackFailureBackend(FakeBackend):
            def end_lease(self) -> None:
                self.end_calls += 1
                raise OSError("kernel lease-end failed")

        backend = RollbackFailureBackend([state(), state("turbo")])
        cancel = threading.Event()
        events: list[dict[str, object]] = []

        def emit(event: dict[str, object]) -> None:
            events.append(event)
            if event.get("event") == "lease-active":
                cancel.set()

        with self.assertRaisesRegex(
            HardwareTransactionError, "synchronous rollback failed"
        ):
            run_hardware_lease(
                duration_seconds=300,
                event={"operation": "set-fixed-mode"},
                apply=lambda _backend, _before: None,
                backend_factory=lambda: backend,
                snapshot_reader=lambda current: current.snapshot(),
                restore_view=lambda snapshot: {"mode": snapshot["mode"]},
                emit=emit,
                refuse=lambda message: self.fail(message),
                cancel=cancel,
            )

        ended = [
            event for event in events if event.get("event") == "lease-end"
        ]
        self.assertEqual(len(ended), 1)
        self.assertEqual(ended[0]["termination"], "cancelled")
        self.assertFalse(ended[0]["operation_succeeded"])
        self.assertFalse(ended[0]["rollback_confirmed"])
        self.assertIn("kernel lease-end failed", ended[0]["rollback_error"])

    def test_restore_mismatch_records_named_terminal_difference(self) -> None:
        backend = FakeBackend([
            state(),
            state("turbo"),
            state("office"),
        ])
        cancel = threading.Event()
        events: list[dict[str, object]] = []

        def emit(event: dict[str, object]) -> None:
            events.append(event)
            if event.get("event") == "lease-active":
                cancel.set()

        with self.assertRaisesRegex(
            HardwareTransactionError, "named state differs"
        ):
            run_hardware_lease(
                duration_seconds=300,
                event={"operation": "set-fixed-mode"},
                apply=lambda _backend, _before: None,
                backend_factory=lambda: backend,
                snapshot_reader=lambda current: current.snapshot(),
                restore_view=lambda snapshot: {"mode": snapshot["mode"]},
                emit=emit,
                refuse=lambda message: self.fail(message),
                cancel=cancel,
            )

        ended = [
            event for event in events if event.get("event") == "lease-end"
        ]
        self.assertEqual(len(ended), 1)
        self.assertFalse(ended[0]["rollback_confirmed"])
        self.assertEqual(
            ended[0]["mismatches"],
            {"mode": {"before": "balanced", "restored": "office"}},
        )

    def test_cancellation_before_start_never_opens_backend(self) -> None:
        cancel = threading.Event()
        cancel.set()
        applied = False
        backend_opened = False

        def apply(_backend: object, _before: dict[str, object]) -> None:
            nonlocal applied
            applied = True

        def backend_factory() -> FakeBackend:
            nonlocal backend_opened
            backend_opened = True
            return FakeBackend([state()])

        with self.assertRaisesRegex(
            HardwareTransactionError, "cancelled before opening"
        ):
            run_hardware_lease(
                duration_seconds=5,
                event={"operation": "set-logo"},
                apply=apply,  # type: ignore[arg-type]
                backend_factory=backend_factory,
                snapshot_reader=lambda current: current.snapshot(),
                restore_view=lambda snapshot: snapshot,
                emit=lambda _event: None,
                refuse=lambda message: self.fail(message),
                cancel=cancel,
            )

        self.assertFalse(applied)
        self.assertFalse(backend_opened)


if __name__ == "__main__":
    unittest.main()
