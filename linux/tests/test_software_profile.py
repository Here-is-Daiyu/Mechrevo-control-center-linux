from __future__ import annotations

import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace


USERSPACE = Path(__file__).resolve().parents[1] / "userspace"
sys.path.insert(0, str(USERSPACE))

from mechrevo_cc.software_profile import (  # noqa: E402
    CANCELLED_EXIT_CODE,
    PROFILE_TARGETS,
    SoftwareProfileBackend,
    SoftwareProfileError,
    legacy_sync_processes,
    profile_sync_processes,
    run_software_profile_lease,
    software_profile_lease_lock,
    software_profile_plan,
)


class FakeRunner:
    def __init__(self, current: str = "balanced") -> None:
        self.current = current
        self.calls: list[list[str]] = []

    def __call__(self, arguments: list[str], **_kwargs: object) -> object:
        self.calls.append(arguments)
        if arguments[1] == "get":
            return SimpleNamespace(returncode=0, stdout=self.current + "\n", stderr="")
        if arguments[1] == "set":
            self.current = arguments[2]
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        raise AssertionError(arguments)


class LifecycleBackend:
    def __init__(self, *, cancel_on_apply: threading.Event | None = None) -> None:
        self.cancel_on_apply = cancel_on_apply
        self.applied = False
        self.verify_calls = 0
        self.restored = False

    def snapshot(self) -> object:
        return SimpleNamespace(
            power_profile="balanced",
            epp={"policy0": "balance_performance"},
        )

    def apply(self, _profile: str) -> None:
        self.applied = True
        if self.cancel_on_apply is not None:
            self.cancel_on_apply.set()

    def verify(self, _profile: str) -> None:
        self.verify_calls += 1

    def restore(self, _snapshot: object) -> None:
        self.restored = True


def create_policy(root: Path, name: str, value: str) -> Path:
    policy = root / name
    policy.mkdir(parents=True)
    (policy / "energy_performance_available_preferences").write_text(
        "default performance balance_performance balance_power power custom\n",
        encoding="utf-8",
    )
    path = policy / "energy_performance_preference"
    path.write_text(value, encoding="utf-8")
    return path


