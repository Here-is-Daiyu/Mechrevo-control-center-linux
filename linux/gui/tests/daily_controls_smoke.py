#!/usr/bin/env python3
"""Private D-Bus, real GTK/polkit adapter, fake EC retained across service restart."""
import copy
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from gi.repository import Gio, GLib, GLibUnix
from mechrevo_cc.service import BUS_NAME
from mechrevo_cc.daily_service import DailyDbusService, INTERFACE, PATH
from mechrevo_cc.daily_tasks import DailyTasks, DailyAudit
from mechrevo_cc.daily_controls import NativeDailyControls, POLICY_ACTIONS
from mechrevo_cc.lock_logo import LogoLockPolicy, LogindSessions
from mechrevo_cc.preview_authorization import PolkitDailyAuthorizer
from mechrevo_cc.logo_preview import require_not_cancelled
from logo_preview_admission_smoke import AUTHORITY, AUTH_PATH, AUTH_IFACE, AUTH_XML, connect, wait_for
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'tests'))
from test_daily_controls import FakeBackend, state
from test_daily_performance import PerformanceBackend, fixture as performance_fixture

FIXTURE = 'org.mechrevo.DailyFixture1'
XML = f'''<node><interface name="{FIXTURE}">
<method name="Configure"><arg type="s" direction="in"/></method>
<method name="Stats"><arg type="s" direction="out"/></method>
</interface></node>'''


def serve(root):
    connection = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    loop = GLib.MainLoop()
    hardware = root / 'fake-hardware.json'
    class Backend(PerformanceBackend):
        def set_webcam(self, expected, enabled):
            assert self.current["webcam_enabled"] == expected
            self.current["webcam_enabled"] = enabled
            self.calls.append(("webcam", expected, enabled))
            hardware.write_text(json.dumps(self.current))
        def set_daily_input(self, *args):
            super().set_daily_input(*args)
            hardware.write_text(json.dumps(self.current))
        def set_daily_logo(self, *args, **kwargs):
            super().set_daily_logo(*args, **kwargs)
            hardware.write_text(json.dumps(self.current))
        def set_daily_performance(self, *args, **kwargs):
            super().set_daily_performance(*args, **kwargs)
            hardware.write_text(json.dumps(self.current))
        def set_daily_power(self, *args, **kwargs):
            super().set_daily_power(*args, **kwargs)
            hardware.write_text(json.dumps(self.current))
    from mechrevo_cc import daily_controls
    from mechrevo_cc.backend import SUPPORT_WEBCAM
    backend = Backend()
    backend.current["supported"] |= SUPPORT_WEBCAM
    backend.current["webcam_enabled"] = True
    daily_controls.webcam_interfaces_match = lambda enabled: backend.current["webcam_enabled"] == enabled
    if hardware.exists(): backend.current = json.loads(hardware.read_text())
    native, _observer, _ppd = performance_fixture(backend, settings_path=root / 'profile-sync.json')
    original_execute = native.execute
    release = threading.Event(); release.set()
    scenario = 'allow'; subjects = []
    def execute(request, cancel, callback):
        while not release.wait(.005): require_not_cancelled(cancel)
        return original_execute(request, cancel, callback)
    native.execute = execute
    tasks = DailyTasks(authorizer_factory=lambda action: PolkitDailyAuthorizer(connection, action, timeout_ms=500),
                       native=native, audit=DailyAudit(root / 'audit'))
    policy = LogoLockPolicy(root / 'audit' / 'lock-logo.json', LogindSessions(connection))
    native.lock_policy = policy
    service = DailyDbusService(connection, tasks=tasks)
    props = {'Remote': GLib.Variant('b', False), 'Active': GLib.Variant('b', True),
             'Type': GLib.Variant('s', 'wayland'), 'Class': GLib.Variant('s', 'user'),
             'Seat': GLib.Variant('(so)', ('seat0', '/seat0')),
             'User': GLib.Variant('(uo)', (1000, '/user1000')),
             'LockedHint': GLib.Variant('b', False)}
    def fixture_call(_c, _s, _p, _i, method, args, invocation):
        nonlocal scenario
        if method == 'Configure':
            scenario = args.unpack()[0]
            if scenario in ('lock', 'unlock'):
                props['LockedHint'] = GLib.Variant('b', scenario == 'lock')
            release.clear() if scenario == 'hold' else release.set()
            invocation.return_value(GLib.Variant('()', ()))
        else:
            with tasks.lock:
                stats = dict(calls=len(backend.calls), current=backend.snapshot(), subjects=subjects,
                             records=copy.deepcopy(list(tasks.records.values())), busy=tasks.active is not None, policy=policy.status())
            invocation.return_value(GLib.Variant('(s)', (json.dumps(stats),)))
    def authorize(_c, _s, _p, _i, _m, args, invocation):
        subject, action, _details, _flags, _cancel = args.unpack()
        subjects.append(dict(sender=subject[1]['name'], action=action))
        invocation.return_value(GLib.Variant('((bba{ss}))', ((scenario != 'deny', False, {}),)))
    registrations = [connection.register_object('/Fixture', Gio.DBusNodeInfo.new_for_xml(XML).interfaces[0], fixture_call, None, None),
                     connection.register_object(AUTH_PATH, Gio.DBusNodeInfo.new_for_xml(AUTH_XML).interfaces[0], authorize, None, None)]
    manager_xml = '<node><interface name="org.freedesktop.login1.Manager"><method name="ListSessions"><arg type="a(susso)" direction="out"/></method></interface></node>'
    session_xml = '<node><interface name="org.freedesktop.login1.Session">' + ''.join(
        f'<property name="{name}" type="{value.get_type_string()}" access="read"/>'
        for name, value in props.items()) + '</interface></node>'
    def list_sessions(_c, _s, _p, _i, _m, _a, invocation):
        invocation.return_value(GLib.Variant('(a(susso))', ([('c2', 1000, 'user', 'seat0', '/session2')],)))
    registrations.extend([
        connection.register_object('/org/freedesktop/login1', Gio.DBusNodeInfo.new_for_xml(manager_xml).interfaces[0], list_sessions, None, None),
        connection.register_object('/session2', Gio.DBusNodeInfo.new_for_xml(session_xml).interfaces[0], None,
                                   lambda _c, _s, _p, _i, name: props[name], None)])
    for name in (BUS_NAME, AUTHORITY, 'org.freedesktop.login1'):
        result = connection.call_sync('org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus',
            'RequestName', GLib.Variant('(su)', (name, 0)), None, Gio.DBusCallFlags.NONE, 1000, None)
        assert result.unpack()[0] == 1
    policy.start(tasks, connection.get_unique_name())
    GLibUnix.signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, lambda: (loop.quit(), False)[1])
    try: loop.run()
    finally:
        policy.close()
        service.close()
        for registration in registrations: connection.unregister_object(registration)


