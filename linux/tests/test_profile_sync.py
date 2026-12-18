from __future__ import annotations

import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


USERSPACE = Path(__file__).resolve().parents[1] / "userspace"
sys.path.insert(0, str(USERSPACE))

from mechrevo_cc import profile_sync as profile_sync_module  # noqa: E402
from mechrevo_cc.daily_controls import DailyRequest, NativeDailyControls  # noqa: E402
from mechrevo_cc.performance_evidence import PerformanceEvidence, boottime_ns  # noqa: E402
from mechrevo_cc.profile_sync import (  # noqa: E402
    PROFILE_MASK,
    ProfileSyncError,
    ProfileSyncWorker,
    parse_acpi_result,
    process_lock,
    process_locks,
    profile_for_ec_value,
)


class FakeRunner:
    def __init__(self, current: str = "balanced") -> None:
        self.current = current
        self.calls: list[list[str]] = []

    def __call__(self, command: list[str], **_kwargs: object) -> object:
        self.calls.append(command)
        if command[1] == "get":
            return SimpleNamespace(returncode=0, stdout=self.current + "\n", stderr="")
        if command[1] == "set":
            self.current = command[2]
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        raise AssertionError(command)


class ProfileSyncTests(unittest.TestCase):
    def test_disagreeing_legacy_edge_is_recorded_without_changing_gnome(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "screen_flip_hotkey_state").write_text("disabled\n")
            (root / "hotkey_event_log").write_text(
                "v2 epoch_ns=100 total=0 overwritten=0 unknown=0 malformed=0 capacity=16\n")
            evidence = PerformanceEvidence(root=root, supplies=root)
            values = iter((0x20, 0xa0, 0x20, 0x20, 0x30))
            runner = FakeRunner()
            worker = ProfileSyncWorker(runner=runner, ec_reader=lambda _path: next(values), evidence=evidence)
            with patch.object(evidence, "native_mode", side_effect=(
                    {"raw_ec": 0x20, "mode": 1}, {"raw_ec": 0x20, "mode": 1}, {"raw_ec": 0x20, "mode": 1},
                    {"raw_ec": 0x30, "mode": 2})):
                self.assertFalse(worker.poll_once())
                with self.assertLogs(profile_sync_module.__name__, level="WARNING") as log:
                    self.assertFalse(worker.poll_once())
                self.assertIn("mcc-mode-observation", log.output[0])
                incident = worker.status()["mode_detection"]["latest"]
                self.assertEqual(incident["decision"], "legacy-read-returned-to-kernel-mode")
                self.assertEqual(incident["legacy"]["raw_ec"], 0xa0)
                self.assertEqual(incident["kernel"]["raw_ec"], 0x20)
                self.assertEqual(incident["legacy_recheck"]["raw_ec"], 0x20)
                self.assertEqual(incident["hotkey"]["handler_state"], "disabled")
                self.assertFalse(worker.poll_once())
                self.assertTrue(worker.poll_once())
            self.assertEqual([args[2] for args in runner.calls if args[1] == "set"], ["performance"])

    def test_shared_journal_only_uses_new_commit_confirmed_by_kernel(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            journal = root / "hotkey_event_log"
            (root / "screen_flip_hotkey_state").write_text("active\n")
            runner = FakeRunner()
            evidence = PerformanceEvidence(root=root, supplies=root)
            worker = ProfileSyncWorker(runner=runner, ec_reader=lambda _path: 0x20, evidence=evidence)

            def write_events(actions):
                count = len(actions)
                journal.write_text(
                    f"v2 epoch_ns=100 total={count} overwritten=0 unknown=1 malformed=0 capacity=16\n"
                    + "".join(f"{i} {boottime_ns()} 1 0 1 {record}\n"
                              for i, record in enumerate(actions, 1)))

            old = "0xac unknown record-only 1 255 255 0"
            rotation = "0xd0 rotation f19-key 1 255 255 0"
            radio = "0xa4 rfkill rfkill-key 1 255 255 0"
            light = "0xb2 fn-light fn-scan 1 255 255 0"
            commit = "0xb0 performance performance-committed 1 1 0 0"
            write_events([old, commit])
            with patch.object(evidence, "native_mode", side_effect=(
                    {"raw_ec": 0x20, "mode": 1}, {"raw_ec": 0x20, "mode": 1},
                    {"raw_ec": 0xa0, "mode": 0}, {"raw_ec": 0xa0, "mode": 0})):
                self.assertFalse(worker.poll_once())  # The old receipt is baseline only.
                write_events([old, commit, rotation, radio, light, commit])
                self.assertFalse(worker.poll_once())  # Fresh B0 cannot authorize a disagreeing kernel mode.
                recent = worker.status()["mode_detection"]["latest"]["hotkey"]["events"]
                self.assertEqual([event["kind"] for event in recent], ["rotation", "rfkill", "fn-light", "performance"])
                write_events([old, commit, rotation, radio, light, commit, commit])
                self.assertTrue(worker.poll_once())
                state = worker.status()
                self.assertEqual(state["transition_history"][-1]["trigger"], "shared-hotkey-commit-confirmed")
                self.assertEqual(state["mode_detection"]["latest"]["receipt"]["sequence"], 7)
                self.assertFalse(worker.poll_once())  # Same record cannot replay; the WMBC path still disagrees.
            self.assertEqual([args[2] for args in runner.calls if args[1] == "set"], ["power-saver"])

    def test_custom_mapping_detects_mode_flag_and_follow_off_stops_ppd_writes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            policy_path = root / "profile-sync.json"
            runner = FakeRunner()
            evidence = PerformanceEvidence(root=root, supplies=root)
            live = {"raw_ec": 0x20, "mode": 1}
            worker = ProfileSyncWorker(runner=runner, evidence=evidence,
                                      ec_reader=lambda _path: live["raw_ec"], settings_path=policy_path)
            daily = NativeDailyControls(profile_sync=worker)
            cancel = threading.Event()

            def submit(operation, arguments):
                return daily.execute(DailyRequest.parse(operation, arguments), cancel, lambda _before: None)

            with patch.object(evidence, "native_mode", side_effect=lambda: dict(live)):
                self.assertFalse(worker.poll_once())
                self.assertTrue(submit("custom-profile-map", '{"custom_profile":"performance"}')["target_confirmed"])
                self.assertEqual(runner.current, "balanced")
                live["mode"] = 3  # Enter Custom without modifying raw 0x751.
                self.assertTrue(worker.poll_once())
                self.assertEqual(worker.status()["stable_oem_mode"], "custom")
                self.assertTrue(submit("profile-follow", '{"enabled":false}')["target_confirmed"])
                live.update(raw_ec=0xa0, mode=0)
                self.assertFalse(worker.poll_once())
                self.assertEqual(worker.status()["stable_oem_mode"], "office")
                self.assertEqual(worker.synchronize_committed_mode("office")["state"], "disabled")
            self.assertEqual([args[2] for args in runner.calls if args[1] == "set"], ["performance"])
            self.assertEqual(ProfileSyncWorker(settings_path=policy_path).policy_status(),
                             {"follow_hardware": False, "custom_profile": "performance", "policy_error": None})

    def test_parser_and_confirmed_mapping(self) -> None:
        self.assertEqual(parse_acpi_result(b"{0xa0, 0x6c}\0"), 0xA0)
        self.assertEqual(parse_acpi_result("0x30\n"), 0x30)
        self.assertEqual(profile_for_ec_value(0xA0), ("office", "power-saver"))
        self.assertEqual(profile_for_ec_value(0x20), ("balanced", "balanced"))
        self.assertEqual(profile_for_ec_value(0x30), ("turbo", "performance"))
        self.assertEqual(profile_for_ec_value(0x70), ("turbo", "performance"))
        self.assertIsNone(profile_for_ec_value(0x90))
        self.assertEqual(PROFILE_MASK, 0x90)

    def test_startup_establishes_baseline_without_writing(self) -> None:
        runner = FakeRunner("balanced")
        worker = ProfileSyncWorker(
            runner=runner,
            ec_reader=lambda _path: 0xA0,
        )
        self.assertFalse(worker.poll_once())
        status = worker.status()
        self.assertEqual(status["oem_mode"], "office")
        self.assertEqual(status["target_profile"], "power-saver")
        self.assertEqual(status["active_profile"], "balanced")
        self.assertFalse(status["synchronized"])
        self.assertTrue(status["baseline_established"])
        self.assertIsNotNone(status["baseline_established_utc"])
        self.assertIsNone(status["last_transition_reason"])
        self.assertEqual(status["changes"], 0)
        self.assertEqual([call[1:] for call in runner.calls], [["get"]])

    def test_unknown_sample_does_not_consume_previous_mode(self) -> None:
        values = iter((0x20, 0x90, 0x20, 0xA0))
        runner = FakeRunner("balanced")
        worker = ProfileSyncWorker(
            runner=runner,
            ec_reader=lambda _path: next(values),
        )
        for _index in range(3):
            self.assertFalse(worker.poll_once())
        self.assertEqual([call[1:] for call in runner.calls], [["get"], ["get"]])
        self.assertEqual(worker.status()["stable_oem_mode"], "balanced")
        self.assertEqual(worker.status()["changes"], 0)
        self.assertTrue(worker.poll_once())

    def test_baseline_survives_initial_ppd_read_failure_without_write(self) -> None:
        class OnceFailRunner(FakeRunner):
            def __init__(self) -> None:
                super().__init__("balanced")
                self.failed = False

            def __call__(self, command: list[str], **kwargs: object) -> object:
                if command[1] == "get" and not self.failed:
                    self.failed = True
                    self.calls.append(command)
                    return SimpleNamespace(
                        returncode=1, stdout="", stderr="fixture failure"
                    )
                return super().__call__(command, **kwargs)

        runner = OnceFailRunner()
        worker = ProfileSyncWorker(
            runner=runner,
            ec_reader=lambda _path: 0x20,
        )
        with self.assertRaises(ProfileSyncError):
            worker.poll_once()
        self.assertTrue(worker.status()["baseline_established"])
        self.assertEqual(worker.status()["stable_oem_mode"], "balanced")
        self.assertFalse(worker.poll_once())
        self.assertFalse(any(call[1] == "set" for call in runner.calls))

    def test_first_sample_of_each_new_mode_switches_in_same_poll(self) -> None:
        values = iter((0x20, 0xA0, 0x30, 0x20, 0x00))
        runner = FakeRunner("balanced")
        worker = ProfileSyncWorker(
            runner=runner,
            ec_reader=lambda _path: next(values),
        )
        results = [worker.poll_once() for _index in range(5)]
        self.assertEqual(results, [False, True, True, True, False])
        self.assertEqual(
            [args[2] for args in runner.calls if args[1] == "set"],
            ["power-saver", "performance", "balanced"],
        )
        status = worker.status()
        self.assertEqual(status["changes"], 3)
        self.assertEqual(status["transitions"], 3)
        self.assertEqual(
            status["last_transition_reason"], "physical-key-ec-edge"
        )
        self.assertEqual(len(status["transition_history"]), 3)

    def test_manual_profile_change_is_not_overwritten_by_static_ec(self) -> None:
        runner = FakeRunner("balanced")
        worker = ProfileSyncWorker(
            runner=runner,
            ec_reader=lambda _path: 0x20,
        )
        worker.poll_once()
        worker.poll_once()
        runner.current = "power-saver"
        self.assertFalse(worker.poll_once())
        self.assertEqual(runner.current, "power-saver")
        self.assertFalse(worker.status()["synchronized"])
        self.assertFalse(any(call[1] == "set" for call in runner.calls))

    def test_restart_on_static_ec_does_not_write(self) -> None:
        runner = FakeRunner("power-saver")
        for _restart in range(2):
            worker = ProfileSyncWorker(
                runner=runner,
                ec_reader=lambda _path: 0x20,
            )
            worker.poll_once()
            worker.poll_once()
        self.assertEqual(runner.current, "power-saver")
        self.assertFalse(any(call[1] == "set" for call in runner.calls))

    def test_same_worker_restart_reestablishes_baseline_without_write(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            runner = FakeRunner("balanced")
            ec_value = [0x20]
            worker = ProfileSyncWorker(
                interval_seconds=0.001,
                lock_paths=(root / "current.lock", root / "legacy.lock"),
                runner=runner,
                ec_reader=lambda _path: ec_value[0],
            )

            def wait_for_baseline(code: str) -> None:
                deadline = time.monotonic() + 1
                while time.monotonic() < deadline:
                    status = worker.status()
                    if (
                        status["baseline_established"]
                        and status["stable_code_hex"] == code
                    ):
                        return
                    time.sleep(0.001)
                self.fail(f"timed out waiting for baseline {code}")

            self.assertTrue(worker.start())
            wait_for_baseline("0x00")
            worker.stop()

            ec_value[0] = 0xA0
            runner.calls.clear()
            self.assertTrue(worker.start())
            wait_for_baseline("0x80")
            worker.stop()

        self.assertEqual(runner.current, "balanced")
        self.assertFalse(any(call[1] == "set" for call in runner.calls))

    def test_start_failure_releases_lifecycle_for_retry(self) -> None:
        class StartFailureThread:
            def __init__(self, **_arguments: object) -> None:
                pass

            def start(self) -> None:
                raise OSError("thread fixture failed")

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            worker = ProfileSyncWorker(
                interval_seconds=0.01,
                lock_paths=(root / "current.lock", root / "legacy.lock"),
                runner=FakeRunner(),
                ec_reader=lambda _path: 0x20,
            )
            with patch.object(
                profile_sync_module.threading, "Thread", StartFailureThread
            ):
                with self.assertRaisesRegex(OSError, "thread fixture failed"):
                    worker.start()

            self.assertEqual(worker.status()["phase"], "start-failed")
            self.assertTrue(worker.start())
            worker.stop()

    def test_unexpected_poll_error_is_visible_and_worker_recovers(self) -> None:
        recovery_entered = threading.Event()
        recovery_release = threading.Event()
        calls = 0

        def reader(_path: Path) -> int:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise RuntimeError("reader fixture failed")
            if calls == 2:
                recovery_entered.set()
                if not recovery_release.wait(1):
                    raise TimeoutError("recovery fixture was not released")
            return 0x20

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            worker = ProfileSyncWorker(
                interval_seconds=0.001,
                lock_paths=(root / "current.lock", root / "legacy.lock"),
                runner=FakeRunner(),
                ec_reader=reader,
            )
            self.assertTrue(worker.start())
            self.assertTrue(recovery_entered.wait(1))
            failed = worker.status()
            self.assertTrue(failed["running"])
            self.assertEqual(failed["phase"], "worker-error")
            self.assertEqual(
                failed["last_error"]["code"], "profile-sync-worker-failed"
            )

            recovery_release.set()
            deadline = time.monotonic() + 1
            while time.monotonic() < deadline:
                recovered = worker.status()
                if recovered["baseline_established"] and recovered["phase"] == "monitoring":
                    break
                time.sleep(0.001)
            else:
                self.fail("profile sync worker did not recover")
            worker.stop()

        self.assertEqual(recovered["phase"], "monitoring")
        self.assertIsNone(recovered["last_error"])
        self.assertGreaterEqual(calls, 2)

    def test_unknown_mode_never_calls_powerprofilesctl(self) -> None:
        runner = FakeRunner()
        worker = ProfileSyncWorker(runner=runner, ec_reader=lambda _path: 0x90)
        self.assertFalse(worker.poll_once())
        self.assertEqual(runner.calls, [])
        self.assertEqual(worker.status()["last_error"]["code"], "unknown-ec-profile")

    def test_profile_readback_mismatch_is_rejected(self) -> None:
        class MismatchRunner(FakeRunner):
            def __call__(self, command: list[str], **kwargs: object) -> object:
                result = super().__call__(command, **kwargs)
                if command[1] == "set":
                    self.current = "balanced"
                return result

        # Establish a balanced baseline, then confirm an office edge.
        values = iter((0x20, 0xA0, 0xA0, 0xA0))
        runner = MismatchRunner()
        worker = ProfileSyncWorker(
            runner=runner,
            ec_reader=lambda _path: next(values),
        )
        worker.poll_once()
        with self.assertRaisesRegex(ProfileSyncError, "read-back"):
            worker.poll_once()
        failed = worker.status()
        self.assertEqual(failed["phase"], "monitoring-error")
        self.assertEqual(failed["last_error"]["code"], "profile-sync-failed")

        self.assertFalse(worker.poll_once())
        retained = worker.status()
        self.assertEqual(retained["phase"], "monitoring-error")
        self.assertEqual(retained["last_error"], failed["last_error"])
        self.assertFalse(retained["synchronized"])
        self.assertEqual(
            len([call for call in runner.calls if call[1] == "set"]), 1
        )

        runner.current = "power-saver"
        self.assertFalse(worker.poll_once())
        recovered = worker.status()
        self.assertEqual(recovered["phase"], "monitoring")
        self.assertIsNone(recovered["last_error"])
        self.assertTrue(recovered["synchronized"])
        self.assertEqual(
            len([call for call in runner.calls if call[1] == "set"]), 1
        )

    def test_stop_before_write_gate_prevents_late_profile_change(self) -> None:
        entered = threading.Event()
        release = threading.Event()

        class BlockingEdgeReadRunner(FakeRunner):
            def __init__(self) -> None:
                super().__init__("balanced")
                self.gets = 0

            def __call__(self, command: list[str], **kwargs: object) -> object:
                if command[1] == "get":
                    self.gets += 1
                    if self.gets == 2:
                        entered.set()
                        if not release.wait(1):
                            raise TimeoutError("test edge read was not released")
                return super().__call__(command, **kwargs)

        runner = BlockingEdgeReadRunner()
        values = iter((0x20, 0xA0))
        worker = ProfileSyncWorker(
            runner=runner,
            ec_reader=lambda _path: next(values),
        )
        worker.poll_once()
        errors: list[Exception] = []
        polling = threading.Thread(
            target=lambda: self._capture_poll_error(worker, errors)
        )
        polling.start()
        self.assertTrue(entered.wait(1))
        worker.stop()
        release.set()
        polling.join(1)

        self.assertFalse(polling.is_alive())
        self.assertTrue(errors)
        self.assertIn("stopped before applying", str(errors[0]))
        self.assertFalse(any(call[1] == "set" for call in runner.calls))

    def test_stop_waits_for_an_already_started_profile_write(self) -> None:
        entered = threading.Event()
        release = threading.Event()

        class BlockingSetRunner(FakeRunner):
            def __call__(self, command: list[str], **kwargs: object) -> object:
                if command[1] == "set":
                    entered.set()
                    if not release.wait(1):
                        raise TimeoutError("test profile write was not released")
                return super().__call__(command, **kwargs)

        runner = BlockingSetRunner()
        values = iter((0x20, 0xA0))
        worker = ProfileSyncWorker(
            runner=runner,
            ec_reader=lambda _path: next(values),
        )
        worker.poll_once()
        polling = threading.Thread(target=worker.poll_once)
        polling.start()
        self.assertTrue(entered.wait(1))

        stopped = threading.Event()
        stopping = threading.Thread(target=lambda: (worker.stop(), stopped.set()))
        stopping.start()
        time.sleep(0.025)
        self.assertFalse(stopped.is_set())
        release.set()
        stopping.join(1)
        polling.join(1)

        self.assertTrue(stopped.is_set())
        self.assertFalse(stopping.is_alive())
        self.assertFalse(polling.is_alive())
        self.assertEqual(
            len([call for call in runner.calls if call[1] == "set"]), 1
        )

    def test_concurrent_poll_callers_advance_state_serially(self) -> None:
        entered = threading.Event()
        release = threading.Event()
        calls_lock = threading.Lock()
        reader_calls = 0

        def reader(_path: Path) -> int:
            nonlocal reader_calls
            with calls_lock:
                reader_calls += 1
                call = reader_calls
            if call == 1:
                entered.set()
                if not release.wait(1):
                    raise TimeoutError("test first poll was not released")
            return 0x20

        worker = ProfileSyncWorker(
            runner=FakeRunner("balanced"),
            ec_reader=reader,
        )
        results: list[bool] = []
        first = threading.Thread(target=lambda: results.append(worker.poll_once()))
        second = threading.Thread(target=lambda: results.append(worker.poll_once()))
        first.start()
        self.assertTrue(entered.wait(1))
        second.start()
        time.sleep(0.025)
        with calls_lock:
            self.assertEqual(reader_calls, 1)
        release.set()
        first.join(1)
        second.join(1)

        self.assertFalse(first.is_alive())
        self.assertFalse(second.is_alive())
        self.assertEqual(results, [False, False])
        with calls_lock:
            self.assertEqual(reader_calls, 2)
        self.assertEqual(worker.status()["attempt"], 2)
        self.assertEqual(worker.status()["transitions"], 0)

    def test_start_waits_for_inflight_stop_to_linearize(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            worker = ProfileSyncWorker(
                interval_seconds=0.01,
                lock_paths=(root / "current.lock", root / "legacy.lock"),
                runner=FakeRunner(),
                ec_reader=lambda _path: 0x20,
            )
            order: list[str] = []
            started: list[bool] = []
            worker._write_barrier.acquire()
            try:
                stopping = threading.Thread(
                    target=lambda: (worker.stop(), order.append("stop"))
                )
                stopping.start()
                deadline = time.monotonic() + 1
                while not worker._stop.is_set() and time.monotonic() < deadline:
                    time.sleep(0.001)
                self.assertTrue(worker._stop.is_set())

                starting = threading.Thread(
                    target=lambda: (
                        started.append(worker.start()),
                        order.append("start"),
                    )
                )
                starting.start()
                time.sleep(0.025)
                self.assertTrue(starting.is_alive())
                with worker._lock:
                    self.assertIsNone(worker._thread)
            finally:
                worker._write_barrier.release()

            stopping.join(1)
            starting.join(1)
            self.assertFalse(stopping.is_alive())
            self.assertFalse(starting.is_alive())
            self.assertEqual(order, ["stop", "start"])
            self.assertEqual(started, [True])
            worker.stop()

    @staticmethod
    def _capture_poll_error(
        worker: ProfileSyncWorker, errors: list[Exception]
    ) -> None:
        try:
            worker.poll_once()
        except Exception as error:  # test thread boundary
            errors.append(error)

    def test_process_lock_is_exclusive(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "profile-sync.lock"
            with process_lock(path):
                with self.assertRaisesRegex(ProfileSyncError, "another"):
                    with process_lock(path):
                        pass

    def test_unified_worker_holds_legacy_and_new_lock_names(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = root / "new" / "lock"
            second = root / "legacy" / "lock"
            with process_locks((first, second)):
                with self.assertRaises(ProfileSyncError):
                    with process_lock(first):
                        pass
                with self.assertRaises(ProfileSyncError):
                    with process_lock(second):
                        pass

    def test_second_lock_conflict_releases_first_lock_immediately(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = root / "a-current" / "lock"
            second = root / "z-legacy" / "lock"
            with process_lock(second):
                with self.assertRaises(ProfileSyncError):
                    with process_locks((first, second)):
                        self.fail("conflicting second lock must not enter")
                with process_lock(first):
                    pass


if __name__ == "__main__":
    unittest.main()
