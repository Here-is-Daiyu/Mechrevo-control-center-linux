import copy
import ctypes
import errno
import json
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

LINUX = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LINUX / "userspace"))
from mechrevo_cc.backend import (DailyInputRequest, DailyLogoRequest, SUPPORT_DAILY_CONTROLS,
                                SUPPORT_LID_LOGO, SUPPORT_DAILY_POWER, SUPPORT_USB_CHARGER_READ,
                                SUPPORT_AC_RECOVERY_READ, Backend, MCC_IOC_SET_DAILY_INPUT, MCC_IOC_SET_DAILY_LOGO)
from mechrevo_cc.daily_controls import DailyRequest, DailyError, NativeDailyControls, POLICY_ACTIONS
from mechrevo_cc.daily_tasks import DailyTasks, DailyAudit
from mechrevo_cc.logo_preview import PreviewError, require_not_cancelled


def state():
    return dict(project_id=0x1a, supported=SUPPORT_DAILY_CONTROLS | SUPPORT_LID_LOGO | SUPPORT_DAILY_POWER |
                SUPPORT_USB_CHARGER_READ | SUPPORT_AC_RECOVERY_READ,
                usb_charger_enabled=False, ac_recovery_enabled=False,
                win_key_locked=False, fn_key_enabled=False, logo_effect=0, logo_effect_name="single",
                logo_brightness=3, logo_red_raw=10, logo_green_raw=20, logo_blue_raw=30,
                logo_breathing_color=0)


class FakeBackend:
    def __init__(self):
        self.current = state()
        self.calls = []
        self.error = self.read_error = None
    def __enter__(self): return self
    def __exit__(self, *args): pass
    def snapshot(self):
        if self.calls and self.read_error: raise self.read_error
        return copy.deepcopy(self.current)
    def set_daily_input(self, selector, expected, value):
        self.calls.append((selector, expected, value))
        if self.error: raise self.error
        self.current["win_key_locked" if selector == 0 else "fn_key_enabled"] = value
    def set_daily_logo(self, before, **target):
        self.calls.append((before, target))
        if self.error: raise self.error
        self.current["logo_brightness"] = target["brightness"]
        if target['enabled']:
            from mechrevo_cc.profile import logo_color_raw
            self.current.update(logo_effect=target['effect'],
                                logo_effect_name=('single', 'breathing', 'mix')[target['effect']],
                                logo_breathing_color=target['breathing_color'])
            if target['effect'] == 0:
                for channel, value in zip(('red', 'green', 'blue'), target['rgb']):
                    self.current['logo_' + channel + '_raw'] = logo_color_raw(value)
    def set_daily_power(self, selector, expected, value):
        self.calls.append((selector, expected, value))
        if self.error: raise self.error
        self.current["usb_charger_enabled" if selector == 0 else "ac_recovery_enabled"] = value


def native(backend):
    return NativeDailyControls(backend_factory=lambda writable: backend,
        snapshot_reader=lambda b: b.snapshot(), machine_reader=lambda: {"exact_match": True},
        lease_reader=lambda: "idle")


class Authority:
    def authorize(self, sender, cancel):
        require_not_cancelled(cancel)
        return 1000
    def check_sender(self, sender, uid, cancel): require_not_cancelled(cancel)


class NativeFixture:
    def __init__(self):
        self.current = state()
        self.calls = 0
        self.entered = threading.Event()
        self.release = threading.Event()
        self.release.set()
        self.after_commit = None
    def status(self): return {"current": copy.deepcopy(self.current)}
    def execute(self, request, cancel, before_commit):
        self.entered.set()
        while not self.release.wait(.005): require_not_cancelled(cancel)
        before_commit(copy.deepcopy(self.current))
        require_not_cancelled(cancel)
        self.calls += 1
        self.current["win_key_locked"] = request.arguments["enabled"]
        if self.after_commit: self.after_commit()
        return dict(committed=True, apply_attempted=True, target_confirmed=True,
                    current=copy.deepcopy(self.current))


