"""Lock state, persistence and real daily-task serialization without hardware."""
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'userspace'))
from mechrevo_cc.lock_logo import LogoLockPolicy, LogindSessions, restore_request, logo_signature
from mechrevo_cc.profile import logo_color_raw
from mechrevo_cc.daily_controls import DailyRequest, NativeDailyControls
from mechrevo_cc.daily_tasks import DailyTasks, DailyAudit
from mechrevo_cc import supply_policy
from test_daily_controls import FakeBackend


class Sessions:
    def __init__(self): self.values = {}; self.error = False
    def read(self):
        if self.error: raise RuntimeError('logind offline')
        return dict(self.values)


class LockLogoTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.sessions = Sessions()
        self.policy = LogoLockPolicy(self.root / 'policy.json', self.sessions)
        self.backend = FakeBackend()
        self.native = NativeDailyControls(backend_factory=lambda writable: self.backend,
            snapshot_reader=lambda b: b.snapshot(), machine_reader=lambda: {'exact_match': True},
            lease_reader=lambda: 'idle', lock_policy=self.policy)
        class NoInteractiveAuthorization:
            def __call__(self, action): raise AssertionError('no polkit while locked')
        self.tasks = DailyTasks(authorizer_factory=NoInteractiveAuthorization(), native=self.native,
                                audit=DailyAudit(self.root / 'audit'))
        self.addCleanup(self.tasks.close)
        self.session = ('/org/freedesktop/login1/session/c2', 1000)
        self.sessions.values[self.session] = False

    def poll(self):
        self.policy.poll_once(self.tasks, ':1.20')
        if self.tasks.worker is not None:
            self.tasks.worker.join(2)
            self.assertFalse(self.tasks.worker.is_alive())

    def test_supply_logo_only_reapplies_lit_snapshot_once_after_stable_edge(self):
        policy = supply_policy.SupplyLogoPolicy(self.tasks, ':1.20', self.policy)
        rules = supply_policy.validate(dict(ac=dict(mode='keep', brightness=None),
                                           battery=dict(mode='keep', brightness=None, reapply_logo=True)))
        before = logo_signature(self.backend.current)
        with patch.object(supply_policy, 'read_config', return_value=rules), \
                patch.object(supply_policy, 'power_source', return_value='battery'):
            for now, source in [(0, 'battery'), (10, 'battery'), (12, 'ac'), (20, 'ac'),
                                (22, 'battery'), (24, 'ac'), (26, 'battery'), (32, 'battery')]:
                policy.observe(rules, source, now)
            self.assertIsNone(self.tasks.worker)
            policy.observe(rules, 'battery', 34)
            self.tasks.worker.join(2)
            policy.observe(rules, 'battery', 36)
            self.assertEqual(self.tasks.audit.load()['origin'], 'power-logo')
            self.assertEqual(logo_signature(self.backend.current), before)
            for locked, level in ((True, 3), (False, 0)):
                self.sessions.values[self.session] = locked
                self.backend.current['logo_brightness'] = level
                policy.observe(rules, 'ac', 40, gap=True)
                policy.observe(rules, 'battery', 42)
                policy.observe(rules, 'battery', 50)
            self.assertEqual(len(self.backend.calls), 1)

    def test_supply_logo_keeps_intervening_manual_change(self):
        policy = supply_policy.SupplyLogoPolicy(self.tasks, ':1.20', self.policy)
        rules = dict(ac=dict(mode='keep', brightness=None),
                     battery=dict(mode='keep', brightness=None, reapply_logo=True))
        original = self.native.execute
        def changed(*args):
            self.backend.current['logo_brightness'] = 0
            return original(*args)
        self.native.execute = changed
        with patch.object(supply_policy, 'read_config', return_value=rules), \
                patch.object(supply_policy, 'power_source', return_value='battery'):
            policy.observe(rules, 'ac', 0)
            policy.observe(rules, 'battery', 2)
            policy.observe(rules, 'battery', 10)
            self.tasks.worker.join(2)
        self.assertEqual(self.backend.calls, [])
        self.assertEqual(self.tasks.audit.load()['error_code'], 'cancelled')

    def test_default_off_and_policy_persistence_without_hardware_writes(self):
        self.sessions.values[self.session] = True
        self.poll(); self.assertEqual(self.backend.calls, [])
        result = self.native.execute(DailyRequest.parse('logo-on-lock', '{"enabled":true}'),
                                     threading.Event(), lambda before: None)
        self.assertTrue(result['committed'] and result['target_confirmed'])
        self.assertEqual(self.backend.calls, [])
        self.assertTrue(LogoLockPolicy(self.policy.path, self.sessions).enabled)
        self.assertEqual(os.stat(self.policy.path).st_mode & 0o777, 0o600)

    def test_lock_once_unlock_restores_and_relock_rearms(self):
        self.policy.configure(True)
        self.poll(); self.assertEqual(self.backend.calls, [])
        self.sessions.values[self.session] = True
        self.poll()
        self.assertEqual(len(self.backend.calls), 1)

        receipt = self.tasks.audit.load()
        self.assertEqual(receipt['operation'], 'logo')
        self.assertEqual(receipt['arguments'], {'state': 'off'})
        self.assertEqual(receipt['uid'], 1000)
        self.assertTrue(receipt['committed'] and receipt['target_confirmed'])
        self.sessions.error = True
        self.poll()
        self.sessions.error = False
        self.poll(); self.assertEqual(len(self.backend.calls), 1)
        self.sessions.values[self.session] = False
        self.poll(); self.poll(); self.assertEqual(len(self.backend.calls), 2)
        self.assertEqual(self.backend.current['logo_brightness'], 3)
        self.assertEqual(self.tasks.audit.load()['origin'], 'session-unlock')
        self.assertTrue(self.tasks.audit.load()['target_confirmed'])
        self.sessions.values[self.session] = True
        self.poll(); self.assertEqual(len(self.backend.calls), 3)

    def lock_off(self):
        self.policy.configure(True)
        self.sessions.values[self.session] = True
        self.poll(); self.poll()

    def test_restore_single_breathing_mix_preserves_exact_original_state(self):
        for effect, color in ((0, 0), (1, 7), (2, 0)):
            self.backend.current.update(logo_effect=effect,
                logo_effect_name=('single', 'breathing', 'mix')[effect], logo_breathing_color=color)
            before = logo_signature(self.backend.current)
            self.lock_off()
            self.sessions.values[self.session] = False
            self.poll(); self.poll()
            self.assertEqual(logo_signature(self.backend.current), before)

    def test_rgb_inverse_is_exact_for_every_representable_raw_channel(self):
        for raw in range(51):
            snapshot = dict(self.backend.current, logo_red_raw=raw)
            request = DailyRequest.parse('logo', restore_request(snapshot))
            self.assertEqual(logo_color_raw(request.arguments['rgb'][0]), raw)
        self.assertIsNone(restore_request(dict(self.backend.current, logo_red_raw=51)))

    def test_original_off_is_not_relighted(self):
        self.backend.current['logo_brightness'] = 0
        self.lock_off()
        self.sessions.values[self.session] = False
        self.poll(); self.poll()
        self.assertEqual(len(self.backend.calls), 1)
        self.assertEqual(self.backend.current['logo_brightness'], 0)

    def test_unknown_post_off_readback_never_arms_restore(self):
        self.backend.read_error = OSError('readback lost')
        self.lock_off()
        self.sessions.values[self.session] = False
        self.poll(); self.poll()
        self.assertEqual(len(self.backend.calls), 1)

    def test_manual_off_or_external_change_cancels_restore(self):
        for manual in (True, False):
            self.backend.current['logo_brightness'] = 3
            self.lock_off()
            if manual:
                self.tasks.authorizer_factory = lambda _action: __import__('test_daily_controls').Authority()
                self.tasks.submit(':1.21', 'manual-off', 'logo', '{"state":"off"}')
                self.tasks.worker.join(2)
            else:
                self.backend.current['logo_red_raw'] += 1
            count = len(self.backend.calls)
            self.sessions.values[self.session] = False
            self.poll(); self.poll()
            self.assertEqual(len(self.backend.calls), count)
            self.assertEqual(self.backend.current['logo_brightness'], 0)

    def test_disable_or_disappeared_session_or_restart_drops_restore(self):
        for reason in ('disable', 'session-gone', 'restart'):
            self.backend.current['logo_brightness'] = 3
            self.sessions.values[self.session] = False
            self.lock_off()
            if reason == 'disable': self.policy.configure(False)
            if reason == 'restart': self.policy = LogoLockPolicy(self.policy.path, self.sessions)
            if reason == 'session-gone': self.sessions.values.clear()
            else: self.sessions.values[self.session] = False
            count = len(self.backend.calls)
            self.poll(); self.poll()
            self.assertEqual(len(self.backend.calls), count)

    def test_busy_unlock_retries_but_relock_before_commit_cancels(self):
        self.lock_off()
        self.sessions.values[self.session] = False
        self.tasks.active = 'manual'
        self.poll()
        self.assertIsNotNone(self.policy.saved)
        self.tasks.active = None
        original = self.native.execute
        def relocked(*args):
            self.sessions.values[self.session] = True
            return original(*args)
        self.native.execute = relocked
        self.poll()
        self.assertEqual(len(self.backend.calls), 1)
        self.assertFalse(self.tasks.audit.load()['committed'])
        self.assertEqual(self.tasks.audit.load()['origin'], 'session-unlock')

    def test_external_change_between_unlock_admission_and_ioctl_is_preserved(self):
        self.lock_off()
        self.sessions.values[self.session] = False
        original = self.native.execute
        def modified(*args):
            self.backend.current['logo_brightness'] = 1
            return original(*args)
        self.native.execute = modified
        self.poll(); self.poll()
        self.assertEqual(len(self.backend.calls), 1)
        self.assertEqual(self.backend.current['logo_brightness'], 1)

    def test_other_locked_local_session_delays_restore_without_duplicate_off(self):
        self.lock_off()
        other = ('/org/freedesktop/login1/session/c3', 1001)
        self.sessions.values[other] = True
        self.poll(); self.poll()
        self.sessions.values[self.session] = False
        self.poll()
        self.assertEqual(len(self.backend.calls), 1)
        self.sessions.values[other] = False
        self.poll(); self.poll()
        self.assertEqual(len(self.backend.calls), 2)
        self.assertEqual(self.backend.current['logo_brightness'], 3)

    def test_unlock_during_admission_cancels_before_commit(self):
        self.policy.configure(True)
        self.sessions.values[self.session] = True
        original = self.native.execute
        def unlocked(*args):
            self.sessions.values[self.session] = False
            return original(*args)
        self.native.execute = unlocked
        self.poll()
        self.assertEqual(self.backend.calls, [])
        self.assertFalse(self.tasks.audit.load()['committed'])
        self.assertFalse(self.tasks.audit.load()['recovery_unconfirmed'])

    def test_busy_does_not_queue_and_can_retry_while_still_locked(self):
        self.policy.configure(True)
        self.sessions.values[self.session] = True
        self.tasks.active = 'manual'
        self.policy.poll_once(self.tasks, ':1.20')
        self.assertEqual(self.policy.handled, set())
        self.tasks.active = None
        self.poll(); self.assertEqual(len(self.backend.calls), 1)

    def test_error_is_not_replayed_on_every_poll(self):
        self.policy.configure(True)
        self.sessions.values[self.session] = True
        self.backend.error = OSError(16, 'busy')
        self.poll(); self.poll(); self.poll()
        self.assertEqual(len(self.backend.calls), 1)
        self.assertEqual(self.policy.status()['last_result']['outcome'], 'not-committed')
        self.assertIsNotNone(self.policy.status()['last_result']['error'])

    def test_corrupt_policy_never_arms_observer_and_disable_needs_no_backend(self):
        self.policy.path.write_text('{"enabled":1}')
        policy = LogoLockPolicy(self.policy.path, self.sessions)
        self.assertFalse(policy.enabled)
        self.assertIsNotNone(policy.error)
        self.native.backend_factory = lambda writable: (_ for _ in ()).throw(OSError('module missing'))
        self.policy.configure(True)
        result = self.native.execute(DailyRequest.parse('logo-on-lock', '{"enabled":false}'),
                                     threading.Event(), lambda before: None)
        self.assertTrue(result['committed'])
        self.assertFalse(self.policy.enabled)
        self.assertEqual(self.native.status()['operations'], ['logo-on-lock'])

    def test_logind_filters_remote_greeter_tty_inactive_and_unknown(self):
        # Execute the production property filter, not an equivalent fake filter.
        reader = LogindSessions(None)
        base = dict(Remote=False, Active=True, Type='wayland', Class='user',
                    Seat=('seat0', '/seat'), User=(1000, '/user'), LockedHint=True)
        variants = [base] + [dict(base, **change) for change in (
            {'Remote': True}, {'Active': False}, {'Type': 'tty'}, {'Class': 'greeter'},
            {'Seat': ('', '/')}, {'User': (1001, '/')}, {'LockedHint': 1})]
        def call(path, interface, method, params, signature):
            if method == 'ListSessions':
                return ([(str(i), 1000, 'user', 'seat0', '/session/' + str(i))
                         for i in range(len(variants))],)
            return (variants[int(path.rsplit('/', 1)[1])],)
        reader._call = call
        self.assertEqual(reader.read(), {('/session/0', 1000): True})


if __name__ == '__main__': unittest.main()
