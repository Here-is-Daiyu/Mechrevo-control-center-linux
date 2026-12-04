#!/usr/bin/env python3
"""Verify local Status recovery and GTK blockers with no D-Bus service."""

from __future__ import annotations

import os
import socket
import subprocess
import time
from collections.abc import Iterator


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


def fixture_status() -> dict[str, object]:
    return {
        "machine": {"exact_match": True},
        "backend": {
            "available": True,
            "lease_state": "idle",
            "screen_flip_hotkey": "disabled",
            "snapshot": {
                "mode_name": "balanced",
                "candidate_cpu_temp_c": 42,
                "candidate_gpu_temp_c": 39,
                "candidate_fan1_rpm": 1800,
                "candidate_fan2_rpm": 1700,
                "fan_boost": 0,
                "win_key_locked": True,
                "fn_key_enabled": False,
                "copilot_key_locked": False,
                "logo_effect_name": "single",
                "logo_effectively_on": True,
                "logo_brightness": 3,
                "logo_rgb_raw": [255, 0, 0],
            },
        },
        "oem_firmware": {"available": True, "mux": {"mode": "dgpu"}},
        "standard_linux": {"devices": {}},
        "keyboard_light": {
            "available": False,
            "connected": False,
            "reason": "offline fixture",
        },
        "features": {
            "fixed_oem_modes_ec": "read-only",
            "fan_boost": "read-only",
            "lid_logo_effect": "read-only-gui-broker-pending",
            "mux": "read-only-write-blocked-oem-commit-unresolved",
            "battery_three_modes": "read-only-write-blocked",
            "input_windows_key_lock": "firmware-state-readable-locked",
            "input_screen_rotation_hotkey": (
                "blocked-shared-wmi-owner-conflict-production-handler-"
                "intentionally-disabled-oem-performance-key-preserved"
            ),
        },
    }


class FixtureFallback:
    def __init__(self) -> None:
        self.calls = 0

    def get_status(self) -> dict[str, object]:
        self.calls += 1
        return fixture_status()


def main() -> int:
    os.environ["MECHREVO_DBUS_BUS"] = "session"
    from mechrevo_cc_gui.dbus_adapter import DbusReadonlyAdapter

    fallback = FixtureFallback()
    adapter = DbusReadonlyAdapter(fallback, timeout_msec=100)
    status = adapter.get_status()
    assert status["status_source"] == "local-readonly-recovery"
    assert status["read_only"] is True
    assert status["dbus"]["available"] is False
    assert status["dbus"]["fallback"] is True
    plan = adapter.plan("set-mux", {"target": "hybrid"})
    preflight = adapter.preflight("set-mux", {"target": "hybrid"})
    assert plan["error"]["code"] == "dbus-unavailable"
    assert preflight["error"]["code"] == "dbus-unavailable"
    assert fallback.calls == 1

    display = f":{600 + os.getpid() % 300}"
    daemon = subprocess.Popen([
        "gtk4-broadwayd", "--address=127.0.0.1",
        f"--port={free_port()}", display,
    ], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        time.sleep(0.1)
        if daemon.poll() is not None:
            _stdout, stderr = daemon.communicate()
            raise RuntimeError(f"gtk4-broadwayd failed: {stderr.strip()}")
        os.environ["GDK_BACKEND"] = "broadway"
        os.environ["BROADWAY_DISPLAY"] = display
        import gi

        gi.require_version("Gtk", "4.0")
        from gi.repository import GLib, Gtk
        from mechrevo_cc_gui.application import MechrevoApplication

        application = MechrevoApplication(provider=adapter)
        failure: list[BaseException] = []
        deadline = time.monotonic() + 5

        def verify() -> bool:
            try:
                window = application.get_active_window()
                summary = application._model.summary
                if (
                    window is None
                    or summary.dbus_available
                    or summary.mode != "balanced"
                ):
                    if time.monotonic() < deadline:
                        return GLib.SOURCE_CONTINUE
                    raise TimeoutError("GTK did not publish local recovery Status")
                tree = tuple(widgets(window))
                preview = window._stack.get_child_by_name("previews")
                daily = window._daily_controller
                preview_widgets = set(widgets(preview)) | set(widgets(daily))
                preview_widgets |= {widget for inline in daily.inline_controls for row in inline.rows for widget in widgets(row)}
                controls = [
                    item for item in tree
                    if isinstance(item, (
                        Gtk.Switch, Gtk.DropDown, Gtk.Scale,
                        Gtk.ColorButton, Gtk.SpinButton,
                    )) and item not in preview_widgets and item.get_visible()
                ]
                assert all(not control.get_sensitive() for control in controls), [
                    (type(control).__name__, control.get_name()) for control in controls if control.get_sensitive()]
                # Offline drafts/navigation are allowed; hardware submission is not.
                assert not preview.start.get_sensitive() and not preview.cancel.get_sensitive()
                assert preview.request_id is None
                assert not daily.start.get_sensitive() and not daily.cancel.get_sensitive()
                assert daily.request_id is None
                for inline in daily.inline_controls:
                    assert not inline.button.get_sensitive()
                for _operation, row, button in preview.entries:
                    assert button.get_sensitive() and "尚未启用" in row.get_subtitle()
                reserved = [
                    item for item in tree
                    if isinstance(item, Gtk.Widget)
                    and item.has_css_class("unaccepted-control")
                ]
                assert len(reserved) == 13, len(reserved)
                assert all(not control.get_sensitive() for control in reserved)
                text = "\n".join(
                    item.get_text() for item in tree if isinstance(item, Gtk.Label)
                )
                assert "离线恢复" in text
                assert "本地恢复" in text
                assert "状态：" in text
                assert "平衡" in text
                assert "balanced" not in text
                assert "42 °C" in text
                assert summary.cache_enabled is False
                assert summary.cache_stale is False
                assert summary.status_error == "None"
                assert fallback.calls >= 2
                assert "apply" not in {line.strip().casefold() for line in text.splitlines()}
                window.close()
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
        daemon.terminate()
        try:
            daemon.wait(timeout=5)
        except subprocess.TimeoutExpired:
            daemon.kill()
            daemon.wait(timeout=5)
    print("Offline recovery smoke: PASS (Chinese local Status; controls disabled)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
