import copy
import ctypes
import errno
import json
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

LINUX = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LINUX / "userspace"))
from mechrevo_cc.backend import (Backend, Snapshot, snapshot_dict, DailyPerformanceRequest,
                                SUPPORT_DAILY_PERFORMANCE, SUPPORT_DAILY_CONTROLS)
from mechrevo_cc.daily_controls import DailyRequest, NativeDailyControls, DailyError
from mechrevo_cc.profile_sync import ProfileSyncWorker
from test_daily_controls import FakeBackend


class PerformanceBackend(FakeBackend):
    def __init__(self):
        super().__init__()
        self.current.update(mode=1, mode_name="balanced", fan_boost=True)
        self.current["supported"] |= SUPPORT_DAILY_PERFORMANCE
    def set_daily_performance(self, selector, value, before):
        self.calls.append((selector, value, copy.deepcopy(before)))
        if self.error: raise self.error
        if selector == 0:
            self.current.update(mode=value, mode_name=("office", "balanced", "turbo")[value], fan_boost=False)
        else:
            self.current["fan_boost"] = bool(value)


def fixture(backend, *, settings_path=None):
    ppd = {"profile": "balanced", "set_calls": [], "error": False, "after_set": None}
    def runner(args, **kwargs):
        if args[1] == "set":
            ppd["set_calls"].append(args[2])
            if ppd["error"]: return SimpleNamespace(returncode=1, stdout="", stderr="denied")
            ppd["profile"] = args[2]
            if ppd["after_set"]: ppd["after_set"]()
        return SimpleNamespace(returncode=0, stdout=ppd["profile"], stderr="")
    worker = ProfileSyncWorker(runner=runner, settings_path=settings_path,
        ec_reader=lambda path: (0x80, 0, 0x10, 0)[backend.current["mode"]])
    worker.poll_once(); worker._update(running=True)
    adapter = NativeDailyControls(backend_factory=lambda writable: backend, snapshot_reader=lambda b: b.snapshot(),
        machine_reader=lambda: {"exact_match": True}, lease_reader=lambda: "idle", profile_sync=worker)
    return adapter, worker, ppd


