import json
import unittest
from unittest.mock import Mock, patch
from gi.repository import Gio
from mechrevo_cc_gui.daily_protocol import DailyReplyContract
from mechrevo_cc_gui.daily_client import DailyClient
from mechrevo_cc_gui.preview_protocol import PreviewCallError
from mechrevo_cc.service import run


def record(**changes):
    value = dict(operation_id='a'*32, request_id='one', sender=':1.10', uid=1000,
                 operation='win-lock', arguments={'enabled': True}, phase='finished', generation=4,
                 committed=True, operation_succeeded=True, apply_attempted=True, target_confirmed=True,
                 recovery_unconfirmed=False, before={'win_key_locked': False},
                 current={'win_key_locked': True}, outcome='committed', error=None)
    value.update(changes)
    return value


def reply(value): return json.dumps({'ok': True, 'result': value})


class DailyProtocolTests(unittest.TestCase):
    def contract(self):
        contract = DailyReplyContract()
        contract.begin(':1.10', 'one', 'win-lock', '{"enabled":true}')
        return contract
    def test_committed_receipt_and_postcommit_read_failure(self):
        for changes in ({}, {'target_confirmed': False, 'current': None, 'readback_error': 'unavailable'}):
            c = self.contract()
            c.consume('Get', reply(record(**changes)))
            self.assertFalse(c.pending)
            self.assertTrue(c.can_reconnect)
    def test_wrong_identity_and_forged_success_remain_pending(self):
        for changes in ({'sender': ':1.11'}, {'request_id': 'other'}, {'arguments': {'enabled': False}},
                        {'uid': None}, {'before': None}, {'apply_attempted': False}, {'committed': False},
                        {'current': {'win_key_locked': False}}, {'committed': 1}, {'outcome': 'not-committed'}):
            with self.subTest(changes=changes):
                c = self.contract()
                with self.assertRaises(ValueError): c.consume('Get', reply(record(**changes)))
                self.assertTrue(c.pending)
    def test_monotonic_progress_and_terminal_immutability(self):
        c = self.contract()
        pending = record(phase='applying', generation=2, committed=False, operation_succeeded=False,
                         target_confirmed=False, current=None, recovery_unconfirmed=True, outcome=None)
        c.consume('Start', reply(pending))
        for changes in ({'generation': 1}, {'operation_id': 'b'*32}, {'before': {'win_key_locked': True}}, {'uid': 0}):
            with self.assertRaises(ValueError): c.consume('Get', reply({**pending, **changes}))
        c.consume('Get', reply(record()))
        with self.assertRaises(ValueError): c.consume('Get', reply(record(generation=5)))
    def test_unknown_blocks_reconnect_and_never_replays(self):
        c = self.contract()
        c.consume('Get', reply(record(committed=False, operation_succeeded=False, target_confirmed=False,
                                     current=None, recovery_unconfirmed=True, outcome='unknown')))
        self.assertFalse(c.can_reconnect)
        with self.assertRaises(PreviewCallError): c.begin(':1.10', 'two', 'fn-mode', '{"enabled":true}')
    def test_lost_start_find_not_found_and_duplicate_are_distinct(self):
        c = self.contract()
        encoded = lambda code: json.dumps({'ok': False, 'error': {'code': code, 'message': code}})
        c.consume('Start', encoded('duplicate-request'))
        self.assertTrue(c.pending)
        c.consume('Find', encoded('not-found'))
        self.assertFalse(c.pending)
    def test_status_requires_readback_and_bounded_operations(self):
        c = DailyReplyContract()
        status = dict(enabled=True, busy=False, blocker=None, lifecycle='commit-until-next-change',
                      operations=['win-lock', 'fn-mode', 'logo'], current={})
        c.consume('Status', reply(status))
        for changes in ({'current': None}, {'operations': ['set-mux']}, {'lifecycle': 'preview'}, {'enabled': 1}):
            with self.assertRaises(ValueError): c.consume('Status', reply({**status, **changes}))

    def test_mode_receipt_distinguishes_hardware_commit_from_ppd_result(self):
        for state in ('confirmed', 'failed', 'mode-changed'):
            c = DailyReplyContract()
            c.begin(':1.10', 'one', 'fixed-mode', '{"mode":"turbo"}')
            value = record(operation='fixed-mode', arguments={'mode': 'turbo'},
                           before={'mode_name': 'balanced', 'fan_boost': True},
                           current={'mode_name': 'turbo', 'fan_boost': False},
                           ppd_sync={'state': state, 'target_profile': 'performance',
                                     'active_profile': 'performance' if state == 'confirmed' else 'balanced',
                                     'error': 'denied' if state == 'failed' else None})
            c.consume('Get', reply(value))
            self.assertTrue(c.can_reconnect)

    def test_forged_or_missing_ppd_receipt_cannot_complete_mode_request(self):
        valid = dict(state='confirmed', target_profile='performance', active_profile='performance', error=None)
        for sync in (None, {**valid, 'target_profile': 'balanced'},
                     {**valid, 'active_profile': 'balanced'}, {**valid, 'error': 'denied'}):
            c = DailyReplyContract()
            c.begin(':1.10', 'one', 'fixed-mode', '{"mode":"turbo"}')
            value = record(operation='fixed-mode', arguments={'mode': 'turbo'},
                           current={'mode_name': 'turbo', 'fan_boost': False})
            if sync is not None: value['ppd_sync'] = sync
            with self.assertRaises(ValueError): c.consume('Get', reply(value))
            self.assertTrue(c.pending)
        c = self.contract()
        with self.assertRaises(ValueError): c.consume('Get', reply(record(ppd_sync=valid)))
    def test_native_service_disallows_session_bus_and_mixed_experiments(self):
        with self.assertRaises(ValueError): run(Gio.BusType.SESSION, daily_controls_enabled=True)
        with self.assertRaises(ValueError): run(Gio.BusType.SYSTEM, daily_controls_enabled=True, previews_enabled=True)

    def test_power_receipt_requires_its_own_readback_and_no_ppd_claim(self):
        for op, field in (('shutdown-usb', 'usb_charger_enabled'), ('ac-recovery', 'ac_recovery_enabled')):
            def contract():
                c = DailyReplyContract(); c.begin(':1.10', 'one', op, '{"enabled":true}'); return c
            value = record(operation=op, arguments={'enabled': True}, before={field: False}, current={field: True})
            c = contract(); c.consume('Get', reply(value)); self.assertTrue(c.can_reconnect)
            for changes in ({'current': {field: 1}}, {'current': {'fn_key_enabled': True}},
                            {'arguments': {'enabled': False}}, {'operation': 'fn-mode'},
                            {'ppd_sync': {'state': 'confirmed'}}):
                c = contract()
                with self.assertRaises(ValueError): c.consume('Get', reply({**value, **changes}))
                self.assertTrue(c.pending)

    def test_client_pins_settings_interface_and_contract_after_reconnect(self):
        client = DailyClient(bus_type=Gio.BusType.SESSION)
        connection = Mock(); connection.get_unique_name.return_value=':1.10'
        connection.call_sync.return_value.unpack.return_value = (reply(record()),)
        client.connection, client.owner = connection, ':1.20'
        client.call('Start', 'one', 'win-lock', '{"enabled":true}')
        args = connection.call_sync.call_args.args
        self.assertEqual(args[:3], (':1.20', '/org/mechrevo/ControlCenter1/Settings', 'org.mechrevo.ControlCenter.Settings1'))
        with patch.object(client, '_connection', return_value=Mock()): client.reconnect()
        self.assertIsInstance(client.contract, DailyReplyContract)