class KernelDailyTests(unittest.TestCase):
    def test_production_c_transaction_with_ec_faults(self):
        source = (LINUX / "kernel/mechrevo_canglong16x.c").read_text()
        names = {"IGPU_ECO_RESULT_ON", "EC_CUSTOM_STATUS", "EC_PROJECT_ID", "MCC_EXPECTED_PROJECT_ID", "EC_LOGO_MODE", "EC_LOGO_CONTROL",
                 "EC_LOGO_RED", "EC_LOGO_GREEN", "EC_LOGO_BLUE", "EC_LOGO_APPLY", "EC_FAN_RESPECTIVE",
                 "LOGO_MIX_BIT", "LOGO_APPLY_BIT", "LOGO_SUPPORT_BIT", "LOGO_BRIGHTNESS_MASK", "LOGO_BREATHING_MASK",
                 "EC_CUSTOM_COMMAND", "AC_RECOVERY_BIT", "USB_CHARGER_BIT", "WIN_KEY_TRIGGER_BIT",
                 "EC_FAN_MODE", "FAN_MODE_PHYSICAL_KEY_AUX_BIT"}
        defines = [line for line in source.splitlines() if line.startswith("#define ") and line.split()[1] in names]
        self.assertEqual(len(defines), len(names))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "daily_test_constants.h").write_text(
                '#define BIT(n) (1U << (n))\n#define GENMASK(h,l) (((1U << ((h)+1))-1) & ~((1U << (l))-1))\n'+
                '\n'.join(defines)+'\n')
            start = source.index("static int mcc_ec_write_verified(")
            (root / "daily_test_transport.h").write_text(source[start:source.index("\n}", start)+2]+"\n")
            subprocess.run(["cc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-I", directory,
                            str(LINUX / "tests/daily_controls_harness.c"), "-o", str(root / "test")], check=True)
            subprocess.run([str(root / "test")], check=True)

    def test_abi_sizes_and_ioctl_numbers(self):
        self.assertEqual(ctypes.sizeof(DailyInputRequest), 8)
        self.assertEqual(ctypes.sizeof(DailyLogoRequest), 20)
        self.assertEqual(MCC_IOC_SET_DAILY_INPUT & 255, 0x0b)
        self.assertEqual(MCC_IOC_SET_DAILY_LOGO & 255, 0x0c)
        backend = Backend.__new__(Backend)
        backend._ioctl = Mock()
        with self.assertRaises(ValueError): backend.set_daily_input(2, False, True)
        with self.assertRaises(ValueError): backend.set_daily_input(0, 0, True)
        backend._ioctl.assert_not_called()


