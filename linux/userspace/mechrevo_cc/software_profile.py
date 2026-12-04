"""Temporary standard-Linux performance profiles for this machine."""

from __future__ import annotations

import subprocess
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .hardware_lease import CANCELLED_EXIT_CODE, emit_terminal_event
from .profile_sync import (
    PROFILE_SYNC_LOCK_PATHS,
    ProfileSyncError,
    process_locks,
)


CPUFREQ_ROOT = Path("/sys/devices/system/cpu/cpufreq")
LEGACY_SYNC_PROCESS_MARKERS = (
    "mechrevo-power-profile-sync",
    "mechrevo_power_profile_sync.py",
)
INTEGRATED_SYNC_PROCESS_MARKERS = (
    "mechrevo-control-center-service",
    "-m mechrevo_cc.service",
)
PROFILE_TARGETS = {
    "office": {"power_profile": "power-saver", "epp": "power"},
    "balanced": {"power_profile": "balanced", "epp": "balance_performance"},
    "turbo": {"power_profile": "performance", "epp": "performance"},
}


class SoftwareProfileError(RuntimeError):
    """A standard Linux profile cannot be applied or restored safely."""


@dataclass(frozen=True)
class SoftwareProfileSnapshot:
    power_profile: str
    epp: dict[str, str]


@contextmanager
def software_profile_lease_lock(
    paths: tuple[Path, ...] = PROFILE_SYNC_LOCK_PATHS,
) -> Iterator[None]:
    """Exclude every profile synchronizer and competing temporary lease."""

    try:
        with process_locks(paths):
            yield
    except ProfileSyncError as error:
        raise SoftwareProfileError(
            f"cannot acquire exclusive software profile lease: {error}"
        ) from error


def legacy_sync_processes(proc_root: Path = Path("/proc")) -> list[dict[str, Any]]:
    result = []
    for process in sorted(proc_root.glob("[0-9]*"), key=lambda path: int(path.name)):
        try:
            command = (process / "cmdline").read_bytes().replace(b"\0", b" ").decode(
                "utf-8", "replace"
            ).strip()
        except OSError:
            continue
        if command and any(marker in command for marker in LEGACY_SYNC_PROCESS_MARKERS):
            result.append({"pid": int(process.name), "command": command})
    return result


def profile_sync_processes(proc_root: Path = Path("/proc")) -> list[dict[str, Any]]:
    """Return every legacy or integrated synchronizer that can race a lease."""

    result = []
    markers = LEGACY_SYNC_PROCESS_MARKERS + INTEGRATED_SYNC_PROCESS_MARKERS
    for process in sorted(proc_root.glob("[0-9]*"), key=lambda path: int(path.name)):
        try:
            command = (process / "cmdline").read_bytes().replace(b"\0", b" ").decode(
                "utf-8", "replace"
            ).strip()
        except OSError:
            continue
        if command and any(marker in command for marker in markers):
            result.append({"pid": int(process.name), "command": command})
    return result


def software_profile_plan(profile: str) -> dict[str, Any]:
    if profile not in PROFILE_TARGETS:
        raise SoftwareProfileError(
            f"profile: expected office, balanced or turbo, got {profile}"
        )
    target = PROFILE_TARGETS[profile]
    return {
        "profile": profile,
        "scope": "standard Linux software policy only",
        "target": dict(target),
        "interfaces": [
            "powerprofilesctl set <power_profile>",
            "/sys/devices/system/cpu/cpufreq/policy*/"
            "energy_performance_preference",
        ],
        "excluded": [
            "OEM EC mode and CPU SPL/sPPT/fPPT/TCC",
            "OEM cTGP/Dynamic Boost and fan tables",
            "physical MUX or iGPU Eco firmware state",
        ],
        "conflict_check": (
            "hold both current and legacy profile-sync locks across snapshot, "
            "apply, monitoring, and restore; also reject uncooperative sync "
            "processes discovered in /proc"
        ),
        "notice": "dry-run only; no system or firmware setting was changed",
    }