class DailyPerformanceTests(unittest.TestCase):
    def test_real_uapi_flags_pass_boost_admission_and_named_ioctl(self):
        # Unlike the dictionary fixtures, ctypes returns u8 flags as int.
        # Exercise the actual decoder and Backend validation in both directions.
        for initial in (0, 1):
            raw = Snapshot(project_id=0x1A, mode=1, fan_boost=initial,
                           supported=SUPPORT_DAILY_CONTROLS | SUPPORT_DAILY_PERFORMANCE)
            class UapiBackend(Backend):
                def __init__(self): self._fd = 42
                def __exit__(self, *_args): pass
                def snapshot(self): return raw
            backend = UapiBackend()
            adapter = NativeDailyControls(backend_factory=lambda writable: backend,
                machine_reader=lambda: {"exact_match": True}, lease_reader=lambda: "idle")
            calls = []
            def ioctl(fd, command, request, *_args):
                calls.append((fd, request.selector, request.value, request.expected_fan_boost))
                raw.fan_boost = request.value
            with patch("mechrevo_cc.backend.fcntl.ioctl", side_effect=ioctl):
                result = self.execute(adapter, "fan-boost", {"enabled": not bool(initial)})
            self.assertIs(type(snapshot_dict(raw)["fan_boost"]), bool)
            self.assertTrue(result["committed"] and result["target_confirmed"])
            self.assertEqual(calls, [(42, 1, 1-initial, initial)])

    def execute(self, adapter, op="fixed-mode", args=None):
        return adapter.execute(DailyRequest.parse(op, json.dumps(args or {"mode": "turbo"})),
                               threading.Event(), lambda before: None)

    def test_production_c_with_each_write_failure(self):
        source = (LINUX / "kernel/mechrevo_canglong16x.c").read_text()
        defines = [line for line in source.splitlines() if line.startswith("#define ") and
                   line.split()[1].startswith(("EC_", "FAN_", "CUSTOM_", "GPU_", "RAM_"))]
        start = source.index("static const struct mcc_custom_profile mcc_runtime_fan_profile")
        profile = source[start:source.index("};", start)+2]
        decode_start = source.index("static u8 mcc_decode_mode(")
        decode = source[decode_start:source.index("\n}", decode_start)+2]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "performance_test_constants.h").write_text("\n".join(defines)+"\n"+profile+"\n"+decode+"\n")
            subprocess.run(["cc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-I", directory,
                            str(LINUX / "tests/daily_performance_harness.c"), "-o", str(root / "test")], check=True)
            subprocess.run([str(root / "test")], check=True)
        self.assertEqual(ctypes.sizeof(DailyPerformanceRequest), 8)

    def test_explicit_commit_and_same_mode_sync_without_replaying(self):
        backend = PerformanceBackend(); adapter, worker, ppd = fixture(backend)
        result = self.execute(adapter)
        self.assertTrue(result["committed"] and result["target_confirmed"])
        self.assertFalse(backend.current["fan_boost"])
        self.assertEqual(result["ppd_sync"]["state"], "confirmed")
        self.assertEqual(ppd["set_calls"], ["performance"])
        ppd["profile"] = "power-saver" # GNOME user selection on a static EC mode wins.
        worker.poll_once(); self.assertEqual(ppd["set_calls"], ["performance"])
        self.execute(adapter) # Explicit same-mode click may synchronize PPD again.
        self.assertEqual(ppd["set_calls"], ["performance", "performance"])

    def test_ppd_failure_keeps_committed_hardware_and_does_not_retry(self):
        backend = PerformanceBackend(); adapter, worker, ppd = fixture(backend); ppd["error"] = True
        result = self.execute(adapter)
        self.assertTrue(result["committed"])
        self.assertEqual(result["ppd_sync"]["state"], "failed")
        self.assertEqual(backend.current["mode_name"], "turbo")
        worker.poll_once(); worker.poll_once()
        self.assertEqual(len(ppd["set_calls"]), 1)
        self.assertIsNotNone(worker.status()["last_error"])

    def test_later_physical_mode_wins_before_or_after_ppd_write(self):
        for after_set in (False, True):
            backend = PerformanceBackend(); adapter, worker, ppd = fixture(backend)
            def physical_key(): backend.current.update(mode=0, mode_name="office")
            if after_set: ppd["after_set"] = physical_key
            else:
                original = backend.set_daily_performance
                def commit(*args): original(*args); physical_key()
                backend.set_daily_performance = commit
            result = self.execute(adapter)
            self.assertTrue(result["committed"])
            self.assertEqual(result["ppd_sync"]["state"], "mode-changed")
            worker.poll_once(); worker.poll_once()
            self.assertEqual(ppd["profile"], "power-saver")
            self.assertEqual(backend.current["mode_name"], "office")
            self.assertEqual(len(backend.calls), 1)

    def test_observer_excludes_intermediate_modes(self):
        backend = PerformanceBackend(); _adapter, worker, _ppd = fixture(backend)
        entered, finished = threading.Event(), threading.Event()
        def poll(): entered.set(); worker.poll_once(); finished.set()
        with worker.mode_transaction():
            thread = threading.Thread(target=poll); thread.start(); self.assertTrue(entered.wait(1))
            self.assertFalse(finished.wait(.03))
        thread.join(2); self.assertTrue(finished.is_set())

    def test_old_module_or_missing_observer_cannot_write(self):
        backend = PerformanceBackend(); adapter, worker, _ppd = fixture(backend)
        backend.current["supported"] &= ~SUPPORT_DAILY_PERFORMANCE
        self.assertNotIn("fixed-mode", adapter.status()["operations"])
        with self.assertRaises(DailyError): self.execute(adapter)
        backend.current["supported"] |= SUPPORT_DAILY_PERFORMANCE
        worker._update(baseline_established=False)
        with self.assertRaises(Exception): self.execute(adapter)
        self.assertEqual(backend.calls, [])

    def test_kernel_failure_never_updates_ppd(self):
        backend = PerformanceBackend(); adapter, _worker, ppd = fixture(backend)
        backend.error = OSError(errno.EAGAIN, "physical key changed")
        with self.assertRaises(DailyError): self.execute(adapter)
        self.assertEqual(ppd["set_calls"], [])

    def test_boost_uses_named_commit_without_touching_ppd(self):
        backend = PerformanceBackend(); adapter, _worker, ppd = fixture(backend)
        result = self.execute(adapter, "fan-boost", {"enabled": False})
        self.assertTrue(result["target_confirmed"])
        self.assertEqual(backend.current["mode_name"], "balanced")
        self.assertEqual(ppd["set_calls"], [])
