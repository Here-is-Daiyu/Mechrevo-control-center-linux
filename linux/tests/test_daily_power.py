import ctypes
import errno
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

LINUX = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LINUX / "userspace"))
from mechrevo_cc.backend import (Backend, DailyPowerRequest, MCC_IOC_SET_DAILY_POWER,
                                SUPPORT_DAILY_POWER, SUPPORT_USB_CHARGER_READ)
from mechrevo_cc.daily_controls import DailyRequest, DailyError, POWER_OPERATIONS, target_matches
from mechrevo_cc.daily_tasks import DailyAudit, DailyTasks
from mechrevo_cc.logo_preview import PreviewError
from mechrevo_cc.preview_requests import PreviewRequest
from test_daily_controls import FakeBackend, native, Authority


class DailyPowerTests(unittest.TestCase):
    def execute(self, backend, operation, enabled=True):
        return native(backend).execute(DailyRequest.parse(operation, json.dumps({"enabled": enabled})),
                                       threading.Event(), lambda before: None)

    def test_strict_named_requests_never_become_short_previews(self):
        for op in POWER_OPERATIONS:
            self.assertEqual(DailyRequest.parse(op, '{"enabled":true}').policy_action,
                             "org.mechrevo.controlcenter.set-" + op)
            with self.assertRaises(PreviewError): PreviewRequest.parse(op, '{"enabled":true}')
            for raw in ('{}', '[]', 'null', '{"enabled":1}', '{"enabled":null}',
                        '{"enabled":true,"enabled":false}', '{"enabled":true,"offset":1895}',
                        '{"enabled":NaN}', ' ' * 5000):
                with self.subTest(op=op, raw=raw[:80]), self.assertRaises(PreviewError):
                    DailyRequest.parse(op, raw)

    def test_abi_and_backend_encode_only_selector_expected_target(self):
        self.assertEqual(ctypes.sizeof(DailyPowerRequest), 8)
        self.assertEqual(MCC_IOC_SET_DAILY_POWER & 255, 0x0e)
        backend = Backend.__new__(Backend); backend._fd = 9
        with patch('mechrevo_cc.backend.fcntl.ioctl') as ioctl:
            for selector in (0, 1):
                backend.set_daily_power(selector, False, True)
                fd, command, request, mutate = ioctl.call_args.args
                self.assertEqual((fd, command, request.api_version, request.selector,
                                  request.expected, request.value, request.reserved, mutate),
                                 (9, MCC_IOC_SET_DAILY_POWER, 9, selector, 0, 1, 0, False))
            ioctl.reset_mock()
            for args in ((2, False, True), (True, False, True), (0, 0, True), (0, False, 1)):
                with self.assertRaises(ValueError): backend.set_daily_power(*args)
            ioctl.assert_not_called()

    def test_on_off_readback_preserves_other_controls(self):
        for op, (selector, field, _support) in POWER_OPERATIONS.items():
            backend = FakeBackend(); original = backend.snapshot()
            for enabled in (True, False):
                result = self.execute(backend, op, enabled)
                self.assertTrue(result['committed'] and result['target_confirmed'])
                self.assertNotIn('ppd_sync', result)
                self.assertEqual(backend.calls[-1], (selector, not enabled, enabled))
                self.assertEqual(backend.current[field], enabled)
                self.assertEqual({k: v for k, v in backend.current.items() if k != field},
                                 {k: v for k, v in original.items() if k != field})

    def test_old_module_or_missing_state_hides_only_unsupported_power_entries(self):
        backend = FakeBackend(); backend.current['supported'] &= ~SUPPORT_DAILY_POWER
        self.assertEqual(native(backend).status()['operations'], ['win-lock', 'fn-mode', 'logo'])
        for op in POWER_OPERATIONS:
            with self.assertRaises(DailyError): self.execute(backend, op)
        backend.current['supported'] |= SUPPORT_DAILY_POWER
        backend.current['supported'] &= ~SUPPORT_USB_CHARGER_READ
        self.assertNotIn('shutdown-usb', native(backend).status()['operations'])
        self.assertIn('ac-recovery', native(backend).status()['operations'])
        backend.current['ac_recovery_enabled'] = 1
        self.assertNotIn('ac-recovery', native(backend).status()['operations'])
        with self.assertRaises(DailyError): self.execute(backend, 'ac-recovery')
        self.assertEqual(backend.calls, [])

    def test_postcommit_read_failure_retains_committed_setting(self):
        for op, (_selector, field, _support) in POWER_OPERATIONS.items():
            backend = FakeBackend(); backend.read_error = OSError('unavailable')
            result = self.execute(backend, op)
            self.assertTrue(result['committed'] and backend.current[field])
            self.assertFalse(result['target_confirmed'])
            self.assertEqual(len(backend.calls), 1)

    def test_expected_state_and_authorization_callback_precede_commit(self):
        backend = FakeBackend(); adapter = native(backend); observed = []
        def before_commit(before):
            observed.append(before['usb_charger_enabled'])
            raise PreviewError('not-authorized', 'sender disappeared')
        with self.assertRaises(PreviewError):
            adapter.execute(DailyRequest.parse('shutdown-usb', '{"enabled":true}'), threading.Event(), before_commit)
        self.assertEqual(observed, [False]); self.assertEqual(backend.calls, [])

    def test_trigger_busy_and_unknown_recovery_are_distinct(self):
        for err, code in ((errno.EBUSY, 'busy'), (errno.EAGAIN, 'state-changed'),
                          (errno.EUCLEAN, 'recovery-unknown')):
            backend = FakeBackend(); backend.error = OSError(err, 'injected')
            with self.assertRaises(DailyError) as failure: self.execute(backend, 'shutdown-usb')
            self.assertEqual(failure.exception.code, code)
            self.assertEqual(failure.exception.uncertain, err == errno.EUCLEAN)
            self.assertEqual(len(backend.calls), 1)

    def test_power_receipts_bind_the_correct_boolean_field(self):
        for op, (_selector, field, _support) in POWER_OPERATIONS.items():
            request = DailyRequest.parse(op, '{"enabled":true}')
            self.assertTrue(target_matches(request, {field: True}))
            for wrong in ({'fn_key_enabled': True}, {field: 1}, {field: False}, {}):
                self.assertFalse(target_matches(request, wrong))

    def test_both_settings_are_durable_and_service_restart_never_replays(self):
        backend = FakeBackend(); actions = []
        def authorizer(action): actions.append(action); return Authority()
        with tempfile.TemporaryDirectory() as directory:
            audit = DailyAudit(Path(directory) / 'audit')
            tasks = DailyTasks(authorizer_factory=authorizer, native=native(backend), audit=audit)
            try:
                for i, op in enumerate(POWER_OPERATIONS):
                    record = tasks.submit(':1.10', str(i), op, '{"enabled":true}')
                    tasks.worker.join(3); self.assertFalse(tasks.worker.is_alive())
                    self.assertTrue(tasks.get(':1.10', record['operation_id'])['committed'])
                self.assertEqual(actions, ['org.mechrevo.controlcenter.set-'+op for op in POWER_OPERATIONS])
            finally: tasks.close()
            restarted = DailyTasks(authorizer_factory=authorizer, native=native(backend), audit=audit)
            try:
                self.assertTrue(restarted.status()['current']['usb_charger_enabled'])
                self.assertTrue(restarted.status()['current']['ac_recovery_enabled'])
                self.assertEqual(len(backend.calls), 2)
            finally: restarted.close()
