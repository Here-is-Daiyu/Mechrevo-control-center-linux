#!/usr/bin/env python3
"""Real private bus + real GTK client, fake polkit and executor; no host writes."""
import copy
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from gi.repository import Gio, GLib, GLibUnix
from mechrevo_cc.service import BUS_NAME
from mechrevo_cc.preview_service import PreviewDbusService, INTERFACE, PATH
from mechrevo_cc.preview_tasks import PreviewTasks, PreviewAudit
from mechrevo_cc.preview_authorization import PolkitPreviewAuthorizer
from mechrevo_cc.preview_requests import POLICY_ACTIONS
from logo_preview_admission_smoke import AUTHORITY, AUTH_PATH, AUTH_IFACE, AUTH_XML, connect, wait_for
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests"))
from test_previews import NativeFixture

FIXTURE = "org.mechrevo.PreviewFixture1"
XML = f"""<node><interface name="{FIXTURE}">
<method name="Configure"><arg type="s" direction="in"/></method>
<method name="Stats"><arg type="s" direction="out"/></method>
</interface></node>"""

def serve():
    connection = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    loop = GLib.MainLoop()
    native = NativeFixture()
    scenario = "allow"
    native.release.set()
    subjects = []
    with tempfile.TemporaryDirectory() as directory:
        tasks = PreviewTasks(authorizer_factory=lambda action: PolkitPreviewAuthorizer(connection, action, timeout_ms=500),
                             native=native, audit=PreviewAudit(Path(directory) / "audit"))
        service = PreviewDbusService(connection, tasks=tasks)
        def fixture_call(_c, _sender, _p, _i, method, args, invocation):
            nonlocal scenario
            if method == "Configure":
                scenario = args.unpack()[0]
                native.mismatch = scenario == "mismatch"
                native.restore = scenario != "rollback-unknown"
                native.entered.clear()
                native.release.clear() if scenario == "hold" else native.release.set()
                invocation.return_value(GLib.Variant("()", ()))
            else:
                with tasks.lock:
                    value = dict(calls=native.calls, records=copy.deepcopy(list(tasks.records.values())), subjects=subjects)
                invocation.return_value(GLib.Variant("(s)", (json.dumps(value),)))
        def authorize(_c, _s, _p, _i, _m, args, invocation):
            subject, action, details, flags, _cancel_id = args.unpack()
            subjects.append(dict(sender=subject[1]["name"], action=action))
            invocation.return_value(GLib.Variant("((bba{ss}))", ((scenario != "deny", False, {}),)))
        registrations = [connection.register_object("/Fixture", Gio.DBusNodeInfo.new_for_xml(XML).interfaces[0], fixture_call, None, None),
                         connection.register_object(AUTH_PATH, Gio.DBusNodeInfo.new_for_xml(AUTH_XML).interfaces[0], authorize, None, None)]
        for name in (BUS_NAME, AUTHORITY):
            result = connection.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                "RequestName", GLib.Variant("(su)", (name, 0)), None, Gio.DBusCallFlags.NONE, 1000, None)
            assert result.unpack()[0] == 1
        GLibUnix.signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, lambda: (loop.quit(), False)[1])
        try:
            loop.run()
        finally:
            service.close()
            for registration in registrations:
                connection.unregister_object(registration)

def call(connection, method, *args, fixture=False):
    result = connection.call_sync(BUS_NAME, "/Fixture" if fixture else PATH,
        FIXTURE if fixture else INTERFACE, method,
        GLib.Variant("(" + "s" * len(args) + ")", args) if args else None, None,
        Gio.DBusCallFlags.NO_AUTO_START, 1500, None).unpack()
    return json.loads(result[0]) if result else None

