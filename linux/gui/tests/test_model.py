from __future__ import annotations

from collections.abc import Callable, Mapping
import unittest
import threading
import json
import time
from typing import Any
from unittest.mock import patch

from mechrevo_cc import keyboard_light as keyboard_light_module
from mechrevo_cc_gui import model as model_module

from mechrevo_cc_gui.model import (
    AsyncCommandLifecycle,
    CompositeStatusAdapter,
    INPUT_CAPABILITIES,
    LIGHTING_CAPABILITIES,
    LIGHTING_IDLE_TIMER_OPTIONS,
    PollingModel,
    ReadonlyStatusAdapter,
    capability_subtitle,
    capability_view,
    feature_rows,
    input_capability_rows,
    lighting_capability_rows,
    summarize_status,
)
from mechrevo_cc_gui.keyboard_light import (
    KeyboardLightClient,
    KeyboardLightError,
    keyboard_light_rows,
)


class ModelTests(unittest.TestCase):

    def test_gpu_readback_hides_inactive_budgets(self):
        snapshot = dict(gpu_ctgp_control_enabled=0, gpu_ctgp_target_w=115,
                        gpu_dynamic_boost_control_enabled=0, gpu_dynamic_boost_enabled=1,
                        gpu_dynamic_boost_w=25)
        def value():
            return capability_view({"backend": {"snapshot": snapshot}}, "custom_gpu_ctgp_dynamic_boost").value
        self.assertNotIn("W", value())
        snapshot["gpu_dynamic_boost_control_enabled"] = 1
        self.assertIn("25 W", value())
        snapshot.update(gpu_dynamic_boost_enabled=0, gpu_ctgp_control_enabled=1)
        self.assertNotIn("25 W", value())
        self.assertIn("115 W", value())

    def test_gpu_partial_sleep_explains_audio_and_cumulative_time(self):
        gpu = dict(state="unconfirmed", pci_address="0000:01:00.0", functions=[
            dict(pci_address="0000:01:00.0", runtime_suspended_ms="42420", runtime_status="suspended"),
            {"pci_address": "0000:01:00.1", "class": "0x040300", "runtime_status": "active"}])
        payload = {"standard_linux": {"nvidia_runtime_pm": {"gpus": [gpu]}}}
        value = capability_view(payload, "nvidia_runtime_pm").value
        self.assertIn("音频", value)
        self.assertIn("42 秒", value)
        self.assertNotIn("D3cold", value)

    def test_async_command_lifecycle_is_single_flight_and_terminal_after_close(
        self,
    ) -> None:
        lifecycle = AsyncCommandLifecycle()

        first = lifecycle.begin()
        self.assertEqual(first, 1)
        self.assertFalse(lifecycle.can_begin)
        self.assertIsNone(lifecycle.begin())
        self.assertTrue(lifecycle.begin_execution(first))
        self.assertFalse(lifecycle.begin_execution(first))
        self.assertTrue(lifecycle.complete(first))
        self.assertTrue(lifecycle.can_begin)
        self.assertFalse(lifecycle.complete(first))

        second = lifecycle.begin()
        self.assertEqual(second, 2)
        self.assertFalse(lifecycle.complete(first))
        self.assertFalse(lifecycle.can_begin)
        lifecycle.close()
        self.assertFalse(lifecycle.complete(second))
        self.assertFalse(lifecycle.can_begin)
        self.assertIsNone(lifecycle.begin())

    def test_async_command_close_rejects_uncommitted_execution(self) -> None:
        lifecycle = AsyncCommandLifecycle()
        token = lifecycle.begin()
        self.assertEqual(token, 1)

        lifecycle.close()

        self.assertFalse(lifecycle.begin_execution(token))
        self.assertFalse(lifecycle.complete(token))

    def test_async_command_unknown_completion_fails_closed(self) -> None:
        lifecycle = AsyncCommandLifecycle()
        token = lifecycle.begin()
        self.assertEqual(token, 1)

        self.assertTrue(lifecycle.fail_closed(token, "completion unavailable"))
        self.assertEqual(lifecycle.terminal_error, "completion unavailable")
        self.assertFalse(lifecycle.can_begin)
        self.assertFalse(lifecycle.complete(token))
        self.assertIsNone(lifecycle.begin())

    def test_adapter_never_exposes_write_method(self) -> None:
        adapter = ReadonlyStatusAdapter(lambda: {"machine": {"exact_match": True}})
        self.assertEqual(adapter.get_status()["machine"]["exact_match"], True)
        self.assertFalse(any(name.startswith(("write", "apply", "set"))
                             for name in dir(adapter)))

    def test_adapter_converts_collector_failure_to_unavailable(self) -> None:
        def fail() -> dict[str, Any]:
            raise RuntimeError("offline")

        status = ReadonlyStatusAdapter(fail).get_status()
        self.assertFalse(status["backend"]["available"])
        self.assertIn("offline", status["backend"]["reason"])

    def test_summary_handles_backend_not_loaded(self) -> None:
        summary = summarize_status({
            "machine": {"exact_match": True},
            "backend": {"available": False, "reason": "not loaded"},
        })
        self.assertTrue(summary.machine_ok)
        self.assertFalse(summary.backend_available)
        self.assertEqual(summary.backend_reason, "not loaded")
        self.assertEqual(summary.lease_state, "idle")

    def test_summary_uses_standard_temperature_without_inventing_fans(self) -> None:
        summary = summarize_status({
            "machine": {"exact_match": True},
            "backend": {"available": False, "reason": "not loaded"},
            "standard_linux": {
                "thermal": {
                    "cpu": {
                        "available": True,
                        "temperature_c": 64.25,
                        "source": "hwmon:k10temp:Tctl",
                    },
                    "gpu": {
                        "available": True,
                        "temperature_c": 61.0,
                        "source": "hwmon:amdgpu:edge",
                    },
                },
            },
        })

        self.assertEqual(summary.temperature_cpu, "64.25")
        self.assertEqual(summary.temperature_cpu_source, "hwmon:k10temp:Tctl")
        self.assertEqual(summary.temperature_gpu, "61.0")
        self.assertEqual(summary.temperature_gpu_source, "hwmon:amdgpu:edge")
        self.assertEqual(summary.fan_cpu, "Unavailable")
        self.assertEqual(summary.fan_cpu_source, "oem-backend-required")
        self.assertEqual(summary.fan_gpu, "Unavailable")

    def test_summary_prefers_oem_telemetry_when_backend_is_available(self) -> None:
        summary = summarize_status({
            "machine": {"exact_match": True},
            "backend": {
                "available": True,
                "snapshot": {
                    "candidate_cpu_temp_c": 70,
                    "candidate_gpu_temp_c": 58,
                    "candidate_fan1_rpm": 2100,
                    "candidate_fan2_rpm": 1950,
                },
            },
            "standard_linux": {
                "thermal": {
                    "cpu": {
                        "available": True,
                        "temperature_c": 64.25,
                        "source": "hwmon:k10temp:Tctl",
                    },
                    "gpu": {
                        "available": True,
                        "temperature_c": 61.0,
                        "source": "hwmon:amdgpu:edge",
                    },
                },
            },
        })

        self.assertEqual(summary.temperature_cpu, "70")
        self.assertEqual(summary.temperature_cpu_source, "oem-ec:0x043e")
        self.assertEqual(summary.temperature_gpu, "58")
        self.assertEqual(summary.temperature_gpu_source, "oem-ec:0x044f")
        self.assertEqual(summary.fan_cpu, "2100")
        self.assertEqual(summary.fan_gpu, "1950")

    def test_summary_exposes_cache_stale_and_error_metadata(self) -> None:
        summary = summarize_status({
            "read_only": True,
            "dbus": {"available": True},
            "status_cache": {
                "enabled": True,
                "cached": True,
                "generation": 7,
                "refreshing": False,
                "stale": True,
                "age_ms": 6400,
                "last_error": {
                    "code": "status-refresh-failed",
                    "message": "fixture timeout",
                },
            },
        })

        self.assertTrue(summary.cache_enabled)
        self.assertTrue(summary.cache_cached)
        self.assertEqual(summary.cache_generation, 7)
        self.assertTrue(summary.cache_stale)
        self.assertEqual(summary.cache_age, "6400 ms")
        self.assertEqual(summary.status_error, "fixture timeout")

    def test_feature_rows_are_sorted_and_stringified(self) -> None:
        rows = feature_rows({"features": {"z": True, "a": "blocked"}})
        self.assertEqual(rows, [("a", "blocked"), ("z", "True")])

    def test_input_capability_rows_keep_stable_disabled_slots(self) -> None:
        rows = input_capability_rows({
            "features": {"input_touchpad_hotkey": "partial-oem-evidence"}
        })
        self.assertEqual([item.feature_key for item, _state in rows], [
            "system_wifi_radio",
            "system_bluetooth_radio",
            "input_touchpad",
            "system_webcam",
            "input_windows_key_lock",
            "system_function_key_osd",
            "input_fn_key_lock",
            "input_copilot_key_lock",
            "input_touchpad_hotkey",
            "input_screen_rotation_hotkey",
            "input_keyboard_remapping",
        ])
        self.assertEqual(len(rows), len(INPUT_CAPABILITIES))
        states = {item.feature_key: view.status for item, view in rows}
        self.assertEqual(states["input_touchpad_hotkey"], "partial-oem-evidence")
        self.assertEqual(states["system_wifi_radio"], "unavailable")
        actions = {item.feature_key: item.oem_actions for item, _view in rows}
        self.assertEqual(
            actions["input_windows_key_lock"],
            ("WINKEY_UNLOCK", "WINKEY_LOCK"),
        )
        self.assertEqual(
            actions["input_fn_key_lock"],
            ("FNKEY_UNLOCK", "FNKEY_LOCK"),
        )
        titles = {item.feature_key: item.title for item, _view in rows}
        self.assertEqual(
            actions["input_copilot_key_lock"],
            ("COPILOTKEY_UNLOCK", "COPILOTKEY_LOCK"),
        )
        self.assertEqual(
            titles["input_copilot_key_lock"],
            "Copilot key (temporary software feature)",
        )
        self.assertEqual(
            actions["input_screen_rotation_hotkey"],
            ("WMI_NOTIFY_D2_PAYLOAD_D0",),
        )

    def test_lighting_capability_rows_keep_all_unvalidated_controls(self) -> None:
        rows = lighting_capability_rows({
            "features": {"keyboard_gaming_palette": "four-slots-known"}
        })
        self.assertEqual([item.feature_key for item, _state in rows], [
            "lighting_idle_timer",
            "keyboard_light_effect",
            "keyboard_light_brightness",
            "keyboard_light_speed",
            "keyboard_gaming_palette",
            "lid_logo_effect",
            "lid_logo_brightness",
        ])
        self.assertEqual(len(rows), len(LIGHTING_CAPABILITIES))
        states = {item.feature_key: view.status for item, view in rows}
        self.assertEqual(states["keyboard_gaming_palette"], "four-slots-known")
        self.assertEqual(states["lighting_idle_timer"], "unavailable")
        self.assertEqual(LIGHTING_IDLE_TIMER_OPTIONS[0], "10 seconds")
        self.assertEqual(LIGHTING_IDLE_TIMER_OPTIONS[-1], "Off")
        speed = capability_view({
            "backend": {
                "available": True,
                "snapshot": {"logo_effectively_on": True},
            },
        }, "lid_logo_speed")
        self.assertEqual(speed.value, "Firmware-paced; speed is not adjustable")
        self.assertIsNone(speed.active)
        self.assertEqual(speed.control_surface, "status-only")

    def test_capability_view_separates_live_value_status_and_blockers(self) -> None:
        payload = {
            "read_only": True,
            "dbus": {"available": True, "read_only": True},
            "machine": {"exact_match": True},
            "backend": {
                "available": True,
                "snapshot": {
                    "cpu_spl_w": 76,
                    "cpu_sppt_w": 84,
                    "cpu_fppt_w": 86,
                    "cpu_tcc_enabled": True,
                    "cpu_tcc_c": 95,
                },
            },
            "features": {"custom_cpu_power": "read-only"},
        }
        view = capability_view(payload, "custom_cpu_power", "Custom CPU power")
        self.assertEqual(view.status, "read-only")
        self.assertIn("SPL 76 W", view.value)
        self.assertIn("Capability state: read-only", view.blockers)
        self.assertIn("Blockers:", capability_subtitle(view, include_value=True))
        self.assertTrue(any("no Apply" in blocker for blocker in view.blockers))

    def test_capability_view_marks_offline_recovery_without_hiding_state(self) -> None:
        view = capability_view({
            "dbus": {
                "available": False,
                "read_only": True,
                "fallback": True,
                "reason": "name has no owner",
            },
            "machine": {"exact_match": True},
            "backend": {
                "available": True,
                "snapshot": {"mode_name": "balanced"},
            },
            "features": {"fixed_oem_modes_ec": "read-only"},
        }, "fixed_oem_modes_ec")
        self.assertEqual(view.value, "balanced")
        self.assertTrue(any("D-Bus service unavailable" in item for item in view.blockers))

    def test_profile_sync_explains_stable_edge_policy_in_chinese(self) -> None:
        view = capability_view({
            "machine": {"exact_match": True},
            "backend": {"available": True},
            "standard_linux": {
                "power_profile": {"stdout": "balanced"},
                "cpu_epp": {"values": ["balance_performance"]},
            },
            "physical_key_profile_sync": {
                "running": True,
                "baseline_established": True,
                "phase": "monitoring",
            },
            "features": {
                "software_performance_profile":
                    "available-integrated-physical-key-sync-active",
            },
        }, "software_performance_profile")

        self.assertIn("GNOME 模式 平衡", view.value)
        self.assertIn("静态值不会覆盖手动选择", view.value)

    def test_display_color_uses_colord_readback_and_precise_blockers(self) -> None:
        view = capability_view({
            "machine": {"exact_match": True},
            "backend": {"available": True},
            "standard_linux": {
                "display_color": {
                    "backend": {"available": True, "daemon_version": "1.4.8"},
                    "device": {
                        "vendor": "BOE",
                        "model": "NE160QDM-NZL",
                        "matches_oem_panel": True,
                        "metadata": {"XRANDR_name": "eDP-1"},
                    },
                    "active_profile": {"title": "Built-in display"},
                    "active_oem_profile": None,
                    "blockers": [
                        "verified OEM srgb ICC profile is not associated with the internal display"
                    ],
                },
            },
            "features": {
                "display_color_calibration":
                    "read-only-colord-device-ready-oem-profile-association-pending"
            },
        }, "display_color_calibration")

        self.assertIn("BOE NE160QDM-NZL", view.value)
        self.assertIn("eDP-1", view.value)
        self.assertIn("Built-in display", view.value)
        self.assertTrue(any("not associated" in item for item in view.blockers))

    def test_external_and_standard_status_do_not_inherit_kernel_blocker(self) -> None:
        payload = {
            "machine": {"exact_match": False},
            "backend": {"available": False, "reason": "not loaded"},
            "standard_linux": {
                "devices": {
                    "wifi": {
                        "available": True,
                        "interfaces": [{"name": "wlan0", "operstate": "up"}],
                    },
                    "rfkill": [{
                        "type": "wlan", "soft_blocked": False,
                        "hard_blocked": False,
                    }],
                },
            },
            "keyboard_light": {
                "connected": True,
                "effect": "wave",
            },
            "features": {
                "system_wifi_radio": "standard-linux-device-detected",
                "keyboard_light_effect": "external-backend-read-only",
            },
        }
        wifi = capability_view(payload, "system_wifi_radio")
        lighting = capability_view(payload, "keyboard_light_effect")
        self.assertTrue(wifi.active)
        self.assertFalse(any("Kernel read backend" in item for item in wifi.blockers))
        self.assertFalse(any("DMI/BIOS" in item for item in wifi.blockers))
        self.assertIn("HID 0x88 wave", lighting.value)
        self.assertFalse(any("Kernel read backend" in item for item in lighting.blockers))

    def test_capability_view_exposes_nvidia_and_ac_backend_boundaries(self) -> None:
        payload = {
            "machine": {"exact_match": True},
            "backend": {
                "available": True,
                "snapshot": {"ac_recovery_enabled": False},
            },
            "oem_firmware": {
                "ac_recovery": {"support_raw": 0, "status_raw": 0},
            },
            "features": {
                "nvidia_clock_offsets": "deferred-xorg",
                "ac_recovery": "read-only-pending-windows-evidence",
            },
        }

        nvidia = capability_view(payload, "nvidia_clock_offsets")
        ac_recovery = capability_view(payload, "ac_recovery")
        self.assertEqual(nvidia.control_surface, "disabled")
        self.assertIn("OEM BIOS backend NotSupport", ac_recovery.value)

    def test_capability_view_separates_maturity_surface_and_backend_candidates(self) -> None:
        fixed_mode = capability_view(
            {"features": {"fixed_oem_modes_ec": "read-only"}},
            "fixed_oem_modes_ec",
        )
        mux = capability_view(
            {"features": {"mux": "read-only-next-boot-controls-unavailable"}},
            "mux",
        )

        self.assertEqual(fixed_mode.maturity, "validated")
        self.assertEqual(fixed_mode.control_surface, "integrated")
        self.assertIn("committed EC", fixed_mode.backend)
        self.assertEqual((mux.maturity, mux.control_surface), ("validated", "integrated"))

    def test_polling_model_notifies_callbacks(self) -> None:
        model = PollingModel(ReadonlyStatusAdapter(
            lambda: {"machine": {"exact_match": False}, "backend": {"available": False}}
        ))
        seen = []
        model.connect(lambda summary: seen.append(summary.machine_ok))
        self.assertTrue(model.refresh())
        self.assertEqual(seen, [False])

    def test_polling_model_isolates_subscriber_failure(self) -> None:
        model = PollingModel(ReadonlyStatusAdapter(
            lambda: {"machine": {"exact_match": True}, "read_only": True}
        ))
        seen: list[bool] = []

        def broken_subscriber(_summary: object) -> None:
            raise RuntimeError("broken page fixture")

        model.connect(broken_subscriber)
        model.connect(lambda summary: seen.append(summary.machine_ok))

        with self.assertLogs("mechrevo_cc_gui.model", level="ERROR") as logs:
            self.assertTrue(model.refresh())

        self.assertEqual(seen, [True])
        self.assertIn("status subscriber failed", "\n".join(logs.output))
        self.assertIn("broken page fixture", "\n".join(logs.output))

    def test_subscriber_failure_does_not_drop_queued_async_refresh(self) -> None:
        entered = threading.Event()
        release = threading.Event()
        dispatched: list[object] = []

        class Provider:
            def __init__(self) -> None:
                self.calls = 0

            def get_status(self) -> dict[str, object]:
                self.calls += 1
                if self.calls == 1:
                    entered.set()
                    if not release.wait(1):
                        raise TimeoutError("test provider was not released")
                return {
                    "machine": {"exact_match": True},
                    "status_generation": self.calls,
                }

        provider = Provider()
        model = PollingModel(provider)
        seen: list[int] = []

        def broken_subscriber(_summary: object) -> None:
            raise RuntimeError("broken page fixture")

        model.connect(broken_subscriber)
        model.connect(lambda _summary: seen.append(
            int(model.payload.get("status_generation", 0))
        ))
        self.assertTrue(model.refresh_async(dispatched.append))
        self.assertTrue(entered.wait(1))
        self.assertFalse(
            model.refresh_async(dispatched.append, queue_if_busy=True)
        )
        release.set()
        for _attempt in range(100):
            if dispatched:
                break
            threading.Event().wait(0.01)
        self.assertEqual(len(dispatched), 1)

        with self.assertLogs("mechrevo_cc_gui.model", level="ERROR"):
            self.assertFalse(dispatched.pop(0)())
        for _attempt in range(100):
            if dispatched:
                break
            threading.Event().wait(0.01)
        self.assertEqual(len(dispatched), 1)
        with self.assertLogs("mechrevo_cc_gui.model", level="ERROR"):
            self.assertFalse(dispatched.pop(0)())

        self.assertEqual(provider.calls, 2)
        self.assertEqual(seen, [1, 2])

    def test_polling_model_close_waits_for_active_callback_and_is_terminal(self) -> None:
        callback_entered = threading.Event()
        callback_release = threading.Event()
        close_entered = threading.Event()
        close_returned = threading.Event()
        refresh_result: list[bool] = []
        model = PollingModel(ReadonlyStatusAdapter(
            lambda: {"machine": {"exact_match": True}, "read_only": True}
        ))

        def callback(_summary: object) -> None:
            callback_entered.set()
            callback_release.wait(1)

        def close_model() -> None:
            close_entered.set()
            model.close()
            close_returned.set()

        self.assertTrue(model.connect(callback))
        refresh_thread = threading.Thread(
            target=lambda: refresh_result.append(model.refresh())
        )
        refresh_thread.start()
        self.assertTrue(callback_entered.wait(1))
        close_thread = threading.Thread(target=close_model)
        close_thread.start()
        self.assertTrue(close_entered.wait(1))
        self.assertFalse(close_returned.wait(0.05))
        callback_release.set()
        refresh_thread.join(timeout=1)
        close_thread.join(timeout=1)

        self.assertFalse(refresh_thread.is_alive())
        self.assertFalse(close_thread.is_alive())
        self.assertEqual(refresh_result, [True])
        self.assertTrue(close_returned.is_set())
        self.assertFalse(model.connect(lambda _summary: None))
        self.assertFalse(model.refresh())

    def test_polling_model_close_during_collection_discards_sync_result(self) -> None:
        collect_entered = threading.Event()
        collect_release = threading.Event()
        result: list[bool] = []

        class BlockingProvider:
            def get_status(self) -> dict[str, object]:
                collect_entered.set()
                if not collect_release.wait(1):
                    raise TimeoutError("test provider was not released")
                return {"machine": {"exact_match": True}, "read_only": True}

        model = PollingModel(BlockingProvider())
        seen: list[bool] = []
        model.connect(lambda summary: seen.append(summary.machine_ok))
        refresh_thread = threading.Thread(target=lambda: result.append(model.refresh()))
        refresh_thread.start()
        self.assertTrue(collect_entered.wait(1))
        model.close()
        collect_release.set()
        refresh_thread.join(timeout=1)

        self.assertFalse(refresh_thread.is_alive())
        self.assertEqual(result, [False])
        self.assertEqual(seen, [])
        self.assertEqual(model.payload, {})

    def test_keyboard_readback_supersedes_concurrent_sync_refresh(self) -> None:
        collect_entered = threading.Event()
        collect_release = threading.Event()
        result: list[bool] = []

        class BlockingProvider:
            def get_status(self) -> dict[str, object]:
                collect_entered.set()
                if not collect_release.wait(1):
                    raise TimeoutError("test provider was not released")
                return {
                    "machine": {"exact_match": True},
                    "keyboard_light": {"effect": "wave"},
                    "features": {"keyboard_light_effect": "available"},
                }

        model = PollingModel(BlockingProvider())
        refresh_thread = threading.Thread(target=lambda: result.append(model.refresh()))
        refresh_thread.start()
        self.assertTrue(collect_entered.wait(1))
        self.assertTrue(model.publish_keyboard_status({"effect": "ripple"}))
        collect_release.set()
        refresh_thread.join(timeout=1)

        self.assertFalse(refresh_thread.is_alive())
        self.assertEqual(result, [False])
        self.assertEqual(model.payload["keyboard_light"]["effect"], "ripple")

    def test_async_refresh_is_nonblocking_single_flight_and_dispatched(self) -> None:
        entered = threading.Event()
        release = threading.Event()
        dispatched: list[object] = []

        class BlockingProvider:
            def get_status(self) -> dict[str, object]:
                entered.set()
                if not release.wait(1):
                    raise TimeoutError("test provider was not released")
                return {
                    "machine": {"exact_match": True},
                    "read_only": True,
                }

        model = PollingModel(BlockingProvider())
        seen: list[bool] = []
        model.connect(lambda summary: seen.append(summary.machine_ok))

        self.assertTrue(model.refresh_async(dispatched.append))
        self.assertTrue(entered.wait(1))
        self.assertTrue(model.refresh_in_flight)
        self.assertFalse(model.refresh_async(dispatched.append))
        self.assertEqual(model.payload, {})
        release.set()
        for _attempt in range(100):
            if dispatched:
                break
            threading.Event().wait(0.01)
        self.assertEqual(len(dispatched), 1)
        self.assertEqual(model.payload, {})
        self.assertTrue(model.refresh_in_flight)

        callback = dispatched.pop()
        self.assertFalse(callback())
        self.assertTrue(model.summary.machine_ok)
        self.assertEqual(seen, [True])
        self.assertFalse(model.refresh_in_flight)

    def test_async_gate_stays_closed_until_payload_publication_finishes(self) -> None:
        publish_entered = threading.Event()
        publish_release = threading.Event()
        dispatched: list[object] = []

        class Provider:
            def __init__(self) -> None:
                self.calls = 0

            def get_status(self) -> dict[str, object]:
                self.calls += 1
                return {
                    "machine": {"exact_match": True},
                    "status_generation": self.calls,
                }

        class BlockingPublishModel(PollingModel):
            raise_after_release = False

            def _publish(
                self,
                payload: Mapping[str, Any],
                *,
                expected_revision: int | None = None,
            ) -> bool:
                publish_entered.set()
                if not publish_release.wait(1):
                    raise TimeoutError("test publication was not released")
                if self.raise_after_release:
                    raise RuntimeError("test publication failed")
                return super()._publish(
                    payload, expected_revision=expected_revision
                )

        provider = Provider()
        model = BlockingPublishModel(provider)
        self.assertTrue(model.refresh_async(dispatched.append))
        deadline = time.monotonic() + 1
        while not dispatched and time.monotonic() < deadline:
            time.sleep(0.001)
        self.assertEqual(len(dispatched), 1)

        completing = threading.Thread(target=dispatched.pop(0))
        completing.start()
        self.assertTrue(publish_entered.wait(1))
        self.assertTrue(model.refresh_in_flight)
        self.assertFalse(
            model.refresh_async(dispatched.append, queue_if_busy=True)
        )
        self.assertEqual(provider.calls, 1)

        publish_release.set()
        completing.join(1)
        self.assertFalse(completing.is_alive())
        deadline = time.monotonic() + 1
        while not dispatched and time.monotonic() < deadline:
            time.sleep(0.001)
        self.assertEqual(len(dispatched), 1)
        self.assertEqual(provider.calls, 2)
        self.assertFalse(dispatched.pop(0)())
        self.assertFalse(model.refresh_in_flight)
        self.assertEqual(model.payload["status_generation"], 2)

        publish_entered.clear()
        model.raise_after_release = True
        self.assertTrue(model.refresh_async(dispatched.append))
        deadline = time.monotonic() + 1
        while not dispatched and time.monotonic() < deadline:
            time.sleep(0.001)
        self.assertEqual(len(dispatched), 1)
        with self.assertRaisesRegex(RuntimeError, "test publication failed"):
            dispatched.pop(0)()
        self.assertTrue(publish_entered.is_set())
        self.assertFalse(model.refresh_in_flight)

        # A dispatcher is allowed to invoke the callback synchronously. Its
        # False/zero return must not let the old worker clear the queued
        # refresh token that the callback has already started.
        sync_dispatch_entered = threading.Event()
        sync_dispatch_return = threading.Event()
        second_collect_entered = threading.Event()
        second_collect_release = threading.Event()

        class ReentrantProvider:
            def __init__(self) -> None:
                self.calls = 0

            def get_status(self) -> dict[str, object]:
                self.calls += 1
                if self.calls == 2:
                    second_collect_entered.set()
                    if not second_collect_release.wait(1):
                        raise TimeoutError("queued collection was not released")
                return {"status_generation": self.calls}

        def synchronous_dispatch(callback: Callable[[], bool]) -> int:
            if not sync_dispatch_entered.is_set():
                sync_dispatch_entered.set()
                if not sync_dispatch_return.wait(1):
                    raise TimeoutError("synchronous dispatcher was not released")
            return int(callback())

        reentrant_provider = ReentrantProvider()
        reentrant = PollingModel(reentrant_provider)
        self.assertTrue(reentrant.refresh_async(synchronous_dispatch))
        self.assertTrue(sync_dispatch_entered.wait(1))
        self.assertFalse(
            reentrant.refresh_async(synchronous_dispatch, queue_if_busy=True)
        )
        sync_dispatch_return.set()
        self.assertTrue(second_collect_entered.wait(1))
        time.sleep(0.025)
        self.assertTrue(reentrant.refresh_in_flight)
        self.assertFalse(reentrant.refresh_async(synchronous_dispatch))
        second_collect_release.set()
        deadline = time.monotonic() + 1
        while reentrant.refresh_in_flight and time.monotonic() < deadline:
            time.sleep(0.001)
        self.assertFalse(reentrant.refresh_in_flight)
        self.assertEqual(reentrant_provider.calls, 2)

    def test_async_refresh_does_not_publish_after_close(self) -> None:
        dispatched: list[object] = []
        model = PollingModel(ReadonlyStatusAdapter(
            lambda: {"machine": {"exact_match": True}, "read_only": True}
        ))

        self.assertTrue(model.refresh_async(dispatched.append))
        for _attempt in range(100):
            if dispatched:
                break
            threading.Event().wait(0.01)
        self.assertEqual(len(dispatched), 1)
        model.close()
        self.assertFalse(dispatched[0]())
        self.assertEqual(model.payload, {})
        self.assertFalse(model.refresh_async(dispatched.append))

    def test_async_thread_start_failure_releases_single_flight_gate(self) -> None:
        class StartFailureThread:
            def __init__(self, **_arguments: object) -> None:
                pass

            def start(self) -> None:
                raise OSError("thread fixture failed")

        dispatched: list[object] = []
        model = PollingModel(ReadonlyStatusAdapter(
            lambda: {"machine": {"exact_match": True}, "read_only": True}
        ))
        with patch.object(model_module.threading, "Thread", StartFailureThread):
            self.assertFalse(model.refresh_async(dispatched.append))

        self.assertFalse(model.refresh_in_flight)
        self.assertTrue(model.refresh_async(dispatched.append))
        for _attempt in range(100):
            if dispatched:
                break
            threading.Event().wait(0.01)
        self.assertEqual(len(dispatched), 1)
        self.assertFalse(dispatched.pop()())
        self.assertTrue(model.summary.machine_ok)

        class FatalProviderError(BaseException):
            pass

        fatal_seen = threading.Event()
        fatal_hook = threading.Event()

        class FatalProvider:
            def get_status(self) -> dict[str, object]:
                fatal_seen.set()
                raise FatalProviderError("fatal provider fixture")

        fatal_model = PollingModel(FatalProvider())
        with patch.object(
            model_module.threading,
            "excepthook",
            lambda _arguments: fatal_hook.set(),
        ):
            self.assertTrue(fatal_model.refresh_async(dispatched.append))
            self.assertTrue(fatal_seen.wait(1))
            deadline = time.monotonic() + 1
            while fatal_model.refresh_in_flight and time.monotonic() < deadline:
                time.sleep(0.001)
            self.assertTrue(fatal_hook.wait(1))
        self.assertFalse(fatal_model.refresh_in_flight)

    def test_async_dispatch_exception_clears_queued_refresh(self) -> None:
        self._assert_dispatch_failure_clears_queue(
            lambda _callback: (_ for _ in ()).throw(
                OSError("dispatcher fixture failed")
            )
        )

    def test_async_dispatch_rejection_clears_queued_refresh(self) -> None:
        self._assert_dispatch_failure_clears_queue(lambda _callback: 0)

    def _assert_dispatch_failure_clears_queue(
        self, failing_dispatcher: object
    ) -> None:
        entered = threading.Event()
        release = threading.Event()

        class Provider:
            def __init__(self) -> None:
                self.calls = 0

            def get_status(self) -> dict[str, object]:
                self.calls += 1
                if self.calls == 1:
                    entered.set()
                    if not release.wait(1):
                        raise TimeoutError("test provider was not released")
                return {"machine": {"exact_match": True}, "read_only": True}

        provider = Provider()
        model = PollingModel(provider)
        self.assertTrue(model.refresh_async(failing_dispatcher))  # type: ignore[arg-type]
        self.assertTrue(entered.wait(1))
        self.assertFalse(
            model.refresh_async(lambda _callback: 1, queue_if_busy=True)
        )
        release.set()
        deadline = time.monotonic() + 1
        while model.refresh_in_flight and time.monotonic() < deadline:
            time.sleep(0.001)
        self.assertFalse(model.refresh_in_flight)

        dispatched: list[object] = []
        self.assertTrue(model.refresh_async(dispatched.append))
        for _attempt in range(100):
            if dispatched:
                break
            threading.Event().wait(0.01)
        self.assertEqual(len(dispatched), 1)
        self.assertFalse(dispatched.pop()())
        self.assertEqual(provider.calls, 2)
        self.assertEqual(dispatched, [])

    def test_keyboard_command_readback_supersedes_stale_refresh_and_queues_fresh_one(self) -> None:
        entered = threading.Event()
        release = threading.Event()
        dispatched: list[object] = []

        class Provider:
            def __init__(self) -> None:
                self.calls = 0

            def get_status(self) -> dict[str, object]:
                self.calls += 1
                if self.calls == 1:
                    entered.set()
                    if not release.wait(1):
                        raise TimeoutError("stale refresh was not released")
                    effect = "wave"
                else:
                    effect = "ripple-refreshed"
                return {
                    "machine": {"exact_match": True},
                    "keyboard_light": {"effect": effect},
                    "features": {"keyboard_light_effect": "available"},
                }

        provider = Provider()
        model = PollingModel(provider)
        seen: list[str] = []
        model.connect(lambda _summary: seen.append(
            str(model.payload.get("keyboard_light", {}).get("effect"))
        ))
        self.assertTrue(model.refresh_async(dispatched.append))
        self.assertTrue(entered.wait(1))
        command_status = {
            "available": True,
            "connected": True,
            "writable": True,
            "hid_effect_readback": True,
            "state_authority": "software-ripple+hid-user-mode-0x88",
            "effect": "ripple",
            "idle_timer": {"implementation_state": "implemented-unvalidated"},
        }
        self.assertTrue(model.publish_keyboard_status(command_status))
        self.assertFalse(
            model.refresh_async(dispatched.append, queue_if_busy=True)
        )
        release.set()
        for _attempt in range(100):
            if dispatched:
                break
            threading.Event().wait(0.01)
        self.assertEqual(len(dispatched), 1)

        first = dispatched.pop(0)
        self.assertFalse(first())
        self.assertEqual(
            model.payload["keyboard_light"]["effect"], "ripple"
        )
        for _attempt in range(100):
            if dispatched:
                break
            threading.Event().wait(0.01)
        self.assertEqual(len(dispatched), 1)
        second = dispatched.pop(0)
        self.assertFalse(second())

        self.assertEqual(provider.calls, 2)
        self.assertEqual(
            model.payload["keyboard_light"]["effect"], "ripple-refreshed"
        )
        self.assertEqual(seen, ["ripple", "ripple-refreshed"])

    def test_keyboard_light_status_and_control_use_versioned_private_ipc(self) -> None:
        requests = []

        def transport(path: str, request: bytes, timeout: float) -> bytes:
            payload = json.loads(request)
            requests.append((path, payload, timeout))
            return json.dumps({
                "schema_version": 1,
                "id": payload["id"],
                "ok": True,
                "result": {
                    "schema_version": 1,
                    "owner": "mechrevo-control-center-keyboardd",
                    "available": True,
                    "connected": True,
                    "writable": True,
                    "state_authority": "hid-get-effect-0x88",
                    "hid_effect_readback": True,
                    "fw_version": "34.3.0.0",
                    "mode": "firmware",
                    "recovery": {
                        "pending": True,
                        "cause": "power-source-change",
                        "attempts": 2,
                        "last_error": "USB temporarily unavailable",
                    },
                    "effect": {
                        "name": "wave", "id": 3, "speed": 4,
                        "brightness": payload["params"].get("level", 25), "color": "blue", "color_id": 5,
                        "direction": "left", "direction_id": 2,
                        "reactive": False, "save": False,
                    },
                    "idle_timer": {
                        "configured_seconds": 10,
                        "enabled": True,
                        "input_monitoring": True,
                        "input_device_count": 3,
                        "sleeping": False,
                        "off_readback": "",
                        "off_readback_authority": "",
                        "state_authority": "user-daemon-monotonic-evdev-activity",
                        "input_scope": "builtin-keyboard",
                        "implementation_state": "implemented-unvalidated",
                    },
                },
            }).encode()

        client = KeyboardLightClient("/run/user/1000/test.sock", transport=transport)
        status = client.get_status()
        self.assertTrue(status["available"])
        self.assertTrue(status["connected"])
        self.assertTrue(status["writable"])
        self.assertEqual(status["brightness"], 25)
        self.assertTrue(status["recovery"]["pending"])
        self.assertEqual(status["recovery"]["cause"], "power-source-change")
        self.assertEqual(status["recovery"]["attempts"], 2)
        self.assertEqual(status["recovery"]["last_error"], "USB temporarily unavailable")
        self.assertEqual(status["speed"], 4)
        self.assertEqual(status["effect"], "wave")
        self.assertIs(status["save"], False)
        self.assertEqual(status["state_authority"], "hid-get-effect-0x88")
        self.assertTrue(status["hid_effect_readback"])
        self.assertEqual(status["idle_timer"]["configured_seconds"], 10)
        self.assertTrue(status["idle_timer"]["input_monitoring"])
        self.assertEqual(status["idle_timer"]["input_scope"], "builtin-keyboard")
        self.assertEqual(status["idle_timer"]["off_readback"], "")
        for level in (-1, 101, True, 1.5):
            with self.assertRaises(ValueError):
                client.set_brightness(level)
        self.assertEqual(client.set_brightness(100)["brightness"], 100)
        client.set_custom_ripple(
            speed=0.05,
            brightness=25,
            color=[56, 189, 248],
            colors=[[56, 189, 248], [34, 197, 94]],
            decay=0.92,
            length=12,
        )
        client.set_idle_timer(10)
        self.assertEqual(requests[0][0], "/run/user/1000/test.sock")
        self.assertEqual(requests[0][1]["method"], "Status")
        self.assertEqual(requests[1][1]["method"], "SetBrightness")
        self.assertEqual(requests[1][1]["params"], {"level": 100})
        self.assertEqual(requests[2][1]["method"], "SetCustomRipple")
        self.assertEqual(requests[2][1]["params"]["length"], 12)
        self.assertEqual(requests[3][1]["method"], "SetIdleTimer")
        self.assertEqual(requests[3][1]["params"], {"seconds": 10})
        with self.assertRaises(ValueError):
            client.set_idle_timer(11)

    def test_keyboard_light_failure_is_explicit(self) -> None:
        def fail(_path: str, _request: bytes, _timeout: float) -> bytes:
            raise OSError("backend stopped")

        client = KeyboardLightClient(transport=fail)
        status = client.get_status()
        self.assertFalse(status["available"])
        self.assertIn("backend stopped", status["reason"])
        self.assertEqual(dict(keyboard_light_rows({"keyboard_light": status}))["Device"],
                         "Not connected")
        with self.assertRaises(KeyboardLightError) as unknown:
            client.set_brightness(25)
        self.assertEqual(unknown.exception.code, "transport-failed")
        self.assertTrue(unknown.exception.outcome_unknown)

        def reject(_path: str, request: bytes, _timeout: float) -> bytes:
            request_data = json.loads(request)
            return json.dumps({
                "schema_version": 1,
                "id": request_data["id"],
                "ok": False,
                "error": {
                    "code": "invalid-params",
                    "message": "fixture command rejected",
                    "outcome_unknown": False,
                },
            }).encode()

        with self.assertRaises(KeyboardLightError) as rejected:
            KeyboardLightClient(transport=reject).set_brightness(25)
        self.assertEqual(rejected.exception.code, "invalid-params")
        self.assertFalse(rejected.exception.outcome_unknown)

        def unknown_reject(
            _path: str, request: bytes, _timeout: float
        ) -> bytes:
            request_data = json.loads(request)
            return json.dumps({
                "schema_version": 1,
                "id": request_data["id"],
                "ok": False,
                "error": {
                    "code": "hardware-operation-failed",
                    "message": "fixture rollback failed",
                    "outcome_unknown": True,
                },
            }).encode()

        with self.assertRaises(KeyboardLightError) as rollback_failure:
            KeyboardLightClient(transport=unknown_reject).set_brightness(25)
        self.assertEqual(
            rollback_failure.exception.code,
            "hardware-operation-failed",
        )
        self.assertTrue(rollback_failure.exception.outcome_unknown)

        def untyped_reject(
            _path: str, request: bytes, _timeout: float
        ) -> bytes:
            request_data = json.loads(request)
            return json.dumps({
                "schema_version": 1,
                "id": request_data["id"],
                "ok": False,
                "error": {
                    "code": "legacy-error",
                    "message": "fixture omitted outcome",
                },
            }).encode()

        with self.assertRaises(KeyboardLightError) as untyped:
            KeyboardLightClient(transport=untyped_reject).set_brightness(25)
        self.assertEqual(untyped.exception.code, "invalid-response")
        self.assertTrue(untyped.exception.outcome_unknown)

        class SocketFixture:
            def __init__(self, failure_at: str) -> None:
                self.failure_at = failure_at

            def __enter__(self) -> SocketFixture:
                return self

            def __exit__(self, *_arguments: object) -> None:
                return None

            def settimeout(self, _timeout: float) -> None:
                if self.failure_at == "configure":
                    raise OSError("configure fixture failed")
                return None

            def connect(self, _path: str) -> None:
                if self.failure_at == "connect":
                    raise ConnectionRefusedError("connect fixture failed")

            def sendall(self, _request: bytes) -> None:
                if self.failure_at == "send":
                    raise BrokenPipeError("send fixture failed")

            def shutdown(self, _direction: int) -> None:
                return None

            def recv(self, _size: int) -> bytes:
                raise TimeoutError("receive fixture failed")

        for failure_at, unknown_outcome in (
            ("socket", False),
            ("configure", False),
            ("connect", False),
            ("send", True),
            ("receive", True),
        ):
            def socket_factory(*_arguments: object) -> SocketFixture:
                if failure_at == "socket":
                    raise OSError("socket fixture failed")
                return SocketFixture(failure_at)

            with (
                self.subTest(failure_at=failure_at),
                patch.object(
                    keyboard_light_module.socket,
                    "socket",
                    side_effect=socket_factory,
                ),
                self.assertRaises(KeyboardLightError) as phase_error,
            ):
                KeyboardLightClient().set_brightness(25)
            self.assertIs(
                phase_error.exception.outcome_unknown,
                unknown_outcome,
            )

    def test_keyboard_client_rejects_result_schema_and_owner_mismatch(self) -> None:
        def response_with(**result_overrides: object) -> Any:
            def transport(_path: str, request: bytes, _timeout: float) -> bytes:
                request_data = json.loads(request)
                result = {
                    "schema_version": 1,
                    "owner": "mechrevo-control-center-keyboardd",
                    "available": False,
                    "connected": False,
                    "writable": False,
                }
                result.update(result_overrides)
                return json.dumps({
                    "schema_version": 1,
                    "id": request_data["id"],
                    "ok": True,
                    "result": result,
                }).encode()

            return transport

        wrong_schema = KeyboardLightClient(
            transport=response_with(schema_version=2)
        ).get_status()
        wrong_owner = KeyboardLightClient(
            transport=response_with(owner="another-daemon")
        ).get_status()

        self.assertFalse(wrong_schema["available"])
        self.assertIn("result schema version mismatch", wrong_schema["reason"])
        self.assertFalse(wrong_owner["available"])
        self.assertIn("result owner does not match", wrong_owner["reason"])

    def test_keyboard_command_requires_complete_authoritative_confirmation(self) -> None:
        result: dict[str, object] = {
            "schema_version": 1,
            "owner": "mechrevo-control-center-keyboardd",
            "available": True,
            "connected": True,
            "writable": True,
            "hid_effect_readback": True,
            "state_authority": "hid-get-effect-0x88",
            "mode": "firmware",
        }

        def transport(_path: str, request: bytes, _timeout: float) -> bytes:
            request_data = json.loads(request)
            return json.dumps({
                "schema_version": 1,
                "id": request_data["id"],
                "ok": True,
                "result": result,
            }).encode()

        client = KeyboardLightClient(transport=transport)
        with self.assertRaisesRegex(
            KeyboardLightError, "lacks complete authoritative read-back"
        ) as error:
            client.set_brightness(25)
        self.assertEqual(error.exception.code, "unconfirmed-command")
        self.assertTrue(error.exception.outcome_unknown)

        result["effect"] = {
            "name": "wave", "id": 3, "speed": 11,
            "brightness": 25, "color": "blue", "color_id": 5,
            "direction": "left", "direction_id": 2,
            "reactive": False, "save": False,
        }
        with self.assertRaisesRegex(
            KeyboardLightError, "lacks complete authoritative read-back"
        ) as error:
            client.set_brightness(25)
        self.assertEqual(error.exception.code, "unconfirmed-command")
        self.assertTrue(error.exception.outcome_unknown)

        def wrong_id(_path: str, _request: bytes, _timeout: float) -> bytes:
            return json.dumps({
                "schema_version": 1,
                "id": "another-request",
                "ok": False,
                "error": {
                    "code": "invalid-params",
                    "message": "unbound fixture response",
                },
            }).encode()

        with self.assertRaises(KeyboardLightError) as mismatch:
            KeyboardLightClient(transport=wrong_id).set_brightness(25)
        self.assertEqual(mismatch.exception.code, "response-id-mismatch")
        self.assertTrue(mismatch.exception.outcome_unknown)

    def test_composite_provider_keeps_primary_status_and_external_status(self) -> None:
        provider = CompositeStatusAdapter(
            ReadonlyStatusAdapter(lambda: {"machine": {"exact_match": True}}),
            ReadonlyStatusAdapter(lambda: {
                "available": True, "connected": False, "writable": False,
            }),
        )
        status = provider.get_status()
        self.assertTrue(status["machine"]["exact_match"])
        self.assertTrue(status["keyboard_light"]["available"])
        self.assertEqual(
            status["features"]["keyboard_light_effect"],
            "blocked-user-keyboard-hid-readback-unavailable",
        )

    def test_composite_provider_keeps_primary_when_keyboard_provider_fails(self) -> None:
        class BrokenKeyboardProvider:
            def get_status(self) -> dict[str, object]:
                raise RuntimeError("keyboard fixture failed")

        provider = CompositeStatusAdapter(
            ReadonlyStatusAdapter(lambda: {
                "machine": {"exact_match": True},
                "backend": {"available": True},
                "features": {"fixed_oem_modes_ec": "read-only"},
            }),
            BrokenKeyboardProvider(),
        )

        status = provider.get_status()

        self.assertTrue(status["machine"]["exact_match"])
        self.assertTrue(status["backend"]["available"])
        self.assertEqual(status["features"]["fixed_oem_modes_ec"], "read-only")
        self.assertFalse(status["keyboard_light"]["available"])
        self.assertIn("keyboard fixture failed", status["keyboard_light"]["reason"])

    def test_composite_provider_keeps_keyboard_when_primary_provider_fails(self) -> None:
        class BrokenPrimaryProvider:
            def get_status(self) -> dict[str, object]:
                raise RuntimeError("primary fixture failed")

        provider = CompositeStatusAdapter(
            BrokenPrimaryProvider(),
            ReadonlyStatusAdapter(lambda: {
                "available": True,
                "connected": True,
                "writable": True,
                "hid_effect_readback": True,
                "state_authority": "hid-get-effect-0x88",
            }),
        )

        status = provider.get_status()

        self.assertFalse(status["machine"]["exact_match"])
        self.assertFalse(status["backend"]["available"])
        self.assertEqual(
            status["status_error"]["code"], "gui-primary-status-failed"
        )
        self.assertTrue(status["keyboard_light"]["available"])
        self.assertEqual(status["features"]["keyboard_light"], "available")

    def test_custom_ripple_readback_remains_authoritative(self) -> None:
        provider = CompositeStatusAdapter(
            ReadonlyStatusAdapter(lambda: {"machine": {"exact_match": True}}),
            ReadonlyStatusAdapter(lambda: {
                "available": True,
                "connected": True,
                "writable": True,
                "hid_effect_readback": True,
                "state_authority": "software-ripple+hid-user-mode-0x88",
                "mode": "custom",
                "effect": "ripple",
                "brightness": 25,
                "idle_timer": {
                    "configured_seconds": 0,
                    "implementation_state": "implemented-unvalidated",
                    "input_monitoring": True,
                    "input_device_count": 2,
                    "sleeping": False,
                },
            }),
        )

        status = provider.get_status()

        self.assertEqual(status["features"]["keyboard_light"], "available")
        self.assertEqual(status["features"]["keyboard_light_effect"], "available")
        self.assertEqual(
            status["features"]["lighting_idle_timer"],
            "implemented-user-daemon-keyboard-only-10-second-validation-pending",
        )
        idle = capability_view(status, "lighting_idle_timer")
        self.assertIn("input monitor active", idle.value)
        self.assertIn("10-second-validation-pending", idle.status)

    def test_custom_ripple_sleeping_off_marker_remains_authoritative(self) -> None:
        provider = CompositeStatusAdapter(
            ReadonlyStatusAdapter(lambda: {"machine": {"exact_match": True}}),
            ReadonlyStatusAdapter(lambda: {
                "available": True,
                "connected": True,
                "writable": True,
                "hid_effect_readback": True,
                "state_authority": "hid-get-effect-0x88-off-marker",
                "mode": "custom",
                "effect": "ripple",
                "brightness": 33,
                "idle_timer": {
                    "configured_seconds": 10,
                    "implementation_state": "implemented-unvalidated",
                    "input_monitoring": True,
                    "input_device_count": 4,
                    "sleeping": True,
                    "restore_mode": "custom",
                    "off_readback": "33 f0 21 00 00 00",
                    "off_readback_authority": "hid-get-effect-0x88-off-marker",
                },
            }),
        )

        status = provider.get_status()

        self.assertEqual(status["features"]["keyboard_light"], "available")
        idle = capability_view(status, "lighting_idle_timer")
        self.assertIn("sleeping", idle.value)


if __name__ == "__main__":
    unittest.main()
