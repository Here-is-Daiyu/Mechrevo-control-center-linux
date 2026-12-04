#!/usr/bin/env python3
"""Exercise the real Gio session-bus surface without touching hardware."""

from __future__ import annotations

import json
import subprocess
import sys
import time

from gi.repository import Gio, GLib

from mechrevo_cc.readonly_contract import ReadonlyContract
from mechrevo_cc.service import (
    BUS_NAME,
    INTERFACE_NAME,
    OBJECT_PATH,
    ReadonlyDbusService,
)


def _runner(command: list[str]) -> subprocess.CompletedProcess[str]:
    output = json.dumps({"ready": True, "command": command[1:]})
    return subprocess.CompletedProcess(command, 0, stdout=output, stderr="")


def _fixture_status() -> dict[str, object]:
    feature_keys = (
        "software_performance_profile", "fixed_oem_modes_ec",
        "custom_cpu_power", "custom_gpu_ctgp_dynamic_boost",
        "fan_boost", "restore_default_fan", "custom_fan_curve",
        "nvidia_clock_offsets", "turbo_gpu_oc", "mux", "igpu_eco",
        "fixed_oem_modes_nvidia_tail", "display_color_calibration",
        "battery_three_modes", "deep_sleep", "shutdown_usb", "ac_recovery",
        "lighting_idle_timer", "keyboard_light_effect",
        "keyboard_light_brightness", "keyboard_light_speed",
        "keyboard_gaming_palette", "lid_logo_effect", "lid_logo_brightness",
        "lid_logo_speed", "system_wifi_radio", "system_bluetooth_radio",
        "input_touchpad", "system_webcam", "input_windows_key_lock",
        "system_function_key_osd", "input_fn_key_lock",
        "input_copilot_key_lock", "input_touchpad_hotkey",
        "input_screen_rotation_hotkey", "input_keyboard_remapping",
    )
    return {
        "machine": {"exact_match": True},
        "backend": {
            "available": True,
            "lease_state": "idle",
            "screen_flip_hotkey": "disabled",
            "igpu_eco": {
                "dgpu_power_state": "on",
                "supported": True,
                "write_gate_open": False,
            },
            "snapshot": {
                "mode_name": "balanced",
                "candidate_cpu_temp_c": 42,
                "candidate_gpu_temp_c": 39,
                "candidate_fan1_rpm": 1800,
                "candidate_fan2_rpm": 1700,
                "fan_boost": 0,
                "fan_switch_enabled": True,
                "fan_switch_ms": 300,
                "fan_respective": True,
                "cpu_spl_w": 76,
                "cpu_sppt_w": 84,
                "cpu_fppt_w": 86,
                "cpu_tcc_enabled": True,
                "cpu_tcc_c": 95,
                "gpu_ctgp_control_enabled": True,
                "gpu_ctgp_target_w": 110,
                "gpu_dynamic_boost_enabled": True,
                "gpu_dynamic_boost_w": 5,
                "battery_health_mode_name": "balanced",
                "battery_health_raw_hex": "0x19",
                "usb_charger_enabled": False,
                "ac_recovery_enabled": False,
                "win_key_locked": True,
                "fn_key_enabled": False,
                "copilot_key_locked": False,
                "logo_effect_name": "single",
                "logo_effectively_on": True,
                "logo_brightness": 3,
                "logo_rgb_raw": [255, 0, 0],
            },
        },
        "oem_firmware": {
            "available": True,
            "mux": {"mode": "dgpu", "known_value": True},
            "ac_recovery": {"support_raw": 0, "status_raw": 0},
        },
        "standard_linux": {
            "power_profile": {"available": True, "stdout": "balanced"},
            "cpu_epp": {"available": True, "values": ["balance_performance"]},
            "battery": {
                "available": True,
                "batteries": [{"name": "BAT0", "capacity_percent": "80", "status": "Charging"}],
            },
            "drm_topology": {
                "available": True,
                "cards": [{"name": "card1", "boot_vga": "1"}],
            },
            "nvidia": {"available": True, "stdout": "RTX 5070 Ti Laptop GPU"},
            "devices": {
                "wifi": {"available": True, "interfaces": [{"name": "wlan0", "operstate": "up"}]},
                "bluetooth": {"available": True, "controllers": [{"name": "hci0"}]},
                "camera": {"available": True, "devices": [{"name": "video0"}]},
                "touchpad": {"available": True, "devices": [{"event": "event9", "name": "Touchpad"}]},
                "keyboard": {"available": True, "devices": [{"event": "event3", "name": "Keyboard"}]},
                "uinput": {"available": True},
                "rfkill": [],
            },
        },
        "physical_key_profile_sync": {"running": True},
        "features": {
            key: (
                "blocked-shared-wmi-owner-conflict-production-handler-"
                "intentionally-disabled-oem-performance-key-preserved"
                if key == "input_screen_rotation_hotkey"
                else "read-only-smoke-blocker"
            )
            for key in feature_keys
        },
    }


