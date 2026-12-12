#!/usr/bin/env python3
"""Real private D-Bus and GTK session controls; synthetic radios, no host mutations."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
from unittest import mock
from gi.repository import Gio, GLib, GLibUnix
from mechrevo_cc_gui.session_controls import SessionRadios, NM, NM_PATH, BLUEZ, PROPERTIES, WIFI_PERMISSION
from gtk_readonly_smoke import free_port
from logo_preview_admission_smoke import wait_for

XML = f"""<node>
<interface name="{NM}">
<method name="GetDevices"><arg type="ao" direction="out"/></method>
<method name="GetPermissions"><arg type="a{{ss}}" direction="out"/></method>
</interface>
<interface name="{PROPERTIES}">
<method name="GetAll"><arg type="s" direction="in"/><arg type="a{{sv}}" direction="out"/></method>
<method name="Set"><arg type="s" direction="in"/><arg type="s" direction="in"/><arg type="v" direction="in"/></method>
</interface>
<interface name="org.freedesktop.DBus.ObjectManager">
<method name="GetManagedObjects"><arg type="a{{oa{{sa{{sv}}}}}}" direction="out"/></method>
</interface>
<interface name="org.mechrevo.SessionFixture1">
<method name="Configure"><arg type="s" direction="in"/></method>
<method name="Stats"><arg type="s" direction="out"/></method>
</interface></node>"""


def serve():
    connection = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    wifi = bluetooth = deny = False
    writes = 0
    def call(_connection, _sender, path, interface, method, args, invocation):
        nonlocal wifi, bluetooth, deny, writes
        if method == "GetDevices": result = GLib.Variant("(ao)", ([NM_PATH + "/Devices/1"],))
        elif method == "GetPermissions": result = GLib.Variant("(a{ss})", ({WIFI_PERMISSION: "yes"},))
        elif method == "GetAll":
            properties = {"WirelessEnabled": GLib.Variant("b", wifi), "WirelessHardwareEnabled": GLib.Variant("b", True)} if path == NM_PATH else {"DeviceType": GLib.Variant("u", 2)}
            result = GLib.Variant("(a{sv})", (properties,))
        elif method == "GetManagedObjects":
            result = GLib.Variant("(a{oa{sa{sv}}})", ({"/org/bluez/hci0": {BLUEZ + ".Adapter1": {"Powered": GLib.Variant("b", bluetooth), "Address": GLib.Variant("s", "12:34:56:78:9A:BC")}}},))
        elif method == "Configure":
            value = args.unpack()[0]
            deny = value == "deny"
            if value == "external-bluetooth": bluetooth = not bluetooth
            result = GLib.Variant("()", ())
        elif method == "Stats": result = GLib.Variant("(s)", (json.dumps(dict(wifi=wifi, bluetooth=bluetooth, writes=writes)),))
        else:
            if deny:
                invocation.return_dbus_error("org.freedesktop.DBus.Error.AccessDenied", "fixture denied")
                return
            if path == NM_PATH: wifi = args.unpack()[2]
            else: bluetooth = args.unpack()[2]
            writes += 1
            result = GLib.Variant("()", ())
        invocation.return_value(result)
    info = Gio.DBusNodeInfo.new_for_xml(XML)
    registrations = []
    for interface in info.interfaces:
        if interface.name == NM: paths = [NM_PATH]
        elif interface.name == PROPERTIES: paths = [NM_PATH, NM_PATH + "/Devices/1", "/org/bluez/hci0"]
        else: paths = ["/"]
        for path in paths: registrations.append(connection.register_object(path, interface, call, None, None))
    for name in (NM, BLUEZ):
        connection.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "RequestName",
                             GLib.Variant("(su)", (name, 0)), None, Gio.DBusCallFlags.NONE, 1000, None)
    loop = GLib.MainLoop()
    GLibUnix.signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, lambda: (loop.quit(), False)[1])
    try: loop.run()
    finally:
        for registration in registrations: connection.unregister_object(registration)


def smoke():
    runtime = tempfile.TemporaryDirectory(prefix="mechrevo-session-runtime-")
    os.environ["XDG_RUNTIME_DIR"] = runtime.name
    server = subprocess.Popen([sys.executable, __file__, "--serve"])
    connection = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    def fixture(method, *args):
        result = connection.call_sync(NM, "/", "org.mechrevo.SessionFixture1", method,
                GLib.Variant("(s)", args) if args else None, None, Gio.DBusCallFlags.NO_AUTO_START, 2000, None).unpack()
        return json.loads(result[0]) if result else None
    display = f":{100 + os.getpid() % 500}"
    broadway = None
    try:
        backend = SessionRadios(connection)
        wait_for(lambda: backend.status("wifi")["available"])
        assert fixture("Stats")["writes"] == 0
        assert backend.apply("wifi", True, expected_target=NM_PATH)["enabled"]
        assert backend.apply("bluetooth", True, expected_target="/org/bluez/hci0", expected_identity="12:34:56:78:9A:BC")["enabled"]
        broadway = subprocess.Popen(["gtk4-broadwayd", "--address=127.0.0.1", f"--port={free_port()}", display],
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        time.sleep(0.1)
        if broadway.poll() is not None:
            raise RuntimeError(broadway.stderr.read().decode())
        os.environ.update(GDK_BACKEND="broadway", BROADWAY_DISPLAY=display)
        import gi
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Adw
        from mechrevo_cc_gui.application import InputPage
        from mechrevo_cc_gui.model import PollingModel
        from mechrevo_cc_gui.ui_preferences import UiPreferences
        Adw.init()
        context = GLib.MainContext.default()
        def pump(predicate):
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                while context.pending(): context.iteration(False)
                if predicate(): return
                time.sleep(0.01)
            raise AssertionError("session GTK timed out")
        class Provider:
            payload = {}
            def get_status(self): return self.payload
        provider = Provider()
        model = PollingModel(provider)
        with tempfile.TemporaryDirectory() as directory:
            preferences = UiPreferences(Path(directory) / "ui.json")
            toasts, desktop = [], []
            page = InputPage(model, radios=backend, preferences=preferences, notify=toasts.append, desktop_notify=desktop.append)
            group = page._session_radios
            pump(lambda: group.buttons["wifi"].get_sensitive())
            fixture("Configure", "external-bluetooth")
            group.refresh()
            pump(lambda: not group.busy and group.states["bluetooth"]["enabled"] is False)
            fixture("Configure", "deny")
            before = fixture("Stats")["writes"]
            group.buttons["wifi"].emit("clicked")
            group.buttons["wifi"].emit("clicked")  # Single flight.
            pump(lambda: not group.busy and "切换未确认" in group.rows["wifi"].get_subtitle())
            group.refresh()
            pump(lambda: not group.busy)
            assert "fixture denied" in group.rows["wifi"].get_subtitle()
            assert fixture("Stats")["writes"] == before
            fixture("Configure", "allow")
            group.buttons["wifi"].emit("clicked")
            pump(lambda: not group.busy and group.states["wifi"]["enabled"] is False)
            assert "fixture denied" not in group.rows["wifi"].get_subtitle()
            # Exercise switches through state-set, persisted values, and debounced delivery.
            page._notification_switches["state_notifications"].emit("state-set", False)
            page._notification_switches["desktop_notifications"].emit("state-set", True)
            assert UiPreferences(preferences.path).values == {"state_notifications": False, "desktop_notifications": True, "mode_effects": False, "mode_style": "diamond"}
            # A failed atomic save must also restore the visible switch.
            switch = page._notification_switches["desktop_notifications"]
            with mock.patch.object(preferences, "set", side_effect=OSError("fixture full")) as save:
                switch.set_active(False)
                assert switch.get_active() is True and switch.get_state() is True
                assert save.call_count == 1
            assert preferences.values["desktop_notifications"] is True
            for generation, locked in ((1, False), (2, True), (3, True)):
                provider.payload = {"status_source": "dbus", "status_cache": {"enabled": True, "generation": generation},
                    "backend": {"available": True, "snapshot": {"win_key_locked": locked, "fn_key_enabled": False}}}
                model.refresh()
            assert not toasts and len(desktop) == 1
            page.close_background_work()
            assert group.closed and group.timer is None
            # Late model publications cannot deliver a notification after close.
            for generation in (4, 5):
                provider.payload["status_cache"]["generation"] = generation
                provider.payload["backend"]["snapshot"]["win_key_locked"] = False
                model.refresh()
            assert not toasts and len(desktop) == 1
            before = fixture("Stats")["writes"]
            group.buttons["wifi"].emit("clicked")
            group.refresh()
            while context.pending(): context.iteration(False)
            assert fixture("Stats")["writes"] == before
            model.close()
        print(json.dumps({"status": "PASS", "hardware_writes": False, "real_private_bus": True,
            "radio_readback_denial_external_changes": "PASS", "gtk_single_flight_close_preferences_notifications": "PASS"}))
    finally:
        server.terminate()
        server.wait(timeout=5)
        if broadway is not None:
            broadway.terminate()
            broadway.wait(timeout=3)
        runtime.cleanup()


if __name__ == "__main__":
    serve() if "--serve" in sys.argv else smoke()