class SoftwareProfileBackend:
    def __init__(
        self,
        *,
        cpufreq_root: Path = CPUFREQ_ROOT,
        runner: Callable[..., Any] = subprocess.run,
        proc_root: Path = Path("/proc"),
    ) -> None:
        self._cpufreq_root = cpufreq_root
        self._runner = runner
        self._proc_root = proc_root
        self._lease_paths: set[str] | None = None

    def conflicts(self) -> list[dict[str, Any]]:
        return profile_sync_processes(self._proc_root)

    def _run_powerprofilesctl(self, *arguments: str) -> str:
        try:
            result = self._runner(
                ["powerprofilesctl", *arguments],
                check=False,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=10,
            )
        except (FileNotFoundError, subprocess.TimeoutExpired) as error:
            raise SoftwareProfileError(f"powerprofilesctl unavailable: {error}") from error
        if result.returncode:
            detail = result.stderr.strip() or f"exit status {result.returncode}"
            raise SoftwareProfileError(f"powerprofilesctl {' '.join(arguments)}: {detail}")
        return result.stdout.strip()

    def _epp_paths(self) -> list[Path]:
        return sorted(
            self._cpufreq_root.glob("policy*/energy_performance_preference")
        )

    @staticmethod
    def _read(path: Path) -> str:
        try:
            return path.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeError) as error:
            raise SoftwareProfileError(f"cannot read {path}: {error}") from error

    @classmethod
    def _write_verified(cls, path: Path, value: str) -> None:
        available_path = path.with_name("energy_performance_available_preferences")
        available = cls._read(available_path).split()
        if value not in available:
            raise SoftwareProfileError(
                f"{path.parent.name}: EPP {value!r} is unavailable; "
                f"available: {', '.join(available)}"
            )
        try:
            path.write_text(value, encoding="utf-8")
        except OSError as error:
            raise SoftwareProfileError(f"cannot write {path}: {error}") from error
        actual = cls._read(path)
        if actual != value:
            raise SoftwareProfileError(
                f"{path.parent.name}: EPP read-back is {actual!r}, expected {value!r}"
            )

    def snapshot(self) -> SoftwareProfileSnapshot:
        conflicts = self.conflicts()
        if conflicts:
            pids = ", ".join(str(value["pid"]) for value in conflicts)
            raise SoftwareProfileError(
                "a physical-key profile synchronizer is running "
                f"(PID {pids}); stop it before a temporary profile lease"
            )
        paths = self._epp_paths()
        if not paths:
            raise SoftwareProfileError("amd-pstate EPP policy files are unavailable")
        snapshot = SoftwareProfileSnapshot(
            power_profile=self._run_powerprofilesctl("get"),
            epp={str(path): self._read(path) for path in paths},
        )
        self._lease_paths = set(snapshot.epp)
        return snapshot

    def apply(self, profile: str) -> None:
        target = software_profile_plan(profile)["target"]
        paths = self._epp_paths()
        if not paths:
            raise SoftwareProfileError("amd-pstate EPP policy files are unavailable")
        for path in paths:
            available_path = path.with_name(
                "energy_performance_available_preferences"
            )
            available = self._read(available_path).split()
            if target["epp"] not in available:
                raise SoftwareProfileError(
                    f"{path.parent.name}: EPP {target['epp']!r} is unavailable; "
                    f"available: {', '.join(available)}"
                )
        for path in paths:
            self._write_verified(path, str(target["epp"]))
        self._run_powerprofilesctl("set", str(target["power_profile"]))
        changed_paths = self._epp_paths()
        if {str(path) for path in changed_paths} != {str(path) for path in paths}:
            raise SoftwareProfileError(
                "CPU policy set changed while applying the software profile"
            )
        for path in changed_paths:
            self._write_verified(path, str(target["epp"]))
        self.verify(profile)

    def verify(self, profile: str) -> None:
        target = software_profile_plan(profile)["target"]
        actual_profile = self._run_powerprofilesctl("get")
        if actual_profile != target["power_profile"]:
            raise SoftwareProfileError(
                f"power profile drifted to {actual_profile!r}; "
                f"expected {target['power_profile']!r}"
            )
        paths = self._epp_paths()
        if not paths:
            raise SoftwareProfileError("amd-pstate EPP policy files disappeared")
        if self._lease_paths is not None and \
                {str(path) for path in paths} != self._lease_paths:
            raise SoftwareProfileError("CPU policy set changed during the lease")
        for path in paths:
            actual = self._read(path)
            if actual != target["epp"]:
                raise SoftwareProfileError(
                    f"{path.parent.name}: EPP drifted to {actual!r}; "
                    f"expected {target['epp']!r}"
                )

    def restore(self, snapshot: SoftwareProfileSnapshot) -> None:
        errors = []
        current_paths = {str(path): path for path in self._epp_paths()}
        if set(current_paths) != set(snapshot.epp):
            errors.append(
                "CPU policy set changed during the lease; restoring all surviving "
                "original policies but full restoration cannot be confirmed"
            )
        try:
            self._run_powerprofilesctl("set", snapshot.power_profile)
        except SoftwareProfileError as error:
            errors.append(str(error))
        for name, value in snapshot.epp.items():
            path = current_paths.get(name)
            if path is None:
                continue
            try:
                self._write_verified(path, value)
            except SoftwareProfileError as error:
                errors.append(str(error))
        if errors:
            raise SoftwareProfileError("restore failed: " + "; ".join(errors))
        self._lease_paths = None