def serve() -> int:
    loop = GLib.MainLoop()
    contract = ReadonlyContract(
        collector=_fixture_status,
        runner=_runner,
    )
    service = ReadonlyDbusService(contract)
    registration: dict[str, Gio.DBusConnection] = {}

    def acquired(connection: Gio.DBusConnection, _name: str) -> None:
        service.register(connection)
        registration["connection"] = connection

    owner = Gio.bus_own_name(
        Gio.BusType.SESSION,
        BUS_NAME,
        Gio.BusNameOwnerFlags.NONE,
        acquired,
        None,
        lambda _connection, _name: loop.quit(),
    )
    try:
        loop.run()
    finally:
        connection = registration.get("connection")
        if connection is not None:
            service.unregister(connection)
        Gio.bus_unown_name(owner)
    return 0


def call(
    connection: Gio.DBusConnection,
    interface: str,
    method: str,
    parameters: GLib.Variant | None,
) -> tuple[object, ...]:
    reply = connection.call_sync(
        BUS_NAME,
        OBJECT_PATH,
        interface,
        method,
        parameters,
        None,
        Gio.DBusCallFlags.NO_AUTO_START,
        1500,
        None,
    )
    return reply.unpack()


def smoke() -> int:
    fixture = subprocess.Popen([sys.executable, __file__, "--serve-fixture"])
    try:
        connection = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        deadline = time.monotonic() + 5
        while True:
            try:
                status = json.loads(call(
                    connection, INTERFACE_NAME, "Status", None
                )[0])
                cache = status.get("status_cache", {})
                if cache.get("generation", 0) >= 1:
                    break
            except GLib.Error:
                pass
            if time.monotonic() >= deadline:
                raise TimeoutError("Status cache did not publish its first snapshot")
            time.sleep(0.05)

        xml = call(
            connection,
            "org.freedesktop.DBus.Introspectable",
            "Introspect",
            None,
        )[0]
        plan = json.loads(call(
            connection,
            INTERFACE_NAME,
            "Plan",
            GLib.Variant("(ss)", ("set-mux", '{"target":"hybrid"}')),
        )[0])
        preflight = json.loads(call(
            connection,
            INTERFACE_NAME,
            "Preflight",
            GLib.Variant("(ss)", ("set-turbo-gpu-oc", '{"state":"on"}')),
        )[0])
        color_plan = json.loads(call(
            connection,
            INTERFACE_NAME,
            "Plan",
            GLib.Variant("(ss)", (
                "set-display-color-profile", '{"profile":"default"}',
            )),
        )[0])
        color_preflight = json.loads(call(
            connection,
            INTERFACE_NAME,
            "Preflight",
            GLib.Variant("(ss)", (
                "set-display-color-profile", '{"profile":"srgb"}',
            )),
        )[0])

        assert status["read_only"] is True
        assert status["backend"]["snapshot"]["mode_name"] == "balanced"
        assert "keyboard_light" not in status
        assert status["contract"]["methods"] == ["Status", "Plan", "Preflight"]
        assert status["status_cache"]["enabled"] is True
        assert status["status_cache"]["cached"] is True
        assert status["status_cache"]["generation"] >= 1
        assert status["status_cache"]["refreshing"] is False
        assert status["status_cache"]["stale"] is False
        assert isinstance(status["status_cache"]["age_ms"], int)
        assert status["status_cache"]["last_error"] is None
        assert "status_error" not in status
        assert '<method name="Status">' in xml
        assert '<method name="Plan">' in xml
        assert '<method name="Preflight">' in xml
        assert "Apply" not in xml
        assert plan["read_only"] is True
        assert plan["result"]["command"] == ["plan-mux", "hybrid"]
        assert preflight["result"]["command"] == [
            "preflight-nvidia-validation"
        ]
        assert preflight["result"]["ready"] is False
        assert any(
            "deferred by the user" in blocker
            for blocker in preflight["result"]["blockers"]
        )
        assert color_plan["read_only"] is True
        assert color_plan["result"]["command"] == [
            "plan-display-color-profile", "default"
        ]
        assert color_preflight["read_only"] is True
        assert color_preflight["result"]["command"] == [
            "preflight-display-color-profile", "srgb"
        ]
    finally:
        fixture.terminate()
        try:
            fixture.wait(timeout=5)
        except subprocess.TimeoutExpired:
            fixture.kill()
            fixture.wait(timeout=5)
    print("D-Bus read-only smoke: PASS (Status/Plan/Preflight; no Apply)")
    return 0


if __name__ == "__main__":
    raise SystemExit(serve() if "--serve-fixture" in sys.argv else smoke())
