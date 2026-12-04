from __future__ import annotations
import copy
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "userspace"))
from mechrevo_cc.preview_requests import PreviewRequest, OPERATIONS
from mechrevo_cc.preview_native import NativePreview
from mechrevo_cc.preview_tasks import PreviewTasks, PreviewAudit
from mechrevo_cc.logo_preview import PreviewError
from mechrevo_cc.backend import SUPPORT_EXPLICIT_LEASE_END, SUPPORT_INPUT_KEY_STATE, SUPPORT_INPUT_KEY_WRITE, SUPPORT_LID_LOGO
from mechrevo_cc.hardware_lease import HardwareTransactionError
from mechrevo_cc.validation_profiles import validation_variant_names
from test_hardware_lease import state, FakeBackend
from test_validation import create_ac, create_hwmon

class Authority:
    def authorize(self, sender, cancel):
        return 1000
    def check_sender(self, sender, uid, cancel):
        if cancel.is_set():
            raise PreviewError("cancelled", "cancelled")

class NativeFixture:
    def __init__(self):
        self.entered = threading.Event()
        self.release = threading.Event()
        self.calls = 0
        self.restore = True
        self.mismatch = False
    def preflight(self, request):
        return {"ready": True, "blockers": []}
    def execute(self, request, cancel, emit):
        emit({"event": "lease-start", "before": {"value": 0}})
        self.calls += 1
        if not self.mismatch:
            emit({"event": "lease-active", "snapshot": {"value": 1}})
        self.entered.set()
        while not self.release.is_set() and not cancel.wait(0.005):
            pass
        emit(dict(event="lease-end", apply_attempted=True,
                  operation_succeeded=not cancel.is_set() and not self.mismatch,
                  rollback_confirmed=self.restore, lease_state="idle" if self.restore else "unknown",
                  restored={"value": 0} if self.restore else None,
                  termination="cancelled" if cancel.is_set() else "deadline"))

class PreviewRequestTests(unittest.TestCase):
    def test_requests_are_finite_and_strict(self):
        valid = {"win-lock": {"enabled": True}, "fn-mode": {"enabled": False},
                 "fan-boost": {"enabled": True}, "fixed-mode": {"mode": "turbo"},
                 "default-fan": {}, "custom-variant": {"variant": validation_variant_names()[0]},
                 "logo": {"state": "off"}}
        self.assertEqual(set(valid), set(OPERATIONS))
        for op, args in valid.items():
            request = PreviewRequest.parse(op, json.dumps(args))
            self.assertEqual(request.arguments, args)
            modified = request.arguments
            modified["duration"] = 90
            self.assertEqual(request.arguments, args)
            for extra in ("duration", "offset", "uid", "sender", "profile"):
                with self.assertRaises(PreviewError):
                    PreviewRequest.parse(op, json.dumps({**args, extra: 1}))
        for raw in ('{"enabled":1}', '{"enabled":true,"enabled":false}', '[]',
                    '{"enabled":NaN}', '{"enabled":null}'):
            with self.assertRaises(PreviewError):
                PreviewRequest.parse("win-lock", raw)
        with self.assertRaises(PreviewError):
            PreviewRequest.parse("set-mux", '{}')

class PreviewTaskTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.audit = PreviewAudit(Path(self.temp.name) / "audit")
        self.native = NativeFixture()
        self.tasks = PreviewTasks(authorizer_factory=lambda action: Authority(), native=self.native, audit=self.audit)
    def tearDown(self):
        self.tasks.close()
        self.temp.cleanup()
    def submit(self, request="one", sender=":1.10"):
        return self.tasks.submit(sender, request, "win-lock", '{"enabled":true}')
    def finished(self, record):
        self.tasks.worker.join(2)
        self.assertFalse(self.tasks.worker.is_alive())
        return self.tasks.get(record["sender"], record["operation_id"])
    def test_cancel_busy_dedup_owner_and_durable_result(self):
        record = self.submit()
        self.assertTrue(self.native.entered.wait(2))
        for request, code in (("one", "duplicate-request"), ("two", "busy")):
            with self.assertRaises(PreviewError) as error:
                self.submit(request)
            self.assertEqual(error.exception.code, code)
        self.assertEqual(self.tasks.find(":1.10", "one")["operation_id"], record["operation_id"])
        for action in (self.tasks.get, self.tasks.cancel):
            with self.assertRaises(PreviewError):
                action(":1.11", record["operation_id"])
        self.tasks.cancel(":1.10", record["operation_id"])
        result = self.finished(record)
        self.assertEqual(result["phase"], "finished")
        self.assertEqual(result["termination"], "cancelled")
        self.assertTrue(result["rollback_confirmed"])
        self.assertFalse(result["operation_succeeded"])
        self.assertEqual(self.audit.load()[0], result)
        self.assertEqual(self.native.calls, 1)
    def test_disconnect_and_close_restore(self):
        record = self.submit()
        self.assertTrue(self.native.entered.wait(2))
        self.tasks.disconnect(":1.11")
        self.assertFalse(self.tasks.cancel_event.is_set())
        self.tasks.disconnect(":1.10")
        self.assertTrue(self.finished(record)["rollback_confirmed"])
        self.native.entered.clear()
        record = self.submit("two")
        self.assertTrue(self.native.entered.wait(2))
        self.tasks.close()
        self.assertTrue(self.tasks.get(":1.10", record["operation_id"])["rollback_confirmed"])
    def test_failed_restoration_blocks_current_and_restarted_service(self):
        self.native.restore = False
        self.native.release.set()
        result = self.finished(self.submit())
        self.assertTrue(result["recovery_unconfirmed"])
        with self.assertRaises(PreviewError):
            self.submit("two")
        restarted = PreviewTasks(authorizer_factory=lambda action: Authority(), native=self.native, audit=self.audit)
        try:
            self.assertFalse(restarted.status()["enabled"])
            with self.assertRaises(PreviewError):
                restarted.get(":1.10", result["operation_id"])
        finally:
            restarted.close()
    def test_target_mismatch_can_restore_without_claiming_success(self):
        self.native.mismatch = True
        self.native.release.set()
        result = self.finished(self.submit())
        self.assertFalse(result["target_confirmed"])
        self.assertFalse(result["operation_succeeded"])
        self.assertTrue(result["rollback_confirmed"])
    def test_denial_and_preflight_failure_do_not_execute(self):
        for method in ("authorize", "preflight"):
            self.tasks.authorizer_factory = lambda action: Authority()
            if method == "authorize":
                denied = Authority()
                denied.authorize = Mock(side_effect=PreviewError("not-authorized", "denied"))
                self.tasks.authorizer_factory = lambda action: denied
            else:
                self.native.preflight = lambda request: {"ready": False, "blockers": ["closed gate"]}
            result = self.finished(self.submit(method))
            self.assertFalse(result["apply_attempted"])
            self.assertFalse(result["recovery_unconfirmed"])
        self.assertEqual(self.native.calls, 0)
    def test_missing_terminal_and_audit_failure_fail_closed(self):
        self.native.execute = lambda *args: None
        result = self.finished(self.submit())
        self.assertTrue(result["recovery_unconfirmed"])
        self.assertFalse(self.tasks.status()["enabled"])
    def test_failed_initial_audit_prevents_authorization_and_apply(self):
        with patch.object(self.audit, "save", side_effect=OSError("disk full")):
            result = self.finished(self.submit())
        self.assertEqual(self.native.calls, 0)
        self.assertFalse(self.tasks.status()["enabled"])
        self.assertTrue(result["recovery_unconfirmed"])
    def test_status_does_not_block_on_audit_io(self):
        entered, release = threading.Event(), threading.Event()
        original = self.audit.save
        def slow(record):
            entered.set()
            release.wait(2)
            original(record)
        with patch.object(self.audit, "save", side_effect=slow):
            record = self.submit()
            self.assertTrue(entered.wait(1))
            done = threading.Event()
            threading.Thread(target=lambda: (self.tasks.status(), done.set())).start()
            try:
                self.assertTrue(done.wait(0.2))
            finally:
                release.set()
            self.tasks.cancel(":1.10", record["operation_id"])
            self.finished(record)
    def test_thread_start_failure_can_be_closed(self):
        with patch("mechrevo_cc.preview_tasks.threading.Thread.start", side_effect=RuntimeError("cannot start")):
            with self.assertRaises(PreviewError):
                self.submit()
        self.tasks.close()

    def test_corrupt_journal_blocks_restart(self):
        self.native.release.set()
        record = self.finished(self.submit())
        del record["apply_attempted"]
        self.audit.save(record)
        restarted = PreviewTasks(authorizer_factory=lambda action: Authority(), native=self.native, audit=self.audit)
        try:
            self.assertFalse(restarted.status()["enabled"])
            self.assertIn("cannot verify", restarted.status()["blocker"])
        finally:
            restarted.close()

class NativePreviewTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        (root / "proc").mkdir()
        create_hwmon(root / "hwmon", "hwmon0", "k10temp", [40])
        create_ac(root / "power", True)
        self.environment = dict(proc_root=root / "proc", hwmon_root=root / "hwmon",
                                power_root=root / "power", load_average=(0.1, 0.1, 0.1), cpu_count=8)
        self.before = state(temperature=40)
        self.before.update(project_id=0x1A, win_key_locked=False, fn_key_enabled=False,
            logo_effectively_on=True, supported=SUPPORT_EXPLICIT_LEASE_END | SUPPORT_INPUT_KEY_STATE |
            SUPPORT_INPUT_KEY_WRITE | SUPPORT_LID_LOGO)
    def tearDown(self):
        self.temp.cleanup()
    def adapter(self, backend, **kwargs):
        clock = iter([0.0, 6.0])
        return NativePreview(backend_factory=lambda writable: backend, snapshot_reader=lambda b: b.snapshot(),
             machine_reader=lambda: {"exact_match": True}, lease_reader=lambda: "idle",
             environment=self.environment, monotonic=lambda: next(clock), **kwargs)
    def test_native_lease_confirms_target_then_restores(self):
        active = {**self.before, "win_key_locked": True}
        backend = FakeBackend([self.before, active, self.before])
        backend.set_input_key_state = Mock()
        events = []
        native = self.adapter(backend)
        self.assertEqual(native.execute(PreviewRequest.parse("win-lock", '{"enabled":true}'),
                                       threading.Event(), events.append), 0)
        backend.set_input_key_state.assert_called_once_with(0, True)
        self.assertEqual(backend.end_calls, 1)
        self.assertTrue(events[-1]["rollback_confirmed"])
        self.assertEqual(events[-1]["lease_state"], "idle")
    def test_immediate_gate_and_machine_failure_never_apply(self):
        for kind in ("gate", "machine"):
            backend = FakeBackend([{**self.before, "writes_enabled": kind != "gate"}])
            backend.set_input_key_state = Mock()
            native = self.adapter(backend)
            if kind == "machine":
                native.machine_reader = lambda: {"exact_match": False}
            events = []
            with self.assertRaises(HardwareTransactionError):
                native.execute(PreviewRequest.parse("win-lock", '{"enabled":true}'), threading.Event(), events.append)
            backend.set_input_key_state.assert_not_called()
            self.assertFalse(events[-1]["apply_attempted"])
    def test_target_mismatch_restores_and_non_idle_does_not_confirm_recovery(self):
        backend = FakeBackend([self.before, self.before, self.before])
        backend.set_input_key_state = Mock()
        events = []
        native = self.adapter(backend)
        with self.assertRaises(HardwareTransactionError):
            native.execute(PreviewRequest.parse("win-lock", '{"enabled":true}'), threading.Event(), events.append)
        self.assertTrue(events[-1]["rollback_confirmed"])
        self.assertFalse(events[-1]["operation_succeeded"])
        backend = FakeBackend([self.before, {**self.before, "win_key_locked": True}, self.before])
        backend.set_input_key_state = Mock()
        native = self.adapter(backend)
        states = iter(["idle", "recovering"])
        native.lease_reader = lambda: next(states)
        with self.assertRaises(HardwareTransactionError):
            native.execute(PreviewRequest.parse("win-lock", '{"enabled":true}'), threading.Event(), events.append)
        self.assertFalse(events[-1]["rollback_confirmed"])
    def test_logo_breathing_uses_scalar_preset_and_real_monitor(self):
        args = dict(state="on", effect="breathing", color="cyan", brightness=3)
        active = {**self.before, "logo_effect_name": "breathing", "logo_brightness": 3, "logo_breathing_color": 7}
        backend = FakeBackend([self.before, active, self.before])
        backend.set_lid_logo = Mock()
        events = []
        self.adapter(backend).execute(PreviewRequest.parse("logo", json.dumps(args)), threading.Event(), events.append)
        backend.set_lid_logo.assert_called_once_with(enabled=True, effect=1, brightness=3, breathing_color=7, rgb=(0, 0, 0))
        self.assertTrue(events[-1]["operation_succeeded"])
    def test_named_operations_reuse_backend_contracts(self):
        native = NativePreview()
        cases = [("fn-mode", {"enabled": True}, "set_input_key_state", (1, True)),
                 ("fixed-mode", {"mode": "turbo"}, "set_fixed_profile_ec", (2,)),
                 ("fan-boost", {"enabled": False}, "set_fan_boost", (False,)),
                 ("default-fan", {}, "restore_default_fan", ())]
        for op, args, method, values in cases:
            backend = Mock()
            apply, _, _ = native._callbacks(PreviewRequest.parse(op, json.dumps(args)))
            apply(backend, self.before)
            getattr(backend, method).assert_called_once_with(*values)
        for variant in validation_variant_names():
            backend = Mock()
            apply, _, _ = native._callbacks(PreviewRequest.parse("custom-variant", json.dumps({"variant": variant})))
            apply(backend, self.before)
            self.assertEqual(backend.set_custom_profile.call_count, 1)

if __name__ == "__main__":
    unittest.main()