class NativeDailyTests(unittest.TestCase):
    def test_strict_subset_and_separate_authorization(self):
        self.assertEqual(set(POLICY_ACTIONS), {"win-lock", "fn-mode", "logo", "fixed-mode", "fan-boost", "shutdown-usb", "ac-recovery", "logo-on-lock",
                                               "profile-follow", "custom-profile-map", "webcam"})
        request = DailyRequest.parse("win-lock", '{"enabled":true}')
        self.assertEqual(request.policy_action, "org.mechrevo.controlcenter.set-win-lock")
        for op, raw in (("fixed-mode", '{"mode":"custom"}'), ("set-mux", '{}'),
                        ("win-lock", '{"enabled":1}'), ("fn-mode", '{"enabled":true,"offset":1}')):
            with self.assertRaises(PreviewError): DailyRequest.parse(op, raw)

    def test_success_commits_without_lease_and_readback_failure_never_undoes(self):
        for read_error in (None, OSError("read unavailable")):
            backend = FakeBackend(); backend.read_error = read_error
            before = []
            result = native(backend).execute(DailyRequest.parse("win-lock", '{"enabled":true}'),
                                              threading.Event(), before.append)
            self.assertEqual(backend.calls, [(0, False, True)])
            self.assertTrue(backend.current["win_key_locked"])
            self.assertTrue(result["committed"])
            self.assertEqual(result["target_confirmed"], read_error is None)
            self.assertFalse(before[0]["win_key_locked"])
            self.assertEqual(result["readback_error"], str(read_error) if read_error else None)

    def test_changed_state_after_commit_does_not_undo(self):
        backend = FakeBackend()
        original = backend.set_daily_input
        def physical_key(*args):
            original(*args); backend.current["win_key_locked"] = False
        backend.set_daily_input = physical_key
        result = native(backend).execute(DailyRequest.parse("win-lock", '{"enabled":true}'),
                                        threading.Event(), lambda before: None)
        self.assertTrue(result["committed"])
        self.assertFalse(result["target_confirmed"])
        self.assertEqual(len(backend.calls), 1)

    def test_gates_and_cancel_never_commit(self):
        for gate in ("machine", "project", "supported", "lease", "cancel", "callback"):
            backend = FakeBackend(); adapter = native(backend); cancel = threading.Event()
            if gate == "machine": adapter.machine_reader = lambda: {"exact_match": False}
            if gate == "project": backend.current["project_id"] = 0
            if gate == "supported": backend.current["supported"] = 0
            if gate == "lease": adapter.lease_reader = lambda: "active"
            if gate == "cancel": cancel.set()
            def callback(before):
                if gate == "callback": cancel.set()
            with self.assertRaises(PreviewError):
                adapter.execute(DailyRequest.parse("win-lock", '{"enabled":true}'), cancel, callback)
            self.assertEqual(backend.calls, [])

    def test_kernel_stale_and_unknown_errors_are_distinct(self):
        for code in (errno.EAGAIN, errno.EIO, errno.EUCLEAN):
            backend = FakeBackend(); backend.error = OSError(code, "injected")
            with self.assertRaises(DailyError) as failure:
                native(backend).execute(DailyRequest.parse("fn-mode", '{"enabled":true}'),
                                        threading.Event(), lambda before: None)
            self.assertEqual(failure.exception.uncertain, code == errno.EUCLEAN)
            self.assertEqual(len(backend.calls), 1)

    def test_logo_expected_state_and_off_target(self):
        backend = FakeBackend()
        native(backend).execute(DailyRequest.parse("logo", '{"state":"off"}'), threading.Event(), lambda before: None)
        before, args = backend.calls[0]
        self.assertEqual(before, state())
        self.assertEqual(args, dict(enabled=False, effect=0, brightness=0, breathing_color=0, rgb=(0,0,0)))


class DailyTasksTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.audit = DailyAudit(Path(self.temp.name) / "audit")
        self.native = NativeFixture()
        self.tasks = DailyTasks(authorizer_factory=lambda action: Authority(), native=self.native, audit=self.audit)
    def tearDown(self): self.tasks.close(); self.temp.cleanup()
    def submit(self, name="one", sender=":1.10"):
        return self.tasks.submit(sender, name, "win-lock", '{"enabled":true}')
    def finish(self, record):
        self.tasks.worker.join(3)
        self.assertFalse(self.tasks.worker.is_alive())
        return self.tasks.get(record["sender"], record["operation_id"])
    def test_success_is_durable_no_replay_on_service_restart(self):
        result = self.finish(self.submit())
        self.assertTrue(result["committed"])
        self.assertEqual(self.audit.load(), result)
        self.tasks.close()
        self.assertTrue(self.native.current["win_key_locked"])
        restarted = DailyTasks(authorizer_factory=lambda action: Authority(), native=self.native, audit=self.audit)
        self.assertTrue(restarted.status()["enabled"])
        self.assertTrue(restarted.status()["current"]["win_key_locked"])
        self.assertEqual(self.native.calls, 1)
        restarted.close()
    def test_busy_owner_lost_reply_and_no_duplicate(self):
        self.native.release.clear()
        r = self.submit(); self.assertTrue(self.native.entered.wait(1))
        for name, code in (("one", "duplicate-request"), ("two", "busy")):
            with self.assertRaises(PreviewError) as failure: self.submit(name)
            self.assertEqual(failure.exception.code, code)
        for method in (self.tasks.get, self.tasks.cancel):
            with self.assertRaises(PreviewError): method(":1.11", r["operation_id"])
        self.assertEqual(self.tasks.find(":1.10", "one")["operation_id"], r["operation_id"])
        self.native.release.set(); result = self.finish(r)
        self.finish(self.submit("peer", ":1.11"))
        self.assertEqual(self.tasks.find(":1.10", "one"), result)
        self.finish(self.submit("next"))
        with self.assertRaises(PreviewError): self.submit("one") # tombstone prevents replay
    def test_cancel_and_disconnect_before_commit(self):
        for name, disconnect in (("cancel", False), ("disconnect", True)):
            self.native.entered.clear(); self.native.release.clear()
            record = self.submit(name)
            self.assertTrue(self.native.entered.wait(1))
            if disconnect:
                self.tasks.disconnect(record["sender"])
                self.tasks.worker.join(2)
                self.assertEqual(self.tasks.records, {})
            else:
                self.tasks.cancel(record["sender"], record["operation_id"])
                self.assertFalse(self.finish(record)["committed"])
            self.assertEqual(self.native.calls, 0)
    def test_disconnect_after_commit_retains_hardware_and_releases_receipt(self):
        self.native.after_commit = lambda: self.tasks.disconnect(":1.10")
        self.submit(); self.tasks.worker.join(2)
        self.assertEqual(self.tasks.records, {})
        self.assertTrue(self.native.current["win_key_locked"])
        self.assertTrue(self.audit.load()["committed"])
    def test_denied_authorization_never_calls_native(self):
        authority = Authority(); authority.authorize = Mock(side_effect=PreviewError("not-authorized", "denied"))
        self.tasks.authorizer_factory = lambda action: authority
        result = self.finish(self.submit())
        self.assertFalse(result["apply_attempted"])
        self.assertFalse(result["committed"])
        self.assertEqual(self.native.calls, 0)
    def test_disk_failure_before_commit_never_writes_and_blocks(self):
        with patch.object(self.audit, "save", side_effect=OSError("disk full")):
            result = self.finish(self.submit())
        self.assertFalse(result["committed"])
        self.assertEqual(self.native.calls, 0)
        self.assertFalse(self.tasks.status()["enabled"])
    def test_terminal_not_published_before_durable_save(self):
        entered, release = threading.Event(), threading.Event()
        original = self.audit.save
        def save(record):
            if record["phase"] == "finished":
                entered.set(); release.wait(2)
            original(record)
        with patch.object(self.audit, "save", side_effect=save):
            r = self.submit()
            self.assertTrue(entered.wait(1))
            try:
                self.assertNotEqual(self.tasks.get(":1.10", r["operation_id"])["phase"], "finished")
                self.assertTrue(self.tasks.status()["busy"])
            finally: release.set()
            self.assertEqual(self.finish(r)["phase"], "finished")
    def test_final_journal_failure_blocks_without_undo(self):
        original = self.audit.save
        def save(record):
            if record["phase"] == "finished": raise OSError("disk full")
            original(record)
        with patch.object(self.audit, "save", side_effect=save): result = self.finish(self.submit())
        self.assertTrue(result["committed"])
        self.assertTrue(result["recovery_unconfirmed"])
        self.assertTrue(self.native.current["win_key_locked"])
        restarted = DailyTasks(authorizer_factory=lambda action: Authority(), native=self.native, audit=self.audit)
        self.assertFalse(restarted.status()["enabled"]); restarted.close()
    def test_unknown_kernel_result_blocks_restart(self):
        def unknown(request, cancel, callback):
            callback(state()); raise DailyError("recovery-unknown", "unknown", attempted=True, uncertain=True)
        self.native.execute = unknown
        result = self.finish(self.submit())
        self.assertTrue(result["recovery_unconfirmed"])
        restarted = DailyTasks(authorizer_factory=lambda action: Authority(), native=self.native, audit=self.audit)
        self.assertFalse(restarted.status()["enabled"]); restarted.close()
    def test_corrupt_or_insecure_journal_blocks_restart(self):
        self.finish(self.submit())
        self.audit.path.write_text('{"phase":"finished"}')
        restarted = DailyTasks(authorizer_factory=lambda action: Authority(), native=self.native, audit=self.audit)
        self.assertFalse(restarted.status()["enabled"]); restarted.close()
        self.audit.path.chmod(0o644)
        with self.assertRaises(PermissionError): self.audit.load()
