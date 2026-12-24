#!/usr/bin/env python3
"""Exercise GTK navigation, hotkeys and lighting against isolated services."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


def widgets(root: object) -> Iterator[object]:
    yield root
    child = root.get_first_child()
    while child is not None:
        yield from widgets(child)
        child = child.get_next_sibling()


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


class KeyboardFixture:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.methods: list[str] = []
        self.firmware_requests: list[dict[str, object]] = []
        self._stop = threading.Event()
        self._mode = "custom-paused"
        self._brightness_step = 20
        self._firmware: dict[str, object] = {
            "name": "unknown-0x33", "id": 51, "speed": 0,
            "brightness": 101, "color": "none", "color_id": 0,
            "direction": "none", "direction_id": 0,
            "reactive": False, "save": False,
        }
        self._custom: dict[str, object] | None = None
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            path.unlink()
        self._listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._listener.bind(str(path))
        self._listener.listen()
        self._listener.settimeout(0.1)
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _status(self) -> dict[str, object]:
        if self._mode == "custom":
            effect = {
                "name": "ripple", "id": 51, "speed": 0,
                "brightness": int((self._custom or {}).get("brightness", 25)),
                "color": "software-palette", "color_id": 0,
                "direction": "none", "direction_id": 0,
                "reactive": False, "save": False,
            }
            authority = "software-ripple+hid-user-mode-0x88"
        else:
            effect = dict(self._firmware)
            authority = "hid-get-effect-0x88"
        return {
            "schema_version": 1,
            "owner": "mechrevo-control-center-keyboardd",
            "brightness_step": self._brightness_step,
            "system_backlight": True,
            "available": True,
            "connected": True,
            "writable": True,
            "welcome_supported": True,
            "welcome_preview_supported": True,
            "state_authority": authority,
            "hid_effect_readback": True,
            "fw_version": "34.3.0.0",
            "mode": self._mode,
            "last_error": "software user mode has no active renderer; reapply a keyboard effect" if self._mode == "custom-paused" else "",
            "effect": effect,
            "custom_ripple": self._custom,
            "idle_timer": {
                "configured_seconds": 10,
                "enabled": True,
                "input_monitoring": True,
                "input_device_count": 3,
                "sleeping": False,
                "state_authority": "user-daemon-monotonic-evdev-activity",
                "input_scope": "builtin-keyboard",
                "implementation_state": "implemented-unvalidated",
                "last_error": "",
            },
        }

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                connection, _address = self._listener.accept()
            except TimeoutError:
                continue
            except OSError:
                if self._stop.is_set():
                    return
                raise
            with connection:
                request = b""
                while not request.endswith(b"\n"):
                    chunk = connection.recv(8192)
                    if not chunk:
                        break
                    request += chunk
                payload = json.loads(request)
                method = str(payload["method"])
                self.methods.append(method)
                if method == "SetBrightnessStep":
                    self._brightness_step = payload["params"]["step"]
                elif method == "SetCustomRipple":
                    self._mode = "custom"
                    self._custom = dict(payload["params"])
                elif method == "SetFirmwareEffect":
                    self._mode = "firmware"
                    self._custom = None
                    request = dict(payload["params"])
                    self.firmware_requests.append(request)
                    self._firmware.update(request)
                    self._firmware["id"] = {'reactive': 4, 'gaming': 0x15}.get(request.get('name'), 3)
                result = dict(self._status(), welcome_sent=method == "SetWelcomeEffect")
                if method == "PreviewWelcomeEffect":
                    params = payload["params"]
                    assert "colors" not in params
                    result.update(mode="firmware", state_authority="hid-get-effect-0x88",
                                  mode_effect={"active": True, "mode": "welcome-preview"},
                                  effect=dict(self._firmware, **params, id=0x15, direction_id=0, save=False))
                response = {
                    "schema_version": 1,
                    "id": payload["id"],
                    "ok": True,
                    "result": result,
                }
                connection.sendall(json.dumps(response).encode() + b"\n")

    def close(self) -> None:
        self._stop.set()
        self._listener.close()
        self._thread.join(timeout=1)
        if self.path.exists():
            self.path.unlink()


def main() -> int:
    os.environ["MECHREVO_DBUS_BUS"] = "session"
    runtime = Path(os.environ["XDG_RUNTIME_DIR"])
    keyboard_fixture = KeyboardFixture(runtime / "keyboard-fixture.sock")
    os.environ["MECHREVO_KEYBOARD_SOCKET"] = str(keyboard_fixture.path)
    fixture_path = Path(__file__).with_name("dbus_readonly_smoke.py")
    service = subprocess.Popen(
        [sys.executable, str(fixture_path), "--serve-fixture"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    display = f":{100 + os.getpid() % 500}"
    daemon = subprocess.Popen([
        "gtk4-broadwayd", "--address=127.0.0.1",
        f"--port={free_port()}", display,
    ], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        subprocess.run(
            ["gdbus", "wait", "--session", "org.mechrevo.ControlCenter1"],
            check=True,
            timeout=5,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        time.sleep(0.1)
        if daemon.poll() is not None:
            _stdout, stderr = daemon.communicate()
            raise RuntimeError(f"gtk4-broadwayd failed: {stderr.strip()}")
        os.environ["GDK_BACKEND"] = "broadway"
        os.environ["BROADWAY_DISPLAY"] = display

        import gi

        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Adw, Gio, GLib, Gtk

        from mechrevo_cc_gui.application import MechrevoApplication
        from mechrevo_cc.ui_preferences import UiPreferences
        from mechrevo_cc_gui.session_hotkeys import DISPLAY_PATH, MEDIA, NativeHotkeys
        from mechrevo_cc_gui.hotkey_lifecycle import ManagedHotkeys
        from mechrevo_cc_gui import mux_page, supply_page
        from mechrevo_cc.supply_policy import validate as validate_supply
        from mechrevo_cc.backend import SUPPORT_MUX_WAKE_DGPU

        application = MechrevoApplication()
        application._preferences = UiPreferences(runtime / "ui.json")
        # The enclosing smoke uses the memory GSettings backend, never host settings.
        assert os.environ.get("GSETTINGS_BACKEND") == "memory"
        native_hotkeys = NativeHotkeys(desktop="GNOME")
        application._native_hotkeys = ManagedHotkeys(native_hotkeys, state_file=runtime / "hotkey-ownership.json")
        media_settings = native_hotkeys.settings[MEDIA]
        media_settings.set_strv("touchpad-toggle", ["XF86TouchpadToggle"])
        touchpad_settings = Gio.Settings.new("org.gnome.desktop.peripherals.touchpad")
        original_touchpad_policy = touchpad_settings.get_string("send-events")
        failure: list[BaseException] = []
        deadline = [time.monotonic() + 5]
        phase = [0]
        hotkeys_checked = [False]

        def verify_mux_confirmation(window, tree):
            group, = [widget for widget in tree if isinstance(widget, mux_page.MuxGroup)]
            assert group in tuple(widgets(window._stack.get_child_by_name("graphics")))
            helper = runtime / "fixture-mux"
            helper.touch()
            helper.chmod(0o700)
            model = SimpleNamespace(connect=lambda _callback: None, summary=None, payload={
                "machine": {"exact_match": True},
                "backend": {"snapshot": {"supported": SUPPORT_MUX_WAKE_DGPU}},
                "oem_firmware": {"mux": {"mode": "dgpu"}},
            })
            with (patch.object(mux_page, "HELPER", str(helper)),
                  patch.object(mux_page, "read_state", return_value={}) as state,
                  patch.object(Gio.Subprocess, "new") as launch):
                fixture = mux_page.MuxGroup(model, window)
                assert fixture.action.get_sensitive()
                fixture.action.emit("clicked")
                dialog, = [item for item in Gtk.Window.list_toplevels()
                           if isinstance(item, Adw.MessageDialog) and item.get_transient_for() == window]
                dialog.response("cancel")
                launch.assert_not_called()
                assert fixture.action.get_sensitive()
                state.return_value = {"state": "pending-reboot", "target": "hybrid",
                                      "boot_id": mux_page.boot_id()}
                fixture.refresh()
                assert not fixture.action.get_sensitive()

        def verify() -> bool:
            try:
                window = application.get_active_window()
                summary = application._model.summary
                if (
                    window is None
                    or not summary.dbus_available
                    or not summary.cache_cached
                    or summary.cache_generation < 1
                ):
                    if time.monotonic() < deadline[0]:
                        return GLib.SOURCE_CONTINUE
                    raise TimeoutError("GTK did not publish cached D-Bus Status")
                if not hotkeys_checked[0]:
                    assert window._stack.get_pages().get_n_items() == 1
                    overview = window._stack.get_visible_child()
                    model = application._model
                    snapshot = model.payload
                    label = overview._values["mux"]
                    with patch.object(label, "set_label", wraps=label.set_label) as draw:
                        model._publish(snapshot)
                        draw.assert_not_called()
                    window._stack.set_transition_duration(0)
                    window._sidebar.select_row(window._navigation_rows[1])
                    assert not overview.get_mapped()
                    model._publish(dict(snapshot, oem_firmware={"mux": {"mode": "hybrid"}}))
                    assert label.get_label() == "独显直连"
                    window._sidebar.select_row(window._navigation_rows[0])
                    assert label.get_label() == "混合输出"
                    model._publish(snapshot)
                    for row in window._navigation_rows:
                        window._sidebar.select_row(row)
                    window._sidebar.select_row(window._navigation_rows[0])
                tree = tuple(widgets(window))
                if not hotkeys_checked[0]:
                    verify_mux_confirmation(window, tree)
                    prefs = {"ac": {"mode": "keep", "brightness": 100},
                             "battery": {"mode": "keep", "brightness": None, "eco": False}}
                    with patch.object(supply_page, "read_config", return_value=prefs), \
                            patch.object(supply_page, "apply_setting") as apply:
                        group = supply_page.SupplyGroup()
                        assert group.rows["battery"][1].get_selected() == 0
                        group.rows["battery"][1].set_selected(1)
                        group.reapply_logo["battery"].set_active(True)
                        group.save(None)
                        saved = validate_supply(json.loads(apply.call_args.args[0][1]))
                        assert saved["ac"]["brightness"] == 100 and saved["battery"]["brightness"] == 0
                        assert saved["battery"]["reapply_logo"] and not saved["ac"]["reapply_logo"]
                    select_diagnostics = next(row for row in window._navigation_rows
                                              if row.get_name() == "diagnostics")
                    window._sidebar.select_row(select_diagnostics)
                    next(w for w in tree if w.get_name() == "open-hardware-tests").emit("clicked")
                    assert window._stack.get_visible_child_name() == "previews"
                    assert window._stack.get_visible_child().request_id is None
                    next(w for w in tree if w.get_name() == "return-to-diagnostics").emit("clicked")
                    assert window._stack.get_visible_child_name() == "diagnostics"
                    assert window._window_title.get_title() == "诊断与测试"
                    window._sidebar.select_row(window._navigation_rows[0])
                    hotkeys = window._stack.get_child_by_name("input")._native_hotkeys
                    assert hotkeys.buttons["display"].get_sensitive()
                    hotkeys.buttons["display"].emit("clicked")
                    assert not hotkeys.buttons["display"].get_sensitive()
                    assert native_hotkeys.settings["org.gnome.mutter.keybindings"].get_strv("switch-monitor") == ["XF86Display"]
                    assert native_hotkeys.display_settings.get_string("command") == "gnome-control-center display"
                    assert hotkeys.buttons["touchpad"].get_sensitive()
                    hotkeys.buttons["touchpad"].emit("clicked")
                    assert not hotkeys.buttons["touchpad"].get_sensitive()
                    assert media_settings.get_strv("touchpad-toggle") == ["XF86TouchpadToggle", "<Control><Super>F24"]
                    assert touchpad_settings.get_string("send-events") == original_touchpad_policy
                    # A newly added custom shortcut must block even an already adapted action.
                    custom_path = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/fn-fixture/"
                    custom = Gio.Settings.new_with_path(MEDIA + ".custom-keybinding", custom_path)
                    custom.set_string("binding", "<Super><Ctrl>F24")
                    media_settings.set_strv("custom-keybindings", [DISPLAY_PATH, custom_path])
                    hotkeys.refresh()
                    assert application._native_hotkeys.status("touchpad")["conflicts"]
                    assert not hotkeys.buttons["touchpad"].get_sensitive()
                    media_settings.set_strv("custom-keybindings", [DISPLAY_PATH])
                    hotkeys.refresh()
                    hotkeys_checked[0] = True
                preview = window._stack.get_child_by_name("previews")
                assert not preview.start.get_sensitive() and not preview.cancel.get_sensitive()
                label_texts = [
                    item.get_text().strip()
                    for item in tree
                    if isinstance(item, Gtk.Label)
                ]
                labels = set(label_texts)
                visible_text = "\n".join(label_texts)
                assert summary.cache_stale is False
                assert summary.status_error == "None"
                assert "SPL 76 W" in visible_text
                assert "独显直连" in visible_text
                assert "已关闭（保留原厂性能键）" in labels
                assert "10 秒 · 计时中" in labels
                ripple_buttons = [
                    item for item in tree
                    if isinstance(item, Gtk.Button)
                    and item.get_name() == "custom-ripple-button"
                ]
                assert len(ripple_buttons) == 1
                # Commands disable the controls until their asynchronous
                # read-back arrives. Wait for readiness before the next step.
                if not ripple_buttons[0].get_sensitive():
                    if time.monotonic() < deadline[0]:
                        return GLib.SOURCE_CONTINUE
                    raise TimeoutError(f"GTK keyboard controls did not become ready in phase {phase[0]}")
                firmware_buttons = [
                    item for item in tree
                    if isinstance(item, Gtk.Button)
                    and item.get_name() == "firmware-effect-button"
                ]
                firmware_dropdowns = [
                    item for item in tree
                    if isinstance(item, Gtk.DropDown)
                    and item.get_name() == "firmware-effect-dropdown"
                ]
                assert len(firmware_buttons) == 1
                assert len(firmware_dropdowns) == 1
                if phase[0] == 0:
                    keyboard = application._model.payload.get("keyboard_light", {})
                    assert keyboard.get("mode") == "custom-paused"
                    assert keyboard.get("brightness") is None and keyboard.get("brightness_raw") == 101
                    assert firmware_buttons[0].get_sensitive()
                    assert keyboard_fixture.methods.count("SetFirmwareEffect") == 0
                    phase[0] = 1
                    deadline[0] = time.monotonic() + 5
                    firmware_dropdowns[0].set_selected(2)
                    window._stack.get_child_by_name("lighting")._firmware_brightness.set_value(100)
                    firmware_buttons[0].emit("clicked")
                    return GLib.SOURCE_CONTINUE
                keyboard = application._model.payload.get("keyboard_light", {})
                if phase[0] == 1:
                    if (
                        keyboard_fixture.methods.count("SetFirmwareEffect") != 1
                        or keyboard.get("effect") != "reactive"
                    ):
                        if time.monotonic() < deadline[0]:
                            return GLib.SOURCE_CONTINUE
                        raise TimeoutError("GTK firmware effect command was not confirmed")
                    assert firmware_dropdowns[0].get_selected() == 2
                    assert len(keyboard_fixture.firmware_requests) == 1
                    assert keyboard_fixture.firmware_requests[0]["brightness"] == keyboard["brightness"] == 100
                    page = window._stack.get_child_by_name("lighting")
                    assert keyboard["system_backlight"] and page._brightness_step.get_value_as_int() == 20
                    page._brightness_step.set_value(15)
                    page._firmware_brightness.set_value(72)
                    phase[0] = "step"
                    deadline[0] = time.monotonic() + 5
                    page._save_step.emit("clicked")
                    return GLib.SOURCE_CONTINUE
                if phase[0] == "step":
                    page = window._stack.get_child_by_name("lighting")
                    assert keyboard_fixture.methods.count("SetBrightnessStep") == 1
                    assert keyboard["brightness_step"] == 15 and keyboard["brightness"] == 100
                    assert page._firmware_brightness.get_value() == 72
                    assert len(keyboard_fixture.firmware_requests) == 1
                    phase[0] = 2
                    deadline[0] = time.monotonic() + 5
                    firmware_dropdowns[0].set_selected(9)
                    firmware_buttons[0].emit("clicked")
                    return GLib.SOURCE_CONTINUE
                if phase[0] == 2:
                    if (len(keyboard_fixture.firmware_requests) != 2 or keyboard.get('effect') != 'gaming'):
                        if time.monotonic() < deadline[0]:
                            return GLib.SOURCE_CONTINUE
                        raise TimeoutError('GTK Gaming command was not confirmed')
                    assert keyboard_fixture.firmware_requests[-1]['name'] == 'gaming'
                    assert firmware_dropdowns[0].get_selected() == 9
                    phase[0] = 3
                    deadline[0] = time.monotonic() + 5
                    window._stack.get_child_by_name("lighting")._ripple_brightness.set_value(81)
                    ripple_buttons[0].emit("clicked")
                    return GLib.SOURCE_CONTINUE
                if (
                    "SetCustomRipple" not in keyboard_fixture.methods
                    or keyboard.get("mode") != "custom"
                ):
                    if time.monotonic() < deadline[0]:
                        return GLib.SOURCE_CONTINUE
                    raise TimeoutError("GTK custom ripple command was not confirmed")
                if phase[0] == 3:
                    assert keyboard.get("brightness") == 81
                    assert keyboard_fixture.methods.count("SetCustomRipple") == 1
                    from datetime import datetime, timezone
                    page = window._stack.get_child_by_name('lighting')
                    assert not page._mode_effect_switch.get_active()
                    page._mode_effect_switch.set_active(True)
                    assert application._preferences.values['mode_effects']
                    assert page._mode_style.get_selected() == 0
                    page._mode_style.set_selected(1)
                    assert application._preferences.values["mode_style"] == "circle"
                    payload = dict(application._model.payload)
                    sync = dict(running=True, baseline_established=True, baseline_established_utc='2026-01-01T00:00:00+00:00',
                                transitions=0, last_transition_utc=None, stable_oem_mode='office')
                    payload['physical_key_profile_sync'] = sync
                    application._model._publish(payload)
                    sync = dict(sync, transitions=1, last_transition_utc=datetime.now(timezone.utc).isoformat(),
                                stable_oem_mode='balanced', last_transition_reason='physical-key-ec-edge')
                    payload = dict(payload, physical_key_profile_sync=sync)
                    application._model._publish(payload)
                    application._model._publish(payload)
                    phase[0] = 4
                    deadline[0] = time.monotonic()+5
                    return GLib.SOURCE_CONTINUE
                # The session service owns playback, including while GTK is open.
                assert "PlayModeEffect" not in keyboard_fixture.methods
                page = window._stack.get_child_by_name('lighting')
                if phase[0] == 4:
                    assert "SetWelcomeEffect" not in keyboard_fixture.methods
                    model = application._model
                    record = dict(state="recorded", name="gaming", speed=5, brightness=50,
                                  direction="none", enabled=True, battery_brightness=0)
                    model._publish(dict(model.payload, oem_firmware={"keyboard_welcome": record}))
                    page._update()
                    page._welcome_slots.set_selected(1)
                    page._load_efi.emit("clicked")
                    assert page._welcome_params()["name"] == "gaming"
                    assert page._welcome_params()["brightness"] == 50
                    page._welcome_brightness.set_value(99)
                    assert page._welcome_slots.get_selected() == 0
                    assert "PreviewWelcomeEffect" not in keyboard_fixture.methods
                    page._welcome_slots.set_selected(1)
                    assert page._welcome_preview.is_sensitive()
                    page._welcome_preview.emit("clicked")
                    phase[0] = 5
                    deadline[0] = time.monotonic() + 5
                    return GLib.SOURCE_CONTINUE
                if phase[0] == 5:
                    if "已启动" not in page._welcome_row.get_subtitle():
                        if time.monotonic() < deadline[0]:
                            return GLib.SOURCE_CONTINUE
                        raise TimeoutError(page._welcome_row.get_subtitle())
                    assert keyboard_fixture.methods.count("PreviewWelcomeEffect") == 1
                    assert "SetWelcomeEffect" not in keyboard_fixture.methods
                    assert application._preferences.values["last_welcome"] is None
                    page._on_welcome_apply(None)
                    phase[0] = 6
                    deadline[0] = time.monotonic() + 5
                    return GLib.SOURCE_CONTINUE
                if "欢迎指令已发送" not in page._welcome_row.get_subtitle():
                    if time.monotonic() < deadline[0]:
                        return GLib.SOURCE_CONTINUE
                    raise TimeoutError(page._welcome_row.get_subtitle())
                assert keyboard_fixture.methods.count("SetWelcomeEffect") == 1
                page._welcome_slots.set_selected(0)
                page._welcome_brightness.set_value(0)
                page._load_welcome(None)
                assert page._welcome_slots.get_selected() == 1
                assert page._welcome_params()["brightness"] == 99
                assert UiPreferences(runtime / 'ui.json').values["last_welcome"]["brightness"] == 99
                assert UiPreferences(runtime / 'ui.json').values["last_welcome"]["name"] == "gaming"
                assert keyboard_fixture.methods.count("SetWelcomeEffect") == 1
                page._mode_effect_switch.set_active(False)
                assert not UiPreferences(runtime / 'ui.json').values['mode_effects']
                window.close()
                assert window._stack.get_child_by_name("input")._native_hotkeys.timer is None
                assert application._native_hotkeys.restore()["status"] == "RESTORED"
                assert media_settings.get_strv("touchpad-toggle") == ["XF86TouchpadToggle"]
                assert native_hotkeys.settings["org.gnome.mutter.keybindings"].get_strv("switch-monitor") == ["<Super>p", "XF86Display"]
            except BaseException as error:
                failure.append(error)
            application.quit()
            return GLib.SOURCE_REMOVE

        GLib.timeout_add(50, verify)
        returncode = application.run([])
        if failure:
            raise failure[0]
        assert returncode == 0
    finally:
        keyboard_fixture.close()
        daemon.terminate()
        try:
            daemon.wait(timeout=5)
        except subprocess.TimeoutExpired:
            daemon.kill()
            daemon.wait(timeout=5)
        service.terminate()
        try:
            service.wait(timeout=5)
        except subprocess.TimeoutExpired:
            service.kill()
            service.wait(timeout=5)
    print("GTK D-Bus smoke: PASS (Chinese pages; close; one-click firmware effect; custom ripple roundtrip; reserved controls disabled)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