def call(connection, method, *args, fixture=False):
    result = connection.call_sync(BUS_NAME, '/Fixture' if fixture else PATH, FIXTURE if fixture else INTERFACE,
        method, GLib.Variant('('+'s'*len(args)+')', args) if args else None, None,
        Gio.DBusCallFlags.NO_AUTO_START, 1500, None).unpack()
    return json.loads(result[0]) if result else None


def gtk_smoke(connection):
    from gtk_readonly_smoke import free_port
    display = f':{100+os.getpid()%500}'
    broadway = subprocess.Popen(['gtk4-broadwayd', '--address=127.0.0.1', f'--port={free_port()}', display],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        time.sleep(.1); assert broadway.poll() is None
        os.environ['GDK_BACKEND'] = 'broadway'; os.environ['BROADWAY_DISPLAY'] = display
        import gi
        gi.require_version('Adw', '1'); gi.require_version('Gtk', '4.0')
        from gi.repository import Adw, Gtk
        from mechrevo_cc_gui.daily_client import DailyClient
        from mechrevo_cc_gui.preview_page import PreviewPage
        from mechrevo_cc_gui.application import MainWindow
        from mechrevo_cc_gui.model import PollingModel
        Adw.init()
        Gtk.Settings.get_default().set_property("gtk-enable-animations", False)
        context = GLib.MainContext.default()
        def pump(predicate):
            deadline = time.monotonic()+6
            while time.monotonic() < deadline:
                while context.pending(): context.iteration(False)
                if predicate(): return
                time.sleep(.01)
            raise AssertionError('daily GTK timed out')
        class LostReplyClient(DailyClient):
            def _connection(self):
                connection = super()._connection()
                class DropStart:
                    def __getattr__(self, key): return getattr(connection, key)
                    def call_sync(self, *args, **kwargs):
                        result = connection.call_sync(*args, **kwargs)
                        if args[3] == 'Start': raise TimeoutError('injected lost Start reply')
                        return result
                return DropStart()
        class SlowStatusClient(DailyClient):
            hold_status = False
            def __init__(self, **kwargs):
                super().__init__(**kwargs)
                self.entered, self.release = threading.Event(), threading.Event()
                self.starts = 0
            def call(self, method, *args):
                if method == 'Status' and self.hold_status:
                    self.entered.set()
                    assert self.release.wait(4), 'slow Status was not released'
                if method == 'Start': self.starts += 1
                return super().call(method, *args)
        before = call(connection, 'Stats', fixture=True)['calls']
        page = PreviewPage(LostReplyClient(bus_type=Gio.BusType.SESSION), persistent=True)
        window = Gtk.Window(); window.set_child(page); window.present()
        try:
            pump(lambda: page.start.get_sensitive())
            assert page.start.get_label() == '应用并保持'
            assert page.operations == ['win-lock', 'fn-mode', 'logo', 'fixed-mode', 'fan-boost', 'shutdown-usb', 'ac-recovery', 'logo-on-lock',
                                       'profile-follow', 'custom-profile-map', 'webcam']
            # Polling current hardware never overwrites the draft choice.
            page.operation.set_selected(1); page.target.set_selected(1)
            page._tick(); pump(lambda: not page.busy)
            assert page.arguments() == ('fn-mode', {'enabled': False})
            page.operation.set_selected(0); page.target.set_selected(0)
            page.start.emit('clicked')
            pump(lambda: page.record is not None and page.record['phase'] == 'finished')
            assert page.record['committed'] and page.record['target_confirmed']
            assert '已提交并保持' in page.outcome.get_subtitle()
            assert call(connection, 'Stats', fixture=True)['calls'] == before+1
            pump(lambda: not page.busy)
            assert 'Win：锁定' in page.current.get_subtitle()
            assert page.copy.get_sensitive()
            # Mode/Boost use the same pinned client and preserve current/draft separation.
            pump(lambda: not page.busy and page.available)
            page.operation.set_selected(3); page.mode.set_selected(2)
            page.start.emit('clicked')
            pump(lambda: page.record is not None and page.record['operation']=='fixed-mode' and page.record['phase']=='finished')
            assert page.record['committed'] and page.record['ppd_sync']['state']=='confirmed'
            assert '系统电源方案已同步' in page.outcome.get_subtitle()
            assert '模式：狂暴；强冷：关闭' in page.current.get_subtitle()
            pump(lambda: not page.busy and page.available)
            page.operation.set_selected(4); page.target.set_selected(0)
            page.start.emit('clicked')
            pump(lambda: page.record is not None and page.record['operation']=='fan-boost' and page.record['phase']=='finished')
            assert page.record['target_confirmed']
            for op, field in (('shutdown-usb', 'usb_charger_enabled'), ('ac-recovery', 'ac_recovery_enabled')):
                pump(lambda: not page.busy and page.available)
                page.operation.set_selected(page.operations.index(op)); page.target.set_selected(0)
                assert page.target.get_visible() and not page.mode.get_visible()
                page.start.emit('clicked')
                pump(lambda: page.record is not None and page.record['operation']==op and page.record['phase']=='finished')
                assert page.record['committed'] and page.record['target_confirmed'] and page.record['current'][field]
                assert 'ppd_sync' not in page.record
            assert '关机 USB：开启；来电开机：开启' in page.current.get_subtitle()
            page_sender = page.client.connection.get_unique_name()
            page.close_background_work(); window.destroy()
            wait_for(lambda: all(r["sender"] != page_sender for r in call(connection, "Stats", fixture=True)["records"]))
            assert call(connection, 'Stats', fixture=True)['current']['win_key_locked']
            # Reopening reads retained hardware and does not reapply anything.
            reopened = PreviewPage(DailyClient(bus_type=Gio.BusType.SESSION), persistent=True)
            pump(lambda: reopened.start.get_sensitive())
            assert 'Win：锁定' in reopened.current.get_subtitle()
            assert '关机 USB：开启；来电开机：开启' in reopened.current.get_subtitle()
            assert call(connection, 'Stats', fixture=True)['calls'] == before+5
            reopened.close_background_work()
            class Provider:
                def get_status(self): return {}
            model = PollingModel(Provider())
            slow_client = SlowStatusClient(bus_type=Gio.BusType.SESSION)
            main = MainWindow(None, model, daily_client=slow_client)
            main.present()
            for row in main._navigation_rows:
                main._sidebar.select_row(row)
            main._sidebar.select_row(main._navigation_rows[0])
            shared = main._daily_controller
            pump(lambda: shared.available and not shared.busy)
            controls = {control.operation: control for control in shared.inline_controls}
            assert set(controls) == set(page.operations)
            camera = controls["webcam"].toggle
            pump(camera.get_sensitive)
            camera.set_active(False)
            pump(lambda: shared.record and shared.record['operation'] == 'webcam'
                 and shared.record['phase'] == 'finished')
            assert shared.record['target_confirmed'] and not camera.get_state()
            pump(lambda: shared.available and not shared.busy)
            # A Custom readback must not present a preselected writable preset.
            prior = shared.current_state
            shared.current_state = {**prior, 'mode_name': 'custom'}
            controls['fixed-mode'].update()
            assert not controls['fixed-mode'].button.get_sensitive()
            shared.current_state = prior
            controls['fixed-mode'].update()
            # Changing pages and editing a draft never submits a command.
            old_calls = call(connection, 'Stats', fixture=True)['calls']
            main._stack.set_visible_child_name('performance')
            controls['fixed-mode'].choice.set_selected(0)
            shared._tick(); pump(lambda: not shared.busy)
            assert controls['fixed-mode'].arguments() == {'mode': 'office'}
            assert call(connection, 'Stats', fixture=True)['calls'] == old_calls
            controls['fixed-mode'].button.emit('clicked')
            pump(lambda: shared.record and shared.record['operation'] == 'fixed-mode' and shared.record['phase'] == 'finished')
            assert shared.record['committed'] and shared.record['target_confirmed']
            # Lock policy is configured through real GTK, D-Bus and polkit.
            pump(lambda: shared.available and not shared.busy)
            main._stack.set_visible_child_name('lighting')
            lock_toggle = controls['logo-on-lock'].toggle
            pump(lock_toggle.get_sensitive)
            lock_toggle.set_active(not lock_toggle.get_state())
            pump(lambda: shared.record and shared.record['operation'] == 'logo-on-lock' and shared.record['phase'] == 'finished')
            assert shared.record['committed'] and shared.record['target_confirmed']
            assert controls['logo-on-lock'].toggle.get_state()
            main._stack.set_visible_child_name('performance')
            mapping = controls['custom-profile-map']
            pump(lambda: mapping.button.get_sensitive())
            mapping.choice.set_selected(3)
            mapping.button.emit('clicked')
            pump(lambda: shared.record and shared.record['operation'] == 'custom-profile-map'
                 and shared.record['phase'] == 'finished')
            assert shared.record['current']['custom_profile'] == 'performance'
            follow = controls['profile-follow'].toggle
            pump(follow.get_sensitive)
            follow.set_active(False)
            pump(lambda: shared.record and shared.record['operation'] == 'profile-follow'
                 and shared.record['phase'] == 'finished')
            assert shared.record['current']['follow_hardware'] is False
            assert shared.record['target_confirmed']
            # A draft editor remains editable through polling and rejected authentication.
            from gtk_readonly_smoke import widgets
            from mechrevo_cc_gui.daily_page import COLORS
            call(connection, 'Configure', 'deny', fixture=True)
            old_calls = call(connection, 'Stats', fixture=True)['calls']
            for op, control in controls.items():
                if hasattr(control, 'toggle') or op == 'custom-profile-map':
                    continue
                pump(lambda: shared.available and not shared.busy)
                main._stack.set_visible_child_name('lighting' if op == 'logo' else
                    'performance' if op == 'fixed-mode' else 'input')
                control.choice.set_selected((control.choice.get_selected()+1) % control.choice.get_model().get_n_items())
                shared._tick(); pump(lambda: not shared.busy)
                assert control.choice.get_sensitive() and control.dirty
                control.reset.emit('clicked'); pump(lambda: not control.dirty)
                # Open the real ComboRow popover and activate its list item.
                pump(lambda: control.choice.get_mapped() and not main._stack.get_transition_running())
                control.choice.grab_focus()
                control.choice.activate()
                pump(lambda: any(isinstance(w, Gtk.Popover) and w.get_mapped() for w in widgets(control.choice)))
                popover = next(w for w in widgets(control.choice) if isinstance(w, Gtk.Popover) and w.get_mapped())
                view = next(w for w in widgets(popover) if isinstance(w, Gtk.ListView))
                target = (control.choice.get_selected()+1) % control.choice.get_model().get_n_items()
                view.get_model().set_selected(target)
                view.emit('activate', target)
                pump(lambda: control.dirty)
                control.button.emit('clicked')
                request = control.submitted_request
                pump(lambda: shared.record and shared.record['request_id'] == request and shared.record['phase'] == 'finished')
                assert shared.record['error_code'] == 'not-authorized'
                pump(lambda: shared.available and not shared.busy)
                assert shared.request_id is None and control.choice.get_sensitive() and control.button.get_sensitive()
                assert control.dirty and control.reset.get_visible()
                control.reset.emit('clicked'); pump(lambda: not control.dirty)
                assert call(connection, 'Stats', fixture=True)['calls'] == old_calls
            # Presets are independent of the custom picker; all raw RGB levels
            # round-trip without drift, including the OEM purple 136/0/255.
            logo = controls['logo']; logo.choice.set_selected(1)
            for index, (_label, _name, rgb) in enumerate(COLORS):
                logo.preset.set_selected(index)
                assert logo.arguments()['rgb'] == rgb
            assert COLORS[-1][2] == [136,0,255]
            logo.preset.set_selected(len(COLORS)); assert logo.arguments()['effect'] == 'single'
            from mechrevo_cc.profile import logo_color_raw
            saved_state = copy.deepcopy(shared.current_state)
            for value in range(51):
                shared.current_state.update(logo_brightness=4, logo_effect_name='single', logo_rgb_raw=[value,1,50])
                logo.dirty = False; logo.update()
                assert [logo_color_raw(v) for v in logo.arguments()['rgb']] == [value,1,50]
            shared.current_state = saved_state; logo._reset()
            # Switch readback is authoritative through auth denial and cancellation.
            win = controls['win-lock']
            main._stack.set_visible_child_name('input')
            pump(lambda: win.toggle.get_sensitive())
            assert win.toggle.get_state()
            win.toggle.set_active(not win.toggle.get_state())
            pump(lambda: shared.record and shared.record['operation'] == 'win-lock' and shared.record['phase'] == 'finished')
            assert shared.record['error_code'] == 'not-authorized'
            pump(lambda: win.toggle.get_sensitive())
            assert win.toggle.get_state() and win.toggle.get_active()
            assert call(connection, 'Stats', fixture=True)['calls'] == old_calls
            call(connection, 'Configure', 'hold', fixture=True)
            win.toggle.set_active(not win.toggle.get_state())
            assert not win.toggle.get_sensitive() and win.toggle.get_state()
            pump(lambda: shared.operation_id is not None and shared.record['phase'] != 'finished')
            shared._cancel(); pump(lambda: shared.record['phase'] == 'finished')
            assert not shared.record['committed'] and shared.request_id is None and win.toggle.get_state()
            call(connection, 'Configure', 'allow', fixture=True)
            # A click made during a background read is submitted exactly once.
            pump(lambda: win.toggle.get_sensitive() and not shared.busy)
            slow_client.hold_status = True
            shared._tick(); pump(slow_client.entered.is_set)
            starts = slow_client.starts
            win.toggle.set_active(not win.toggle.get_state())
            assert shared._queued_call is not None and not win.toggle.get_sensitive() and win.toggle.get_state()
            slow_client.release.set()
            pump(lambda: shared.record and shared.record['phase'] == 'finished')
            assert slow_client.starts == starts+1 and shared.record['committed']
            pump(lambda: win.toggle.get_sensitive() and not shared.busy)
            assert not win.toggle.get_state() and not win.toggle.get_active()
            # Closing with a queued command cancels the queue before dispatch.
            slow_client.entered.clear(); slow_client.release.clear()
            shared._tick(); pump(slow_client.entered.is_set)
            win.toggle.set_active(not win.toggle.get_state())
            assert shared._queued_call is not None
            main.close_background_work(); main.destroy(); model.close()
            slow_client.release.set()
            assert slow_client.starts == starts+1
        finally: page.close_background_work(); window.destroy()
    finally: broadway.terminate(); broadway.wait(timeout=3)


def smoke():
    with tempfile.TemporaryDirectory(prefix='mechrevo-daily-bus-') as directory:
        root = Path(directory)
        def launch(): return subprocess.Popen([sys.executable, __file__, '--serve', directory])
        server = launch(); connection, peer = connect(), connect()
        def ready():
            try: return call(connection, 'Status')['ok']
            except GLib.Error:
                assert server.poll() is None
                return False
        def start(name, op='win-lock', args='{"enabled":true}'):
            return call(connection, 'Start', name, op, args)['result']
        def finish(r):
            wait_for(lambda: call(connection, 'Get', r['operation_id'])['result']['phase'] == 'finished')
            return call(connection, 'Get', r['operation_id'])['result']
        try:
            wait_for(ready)
            call(connection, 'Configure', 'deny', fixture=True)
            assert finish(start('denied'))['error_code'] == 'not-authorized'
            assert call(connection, 'Stats', fixture=True)['calls'] == 0
            call(connection, 'Configure', 'hold', fixture=True)
            r = start('cancel')
            for method in ('Get', 'Cancel'):
                assert call(peer, method, r['operation_id'])['error']['code'] == 'not-found'
            assert call(connection, 'Start', 'cancel', 'win-lock', '{"enabled":true}')['error']['code'] == 'duplicate-request'
            assert call(connection, 'Start', 'busy', 'win-lock', '{"enabled":true}')['error']['code'] == 'busy'
            call(connection, 'Cancel', r['operation_id'])
            assert not finish(r)['committed']
            assert call(connection, 'Stats', fixture=True)['calls'] == 0
            call(connection, 'Configure', 'allow', fixture=True)
            assert finish(start('fn', 'fn-mode'))['target_confirmed']
            assert finish(start('logo', 'logo', '{"state":"off"}'))['target_confirmed']
            gtk_smoke(connection)
            assert finish(start('pre-lock-logo', 'logo',
                '{"state":"on","effect":"single","brightness":3,"rgb":[52,103,153]}'))['target_confirmed']
            # Closing GTK does not stop the broker's real logind observer.
            before_lock = call(connection, 'Stats', fixture=True)['calls']
            original_logo = call(connection, 'Stats', fixture=True)['current']
            call(connection, 'Configure', 'lock', fixture=True)
            wait_for(lambda: call(connection, 'Stats', fixture=True)['calls'] == before_lock+1)
            wait_for(lambda: call(connection, 'Stats', fixture=True)['busy'] is False)
            assert call(connection, 'Stats', fixture=True)['current']['logo_brightness'] == 0
            call(connection, 'Configure', 'unlock', fixture=True)
            wait_for(lambda: call(connection, 'Stats', fixture=True)['calls'] == before_lock+2)
            wait_for(lambda: call(connection, 'Stats', fixture=True)['busy'] is False)
            assert call(connection, 'Stats', fixture=True)['current'] == original_logo
            subjects = call(connection, 'Stats', fixture=True)['subjects']
            assert {s['action'] for s in subjects} == set(POLICY_ACTIONS.values())
            assert all(s['sender'].startswith(':') for s in subjects)
            retained = call(connection, 'Stats', fixture=True)['current']
            # A new service reads the same fake EC. The journal is never replayed.
            server.terminate(); server.wait(timeout=5); server = launch(); wait_for(ready)
            stats = call(connection, 'Stats', fixture=True)
            assert stats['current'] == retained and stats['calls'] == 0
            assert call(connection, 'Status')['result']['enabled']
            print(json.dumps(dict(status='PASS', hardware_writes=False, private_dbus=True,
                real_gtk_and_authorizer=True, lost_reply_no_duplicate=True,
                real_logind_adapter=True, lock_after_window_closed=True, unlock_restores_original=True,
                close_retains_commit=True, service_restart_no_replay=True, profile_policy_ui=True)))
        finally:
            server.terminate(); server.wait(timeout=5)
            for client in (connection, peer):
                if not client.is_closed(): client.close_sync(None)


if __name__ == '__main__':
    serve(Path(sys.argv[2])) if '--serve' in sys.argv else smoke()