class SoftwareProfileTests(unittest.TestCase):
    def test_plans_are_explicitly_non_oem(self) -> None:
        for profile, target in PROFILE_TARGETS.items():
            with self.subTest(profile=profile):
                plan = software_profile_plan(profile)
                self.assertEqual(plan["target"], target)
                self.assertEqual(plan["scope"], "standard Linux software policy only")
                self.assertTrue(any("OEM EC mode" in value for value in plan["excluded"]))

    def test_apply_verify_and_restore(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = create_policy(root, "policy0", "balance_performance")
            second = create_policy(root, "policy1", "balance_power")
            runner = FakeRunner()
            backend = SoftwareProfileBackend(
                cpufreq_root=root, runner=runner, proc_root=root / "proc"
            )

            before = backend.snapshot()
            backend.apply("turbo")
            self.assertEqual(runner.current, "performance")
            self.assertEqual(first.read_text(encoding="utf-8"), "performance")
            self.assertEqual(second.read_text(encoding="utf-8"), "performance")
            backend.verify("turbo")

            backend.restore(before)
            self.assertEqual(runner.current, "balanced")
            self.assertEqual(first.read_text(encoding="utf-8"), "balance_performance")
            self.assertEqual(second.read_text(encoding="utf-8"), "balance_power")

    def test_unavailable_epp_is_rejected_before_write(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = create_policy(root, "policy0", "balance_performance")
            path.with_name("energy_performance_available_preferences").write_text(
                "balance_performance power\n", encoding="utf-8"
            )
            backend = SoftwareProfileBackend(
                cpufreq_root=root,
                runner=FakeRunner(),
                proc_root=root / "proc",
            )
            with self.assertRaisesRegex(SoftwareProfileError, "unavailable"):
                backend.apply("turbo")

    def test_profile_name_is_closed_enum(self) -> None:
        with self.assertRaisesRegex(SoftwareProfileError, "expected office"):
            software_profile_plan("custom")

    def test_legacy_physical_key_synchronizer_is_a_hard_conflict(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            proc_root = Path(directory) / "proc"
            process = proc_root / "123"
            process.mkdir(parents=True)
            (process / "cmdline").write_bytes(
                b"/usr/bin/python3\0/usr/lib/mechrevo-power-profile-sync/"
                b"mechrevo-power-profile-sync\0"
            )
            self.assertEqual(legacy_sync_processes(proc_root)[0]["pid"], 123)

            cpufreq = Path(directory) / "cpufreq"
            create_policy(cpufreq, "policy0", "balance_performance")
            backend = SoftwareProfileBackend(
                cpufreq_root=cpufreq,
                runner=FakeRunner(),
                proc_root=proc_root,
            )
            with self.assertRaisesRegex(SoftwareProfileError, "PID 123"):
                backend.snapshot()

    def test_integrated_synchronizer_is_also_a_hard_conflict(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            proc_root = Path(directory) / "proc"
            process = proc_root / "456"
            process.mkdir(parents=True)
            (process / "cmdline").write_bytes(
                b"/usr/bin/python3\0-m\0mechrevo_cc.service\0--profile-sync\0"
            )
            self.assertEqual(profile_sync_processes(proc_root)[0]["pid"], 456)

    def test_competing_profile_lease_fails_fast_without_queueing(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cpufreq = root / "cpufreq"
            policy = create_policy(
                cpufreq, "policy0", "balance_performance"
            )
            paths = (
                root / "run" / "profile-sync.lock",
                root / "legacy" / "lock",
            )
            runner = FakeRunner()
            backend = SoftwareProfileBackend(
                cpufreq_root=cpufreq,
                runner=runner,
                proc_root=root / "proc",
            )
            cancel = threading.Event()
            active = threading.Event()
            result: list[int] = []

            def emit(event: dict[str, object]) -> None:
                if event.get("event") == "software-profile-lease-active":
                    active.set()

            running = threading.Thread(
                target=lambda: result.append(run_software_profile_lease(
                    profile="turbo",
                    duration_seconds=300,
                    backend=backend,
                    emit=emit,
                    cancel=cancel,
                    lock_paths=paths,
                ))
            )
            running.start()
            self.assertTrue(active.wait(1))

            competing = SoftwareProfileBackend(
                cpufreq_root=cpufreq,
                runner=runner,
                proc_root=root / "proc",
            )
            with self.assertRaisesRegex(
                SoftwareProfileError, "exclusive software profile lease"
            ):
                run_software_profile_lease(
                    profile="office",
                    duration_seconds=5,
                    backend=competing,
                    emit=lambda _event: None,
                    cancel=threading.Event(),
                    lock_paths=paths,
                )

            self.assertTrue(running.is_alive())
            cancel.set()
            running.join(1)
            self.assertFalse(running.is_alive())
            self.assertEqual(result, [CANCELLED_EXIT_CODE])
            self.assertEqual(runner.current, "balanced")
            self.assertEqual(
                policy.read_text(encoding="utf-8"), "balance_performance"
            )

    def test_cancel_at_active_event_restores_and_records_cancellation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cpufreq = root / "cpufreq"
            policy = create_policy(cpufreq, "policy0", "balance_power")
            runner = FakeRunner("power-saver")
            backend = SoftwareProfileBackend(
                cpufreq_root=cpufreq,
                runner=runner,
                proc_root=root / "proc",
            )
            cancel = threading.Event()
            events: list[dict[str, object]] = []

            def emit(event: dict[str, object]) -> None:
                events.append(event)
                if event.get("event") == "software-profile-lease-active":
                    cancel.set()

            result = run_software_profile_lease(
                profile="turbo",
                duration_seconds=300,
                backend=backend,
                emit=emit,
                cancel=cancel,
                lock_paths=(root / "current.lock", root / "legacy.lock"),
            )

            self.assertEqual(result, CANCELLED_EXIT_CODE)
            self.assertEqual(runner.current, "power-saver")
            self.assertEqual(
                policy.read_text(encoding="utf-8"), "balance_power"
            )
            ended = [
                event for event in events
                if event.get("event") == "software-profile-lease-end"
            ]
            self.assertEqual(len(ended), 1)
            self.assertEqual(ended[0]["termination"], "cancelled")
            self.assertFalse(ended[0]["operation_succeeded"])

    def test_cancel_during_apply_skips_active_event_and_restores(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cancel = threading.Event()
            backend = LifecycleBackend(cancel_on_apply=cancel)
            events: list[dict[str, object]] = []

            result = run_software_profile_lease(
                profile="turbo",
                duration_seconds=300,
                backend=backend,  # type: ignore[arg-type]
                emit=events.append,
                cancel=cancel,
                lock_paths=(root / "current.lock", root / "legacy.lock"),
            )

            self.assertEqual(result, CANCELLED_EXIT_CODE)
            self.assertTrue(backend.applied)
            self.assertTrue(backend.restored)
            self.assertEqual(backend.verify_calls, 0)
            self.assertFalse(any(
                event.get("event") == "software-profile-lease-active"
                for event in events
            ))
            ended = [
                event for event in events
                if event.get("event") == "software-profile-lease-end"
            ]
            self.assertEqual(len(ended), 1)
            self.assertEqual(ended[0]["termination"], "cancelled")
            self.assertTrue(ended[0]["restored"])

    def test_cancel_during_active_clock_skips_active_event_and_restores(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cancel = threading.Event()
            backend = LifecycleBackend()
            events: list[dict[str, object]] = []

            def monotonic() -> float:
                cancel.set()
                return 100.0

            result = run_software_profile_lease(
                profile="turbo",
                duration_seconds=300,
                backend=backend,  # type: ignore[arg-type]
                emit=events.append,
                cancel=cancel,
                lock_paths=(root / "current.lock", root / "legacy.lock"),
                monotonic=monotonic,
            )

            self.assertEqual(result, CANCELLED_EXIT_CODE)
            self.assertTrue(backend.applied)
            self.assertTrue(backend.restored)
            self.assertEqual(backend.verify_calls, 0)
            self.assertFalse(any(
                event.get("event") == "software-profile-lease-active"
                for event in events
            ))
            ended = [
                event for event in events
                if event.get("event") == "software-profile-lease-end"
            ]
            self.assertEqual(len(ended), 1)
            self.assertEqual(ended[0]["termination"], "cancelled")
            self.assertFalse(ended[0]["operation_succeeded"])
            self.assertTrue(ended[0]["restored"])

    def test_cancel_racing_deadline_observation_wins_terminal_status(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cancel = threading.Event()
            backend = LifecycleBackend()
            events: list[dict[str, object]] = []
            clock_calls = 0

            def monotonic() -> float:
                nonlocal clock_calls
                clock_calls += 1
                if clock_calls == 1:
                    return 100.0
                cancel.set()
                return 105.0

            result = run_software_profile_lease(
                profile="turbo",
                duration_seconds=5,
                backend=backend,  # type: ignore[arg-type]
                emit=events.append,
                cancel=cancel,
                lock_paths=(root / "current.lock", root / "legacy.lock"),
                monotonic=monotonic,
            )

            self.assertEqual(result, CANCELLED_EXIT_CODE)
            self.assertTrue(backend.restored)
            self.assertEqual(backend.verify_calls, 0)
            ended = [
                event for event in events
                if event.get("event") == "software-profile-lease-end"
            ]
            self.assertEqual(len(ended), 1)
            self.assertEqual(ended[0]["termination"], "cancelled")
            self.assertFalse(ended[0]["operation_succeeded"])

    def test_duration_starts_before_active_event_publication(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cancel = threading.Event()
            backend = LifecycleBackend()
            events: list[dict[str, object]] = []
            now = 100.0

            def monotonic() -> float:
                return now

            def emit(event: dict[str, object]) -> None:
                nonlocal now
                events.append(event)
                if event.get("event") == "software-profile-lease-active":
                    now = 106.0

            def cancel_if_verified(_profile: str) -> None:
                backend.verify_calls += 1
                cancel.set()

            backend.verify = cancel_if_verified  # type: ignore[method-assign]
            result = run_software_profile_lease(
                profile="turbo",
                duration_seconds=5,
                backend=backend,  # type: ignore[arg-type]
                emit=emit,
                cancel=cancel,
                lock_paths=(root / "current.lock", root / "legacy.lock"),
                monotonic=monotonic,
            )

            self.assertEqual(result, 0)
            self.assertTrue(backend.restored)
            self.assertEqual(backend.verify_calls, 0)
            ended = [
                event for event in events
                if event.get("event") == "software-profile-lease-end"
            ]
            self.assertEqual(len(ended), 1)
            self.assertEqual(ended[0]["termination"], "deadline")
            self.assertTrue(ended[0]["operation_succeeded"])

    def test_operation_failure_records_confirmed_terminal_restore(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cpufreq = root / "cpufreq"
            policy = create_policy(
                cpufreq, "policy0", "balance_performance"
            )
            runner = FakeRunner()
            backend = SoftwareProfileBackend(
                cpufreq_root=cpufreq,
                runner=runner,
                proc_root=root / "proc",
            )
            operation_error = SoftwareProfileError("active verification failed")
            events: list[dict[str, object]] = []

            def fail_verify(_profile: str) -> None:
                raise operation_error

            backend.verify = fail_verify  # type: ignore[method-assign]
            with self.assertRaises(SoftwareProfileError) as raised:
                run_software_profile_lease(
                    profile="turbo",
                    duration_seconds=5,
                    backend=backend,
                    emit=events.append,
                    cancel=threading.Event(),
                    lock_paths=(root / "current.lock", root / "legacy.lock"),
                )

            self.assertIs(raised.exception, operation_error)
            self.assertEqual(runner.current, "balanced")
            self.assertEqual(
                policy.read_text(encoding="utf-8"), "balance_performance"
            )
            ended = [
                event for event in events
                if event.get("event") == "software-profile-lease-end"
            ]
            self.assertEqual(len(ended), 1)
            self.assertEqual(ended[0]["termination"], "operation-error")
            self.assertFalse(ended[0]["operation_succeeded"])
            self.assertTrue(ended[0]["restored"])

    def test_restore_failure_records_terminal_failure(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cpufreq = root / "cpufreq"
            create_policy(cpufreq, "policy0", "balance_performance")
            backend = SoftwareProfileBackend(
                cpufreq_root=cpufreq,
                runner=FakeRunner(),
                proc_root=root / "proc",
            )
            cancel = threading.Event()
            events: list[dict[str, object]] = []

            def fail_restore(_snapshot: object) -> None:
                raise SoftwareProfileError("restore verification failed")

            def emit(event: dict[str, object]) -> None:
                events.append(event)
                if event.get("event") == "software-profile-lease-active":
                    cancel.set()

            backend.restore = fail_restore  # type: ignore[method-assign]
            with self.assertRaisesRegex(
                SoftwareProfileError, "software profile restore failed"
            ):
                run_software_profile_lease(
                    profile="turbo",
                    duration_seconds=300,
                    backend=backend,
                    emit=emit,
                    cancel=cancel,
                    lock_paths=(root / "current.lock", root / "legacy.lock"),
                )

            ended = [
                event for event in events
                if event.get("event") == "software-profile-lease-end"
            ]
            self.assertEqual(len(ended), 1)
            self.assertEqual(ended[0]["termination"], "cancelled")
            self.assertFalse(ended[0]["operation_succeeded"])
            self.assertFalse(ended[0]["restored"])
            self.assertIn(
                "restore verification failed", ended[0]["restore_error"]
            )

    def test_cancel_before_ownership_does_not_snapshot_or_create_lock(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cpufreq = root / "cpufreq"
            create_policy(cpufreq, "policy0", "balance_performance")
            runner = FakeRunner()
            backend = SoftwareProfileBackend(
                cpufreq_root=cpufreq,
                runner=runner,
                proc_root=root / "proc",
            )
            lock_path = root / "run" / "profile-sync.lock"
            cancel = threading.Event()
            cancel.set()

            with self.assertRaisesRegex(
                SoftwareProfileError, "cancelled before acquiring ownership"
            ):
                run_software_profile_lease(
                    profile="turbo",
                    duration_seconds=5,
                    backend=backend,
                    emit=lambda _event: None,
                    cancel=cancel,
                    lock_paths=(lock_path,),
                )

            self.assertEqual(runner.calls, [])
            self.assertFalse(lock_path.exists())

    def test_software_profile_lock_wraps_profile_sync_lock_errors(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "profile-sync.lock"
            with software_profile_lease_lock((path,)):
                with self.assertRaisesRegex(
                    SoftwareProfileError, "exclusive software profile lease"
                ):
                    with software_profile_lease_lock((path,)):
                        self.fail("competing lease must not enter")


if __name__ == "__main__":
    unittest.main()