def run_software_profile_lease(
    *,
    profile: str,
    duration_seconds: float,
    backend: SoftwareProfileBackend,
    emit: Callable[[dict[str, object]], None],
    cancel: threading.Event,
    lock_paths: tuple[Path, ...] = PROFILE_SYNC_LOCK_PATHS,
    monotonic: Callable[[], float] = time.monotonic,
) -> int:
    """Apply one temporary standard-Linux profile under exclusive ownership."""

    if duration_seconds <= 0:
        raise ValueError("software profile lease duration must be positive")
    if cancel.is_set():
        raise SoftwareProfileError(
            "software profile lease was cancelled before acquiring ownership"
        )

    with software_profile_lease_lock(lock_paths):
        before = backend.snapshot()
        plan = software_profile_plan(profile)
        emit({
            "event": "software-profile-lease-start",
            "duration_seconds": duration_seconds,
            "profile": profile,
            "target": plan["target"],
            "before": {
                "power_profile": before.power_profile,
                "epp_policy_count": len(before.epp),
                "epp_values": sorted(set(before.epp.values())),
            },
            "notice": "standard Linux policy only; no OEM EC/EFI write",
        })

        apply_attempted = False
        operation_error: BaseException | None = None
        rollback_error: BaseException | None = None
        termination = "deadline"
        try:
            if cancel.is_set():
                termination = "cancelled-before-apply"
                raise SoftwareProfileError(
                    "software profile lease was cancelled before apply"
                )
            apply_attempted = True
            backend.apply(profile)
            if cancel.is_set():
                termination = "cancelled"
            else:
                active_started = monotonic()
                if cancel.is_set():
                    termination = "cancelled"
                else:
                    emit({
                        "event": "software-profile-lease-active",
                        "profile": profile,
                        "target": plan["target"],
                    })
                    deadline = active_started + duration_seconds
                    while True:
                        if cancel.is_set():
                            termination = "cancelled"
                            break
                        now = monotonic()
                        if now >= deadline:
                            termination = (
                                "cancelled" if cancel.is_set() else "deadline"
                            )
                            break
                        backend.verify(profile)
                        remaining = max(0.0, deadline - monotonic())
                        if cancel.wait(min(1.0, remaining)):
                            termination = "cancelled"
                            break
        except BaseException as error:
            operation_error = error
            if termination == "deadline":
                termination = "operation-error"
        finally:
            if apply_attempted:
                try:
                    backend.restore(before)
                except BaseException as error:
                    rollback_error = error

        def record_end(
            *,
            operation_succeeded: bool,
            restore_required: bool,
            restored: bool,
            primary_error: BaseException | None = None,
            restore_error: BaseException | None = None,
            notice: str | None = None,
        ) -> None:
            terminal: dict[str, object] = {
                "event": "software-profile-lease-end",
                "profile": profile,
                "termination": termination,
                "operation_succeeded": operation_succeeded,
                "apply_attempted": apply_attempted,
                "restore_required": restore_required,
                "restored": restored,
            }
            if operation_error is not None:
                terminal["operation_error"] = str(operation_error)
            if restore_error is not None:
                terminal["restore_error"] = str(restore_error)
            if notice is not None:
                terminal["notice"] = notice
            emit_terminal_event(
                emit=emit,
                event=terminal,
                primary_error=primary_error,
            )

        if rollback_error is not None:
            terminal_error = SoftwareProfileError(
                f"operation={operation_error!r}; software profile restore "
                f"failed: {rollback_error}"
            )
            record_end(
                operation_succeeded=False,
                restore_required=apply_attempted,
                restored=False,
                primary_error=terminal_error,
                restore_error=rollback_error,
            )
            raise terminal_error from rollback_error
        if not apply_attempted:
            terminal_error = operation_error or SoftwareProfileError(
                "software profile lease ended before an apply attempt"
            )
            record_end(
                operation_succeeded=False,
                restore_required=False,
                restored=False,
                primary_error=terminal_error,
                notice="no apply attempt; restore was not required",
            )
            raise terminal_error
        if operation_error is not None:
            record_end(
                operation_succeeded=False,
                restore_required=True,
                restored=True,
                primary_error=operation_error,
            )
            raise operation_error
        record_end(
            operation_succeeded=termination == "deadline",
            restore_required=True,
            restored=True,
            notice=(
                "operation was cancelled; the pre-write software profile "
                "was restored"
                if termination == "cancelled"
                else None
            ),
        )
    return CANCELLED_EXIT_CODE if termination == "cancelled" else 0