def gui_smoke(connection):
    from gtk_readonly_smoke import free_port
    display = f":{100 + os.getpid() % 500}"
    broadway = subprocess.Popen(["gtk4-broadwayd", "--address=127.0.0.1", f"--port={free_port()}", display],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        time.sleep(0.1)
        assert broadway.poll() is None
        os.environ["GDK_BACKEND"] = "broadway"
        os.environ["BROADWAY_DISPLAY"] = display
        import gi
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Adw, Gdk, Gtk
        from mechrevo_cc_gui.preview_page import PreviewPage
        from mechrevo_cc_gui.preview_client import PreviewClient
        from mechrevo_cc.preview_requests import PreviewRequest
        from mechrevo_cc_gui.application import InputPage, MainWindow
        from mechrevo_cc_gui.model import PollingModel
        from mechrevo_cc_gui.touchpad import TouchpadControl
        Adw.init()
        context = GLib.MainContext.default()
        def pump(predicate, seconds=5):
            deadline = time.monotonic() + seconds
            while time.monotonic() < deadline:
                while context.pending(): context.iteration(False)
                if predicate(): return
                time.sleep(0.01)
            raise AssertionError("GTK preview timed out")
        class LostReplyClient(PreviewClient):
            def _connection(self):
                connection = super()._connection()
                class DropStartReply:
                    def __getattr__(self, name):
                        return getattr(connection, name)
                    def call_sync(self, *args, **kwargs):
                        result = connection.call_sync(*args, **kwargs)
                        if args[3] == "Start":
                            raise TimeoutError("fixture lost Start reply before parsing")
                        return result
                return DropStartReply()
        call(connection, "Configure", "hold", fixture=True)
        before = call(connection, "Stats", fixture=True)["calls"]
        page = PreviewPage(LostReplyClient(bus_type=Gio.BusType.SESSION))
        entry_group = Adw.PreferencesGroup()
        navigation = []
        win_row, win_entry = page.add_entry(entry_group, "win-lock", lambda: navigation.append("win-lock"))
        fn_row, fn_entry = page.add_entry(entry_group, "fn-mode", lambda: navigation.append("fn-mode"))
        window = Gtk.Window()
        window.set_child(page)
        window.present()
        try:
            # Every UI choice must satisfy the same strict broker contract.
            for index, op in enumerate(page.operations):
                page.operation.set_selected(index)
                operation, args = page.arguments()
                PreviewRequest.parse(operation, json.dumps(args))
            page.operation.set_selected(page.operations.index("logo"))
            for effect in range(4):
                page.effect.set_selected(effect)
                for color in range(7):
                    page.color.set_selected(color)
                    operation, args = page.arguments()
                    PreviewRequest.parse(operation, json.dumps(args))
            page.effect.set_selected(0)
            rgb = Gdk.RGBA()
            rgb.parse("#1234ab")
            page.rgb.set_rgba(rgb)
            assert page.arguments()[1]["rgb"] == [18, 52, 171]
            rgb.parse("#010101")
            page.rgb.set_rgba(rgb)
            assert not page.start.get_sensitive() and "全黑" in page.actions.get_subtitle()
            page.start.emit("clicked")
            assert page.request_id is None
            rgb.parse("#ffffff")
            page.rgb.set_rgba(rgb)
            win_entry.emit("clicked")
            assert navigation == ["win-lock"] and page.arguments()[0] == "win-lock"
            assert page.request_id is None  # Navigation is never a submission.
            page.operation.set_selected(page.operations.index("win-lock"))
            pump(lambda: page.start.get_sensitive())
            # Another sender wins the slot after the last Status. A lost busy
            # reply must resolve through Find, without replaying the request.
            held = call(connection, "Start", "busy-during-submit", "win-lock", '{"enabled":true}')["result"]
            wait_for(lambda: call(connection, "Get", held["operation_id"])["result"]["phase"] == "active")
            page.start.emit("clicked")
            pump(lambda: page.request_id is None and "未接纳" in page.outcome.get_subtitle())
            assert call(connection, "Stats", fixture=True)["calls"] == before + 1
            call(connection, "Cancel", held["operation_id"])
            wait_for(lambda: call(connection, "Get", held["operation_id"])["result"]["phase"] == "finished")
            before = call(connection, "Stats", fixture=True)["calls"]
            pump(lambda: page.start.get_sensitive())
            page.start.emit("clicked")
            pump(lambda: page.record is not None and page.record["phase"] == "active")
            assert not fn_entry.get_sensitive()
            fn_entry.emit("clicked")
            assert page.arguments()[0] == "win-lock" and navigation == ["win-lock"]
            assert "五秒预览中" in win_row.get_subtitle()
            assert call(connection, "Stats", fixture=True)["calls"] == before + 1
            assert not page.start.get_sensitive()
            pump(lambda: page.cancel.get_sensitive())
            page.cancel.emit("clicked")
            pump(lambda: page.record["phase"] == "finished")
            assert page.record["rollback_confirmed"] and "已恢复" in page.outcome.get_subtitle()
            assert "已恢复" in win_row.get_subtitle() and "已恢复" not in fn_row.get_subtitle()
            assert page.copy.get_sensitive()
            assert json.loads(page.result_json())["operation_id"] == page.operation_id
            page.copy.emit("clicked")
            copied = []
            Gdk.Display.get_default().get_clipboard().read_text_async(
                None, lambda clipboard, result: copied.append(clipboard.read_text_finish(result)))
            pump(lambda: bool(copied))
            assert json.loads(copied[0])["operation_id"] == page.operation_id
            # A confirmed idle task allows a deliberate new sender connection.
            pump(lambda: page.reconnect.get_sensitive())
            old_sender = page.client.connection.get_unique_name()
            page.reconnect.emit("clicked")
            pump(lambda: page.client.connection is not None and page.client.connection.get_unique_name() != old_sender)
            assert page.record["rollback_confirmed"]  # Receipt survives reconnection.
            # A second active request is cancelled by closing the dedicated sender.
            pump(lambda: page.start.get_sensitive())
            page.start.emit("clicked")
            pump(lambda: page.record is not None and page.record["phase"] == "active" and page.request_id is not None)
            assert not page.reconnect.get_sensitive()
            identifier = page.operation_id
            page.close_background_work()
            wait_for(lambda: next(r for r in call(connection, "Stats", fixture=True)["records"]
                                if r["operation_id"] == identifier)["phase"] == "finished")
            result = next(r for r in call(connection, "Stats", fixture=True)["records"] if r["operation_id"] == identifier)
            assert result["rollback_confirmed"] and result["termination"] == "cancelled"
            # GSettings memory backend only: observe then explicitly change the policy.
            settings = Gio.Settings.new("org.gnome.desktop.peripherals.touchpad")
            settings.set_string("send-events", "enabled")
            class Provider:
                payload = {}
                def get_status(self): return self.payload
            provider = Provider()
            model = PollingModel(provider)
            notices = []
            inputs = InputPage(model, touchpad=TouchpadControl(settings), notify=notices.append)
            assert settings.get_string("send-events") == "enabled"
            inputs._touchpad_choice.set_selected(1)
            inputs._touchpad_apply.emit("clicked")
            assert settings.get_string("send-events") == "disabled"
            assert not inputs._touchpad_apply.get_sensitive()
            # A separate settings object changes the same in-memory schema.
            external = Gio.Settings.new("org.gnome.desktop.peripherals.touchpad")
            external.set_string("send-events", "enabled")
            pump(lambda: inputs._touchpad_choice.get_selected() == 0)
            inputs._touchpad_choice.set_selected(1)
            external.set_string("send-events", "disabled-on-external-mouse")
            pump(lambda: "外部修改" in inputs._touchpad_status.get_subtitle())
            assert inputs._touchpad_choice.get_selected() == 1
            assert settings.get_string("send-events") == "disabled-on-external-mouse"
            inputs._touchpad_reset.emit("clicked")
            assert inputs._touchpad_choice.get_selected() == 2
            assert not inputs._touchpad_apply.get_sensitive()
            notices.clear()
            for generation, locked in ((1, False), (2, True), (2, True), (3, True)):
                provider.payload = {"status_source": "dbus", "status_cache": {
                    "enabled": True, "stale": False, "generation": generation},
                    "backend": {"available": True, "snapshot": {"win_key_locked": locked, "fn_key_enabled": False}}}
                model.refresh()
            assert inputs._notifications.sync.stable["input_windows_key_lock"] is True
            assert "input_windows_key_lock" not in inputs._rows  # inline control owns the visible state
            assert len(notices) == 1, notices
            inputs.close_background_work()
            external.set_string("send-events", "enabled")
            while context.pending(): context.iteration(False)
            assert inputs._touchpad_choice.get_selected() == 2
            # Permission and rejected-write feedback use an observable fixture.
            from test_input_controls import ObservableSettings
            fixture_settings = ObservableSettings()
            draft = InputPage(model, touchpad=TouchpadControl(fixture_settings))
            draft._touchpad_choice.set_selected(1)
            fixture_settings.accept = False
            draft._touchpad_apply.emit("clicked")
            assert "应用失败" in draft._touchpad_status.get_subtitle()
            model.refresh()
            assert "应用失败" in draft._touchpad_status.get_subtitle()
            fixture_settings.writable = False
            fixture_settings.emit("writable-changed::send-events")
            assert not draft._touchpad_apply.get_sensitive()
            assert "不允许修改" in draft._touchpad_status.get_subtitle()
            assert draft._touchpad_choice.get_selected() == 1
            fixture_settings.writable = fixture_settings.accept = True
            fixture_settings.emit("writable-changed::send-events")
            draft._touchpad_apply.emit("clicked")
            assert fixture_settings.value == "disabled" and "应用失败" not in draft._touchpad_status.get_subtitle()
            draft.close_background_work()
            assert not fixture_settings.handlers
            main = MainWindow(None, model)
            main._sidebar.select_row(next(row for row in main._navigation_rows if row.get_name() == "diagnostics"))
            shared = main._stack.get_child_by_name("previews")
            assert len(shared.entries) == 0
            main._stack.set_visible_child_name("diagnostics")
            from gtk_readonly_smoke import widgets
            button = next(w for w in widgets(main) if w.get_name() == "open-hardware-tests")
            button.emit("clicked")
            assert main._stack.get_visible_child_name() == "previews"
            assert shared.request_id is None
            main.close_background_work()
            main.destroy()
            model.close()
        finally:
            page.close_background_work()
            window.destroy()
    finally:
        broadway.terminate()
        broadway.wait(timeout=3)

def smoke():
    server = subprocess.Popen([sys.executable, __file__, "--serve"])
    connection, peer = connect(), connect()
    clients = []
    try:
        def ready():
            try: return call(connection, "Status")["ok"]
            except GLib.Error:
                assert server.poll() is None
                return False
        wait_for(ready)
        def configure(name): call(connection, "Configure", name, fixture=True)
        def start(name, owner=connection):
            return call(owner, "Start", name, "win-lock", '{"enabled":true}')
        def finish(identifier):
            wait_for(lambda: call(connection, "Get", identifier)["result"]["phase"] == "finished")
            return call(connection, "Get", identifier)["result"]
        configure("deny")
        denied = start("denied")["result"]
        assert finish(denied["operation_id"])["error_code"] == "not-authorized"
        assert call(connection, "Stats", fixture=True)["calls"] == 0
        configure("hold")
        record = start("one")["result"]
        identifier = record["operation_id"]
        wait_for(lambda: call(connection, "Get", identifier)["result"]["phase"] == "active")
        assert call(connection, "Status")["result"]["busy"]
        assert start("one")["error"]["code"] == "duplicate-request"
        assert start("two")["error"]["code"] == "busy"
        for method in ("Get", "Cancel"):
            assert call(peer, method, identifier)["error"]["code"] == "not-found"
        assert call(connection, "Find", "one")["result"]["operation_id"] == identifier
        call(connection, "Cancel", identifier)
        assert finish(identifier)["rollback_confirmed"]
        configure("mismatch")
        mismatch = finish(start("mismatch")["result"]["operation_id"])
        assert mismatch["rollback_confirmed"] and not mismatch["target_confirmed"]
        gui_smoke(connection)
        configure("rollback-unknown")
        failed = finish(start("failed")["result"]["operation_id"])
        assert failed["recovery_unconfirmed"]
        assert start("blocked")["error"]["code"] == "unavailable"
        stats = call(connection, "Stats", fixture=True)
        assert all(row["action"] == POLICY_ACTIONS["win-lock"] for row in stats["subjects"])

        # An idle client may reconnect after restart. A pending client must keep
        # its original identity and may never replay against the new service.
        from mechrevo_cc_gui.preview_client import PreviewClient
        from mechrevo_cc_gui.preview_protocol import PreviewCallError
        idle = PreviewClient(bus_type=Gio.BusType.SESSION)
        clients.append(idle)
        idle.call("Status")
        old_owner = idle.owner
        server.terminate()
        server.wait(timeout=5)
        server = subprocess.Popen([sys.executable, __file__, "--serve"])
        wait_for(ready)
        try:
            idle.call("Status")
            raise AssertionError("idle client silently switched owner")
        except PreviewCallError:
            pass
        try:
            idle.call("Start", "dead-owner", "win-lock", '{"enabled":true}')
            raise AssertionError("dead owner unexpectedly accepted Start")
        except PreviewCallError as error:
            assert not error.outcome_unknown
        assert not idle.contract.pending
        idle.reconnect()
        assert idle.owner != old_owner and idle.call("Status")["ok"]
        configure("hold")
        pending = PreviewClient(bus_type=Gio.BusType.SESSION)
        clients.append(pending)
        record = pending.call("Start", "restart-active", "win-lock", '{"enabled":true}')["result"]
        wait_for(lambda: pending.call("Get", record["operation_id"])["result"]["phase"] == "active")
        server.terminate()
        server.wait(timeout=5)
        server = subprocess.Popen([sys.executable, __file__, "--serve"])
        wait_for(ready)
        for action in (lambda: pending.call("Get", record["operation_id"]), pending.reconnect,
                       lambda: pending.call("Start", "forbidden-replay", "win-lock", '{"enabled":true}')):
            try:
                action()
                raise AssertionError("pending client escaped original owner")
            except PreviewCallError:
                pass
        assert call(connection, "Stats", fixture=True)["calls"] == 0
        print(json.dumps({"status": "PASS", "hardware_writes": False, "real_private_bus": True,
            "gtk_preview_cancel_disconnect_lost_reply": "PASS", "touchpad_memory_backend": "PASS",
            "service_restart_idle_reconnect_pending_no_replay": "PASS"}))
    finally:
        server.terminate()
        server.wait(timeout=5)
        for client in (connection, peer):
            if not client.is_closed(): client.close_sync(None)
        for client in clients:
            client.close()

if __name__ == "__main__":
    serve() if "--serve" in sys.argv else smoke()
