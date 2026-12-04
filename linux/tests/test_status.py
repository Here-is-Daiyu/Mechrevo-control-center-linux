from __future__ import annotations

import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch


USERSPACE = Path(__file__).resolve().parents[1] / "userspace"
sys.path.insert(0, str(USERSPACE))

from mechrevo_cc.status import (  # noqa: E402
    PHYSICAL_KEY_OBSERVED_MAPPING,
    _thermal_status,
    backend_status,
    feature_matrix,
    standard_linux_status,
)
from mechrevo_cc import status as status_module  # noqa: E402


class StatusTests(unittest.TestCase):
    def test_package_power_uses_measured_energy_and_elapsed_time(self) -> None:
        start = (20_000_000, 10.0)
        self.assertEqual(status_module._package_power(start, (25_000_000, 10.25)), 20)
        self.assertIsNone(status_module._package_power(start, (10, 11.0)))
        self.assertIsNone(status_module._package_power(start, (20_000_001, 10.001)))
        self.assertIsNone(status_module._package_power(None, start))

    def test_misc_parent_reads_follow_rebind_and_do_not_reuse_missing_lease(self) -> None:
        # Build real sysfs-shaped symlinks, without opening a hardware backend.
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            root = Path(directory)
            parent_link = root / "sys/class/misc/mechrevo-canglong16x/device"
            parent_link.parent.mkdir(parents=True)
            paths = ("LEASE_STATE_PATH", "SCREEN_FLIP_STATE_PATH",
                     "SCREEN_FLIP_LAST_PAYLOAD_PATH", "SCREEN_FLIP_CANDIDATE_B0_COUNT_PATH")
            for name in paths:
                stack.enter_context(patch.object(
                    status_module, name, root / getattr(status_module, name).relative_to("/"),
                ))
            for bus, lease in (("acpi", "idle"), ("platform", "rollback-pending")):
                parent = root / "sys/bus" / bus / "devices/INOU0000:00"
                parent.mkdir(parents=True)
                (parent / "lease_state").write_text(lease)
                (parent / "screen_flip_hotkey_state").write_text("disabled")
                (parent / "screen_flip_last_payload").write_text("0xb0")
                (parent / "screen_flip_candidate_b0_count").write_text("6")
                parent_link.symlink_to(parent, target_is_directory=True)
                self.assertEqual(status_module._read(status_module.LEASE_STATE_PATH), lease)
                self.assertEqual(status_module._read(status_module.SCREEN_FLIP_STATE_PATH), "disabled")
                self.assertEqual(status_module._read(status_module.SCREEN_FLIP_LAST_PAYLOAD_PATH), "0xb0")
                self.assertEqual(status_module._read_int(status_module.SCREEN_FLIP_CANDIDATE_B0_COUNT_PATH), 6)
                parent_link.unlink()
                self.assertIsNone(status_module._read(status_module.LEASE_STATE_PATH))

    def test_machine_driver_binding_follows_platform_node_or_legacy_acpi(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            acpi = root / "acpi/INOU0000:00"
            platform = root / "platform/INOU0000:00"
            driver = root / "drivers/mechrevo-canglong16x"
            dmi = root / "dmi"
            for path in (acpi, platform, driver, dmi):
                path.mkdir(parents=True)
            for name, value in status_module.EXPECTED_DMI.items():
                (dmi / name).write_text(value)
            (acpi / "status").write_text("11")
            (acpi / "physical_node").symlink_to(platform, target_is_directory=True)
            with patch.object(status_module, "INOU_ROOT", acpi), \
                    patch.object(status_module, "DMI_ROOT", dmi):
                self.assertFalse(status_module.machine_status()["acpi"]["driver_bound"])
                for owner in (platform, acpi):
                    (owner / "driver").symlink_to(driver, target_is_directory=True)
                    result = status_module.machine_status()
                    self.assertTrue(result["exact_match"])
                    self.assertEqual(result["acpi"], {
                        "inou_present": True, "status": "11",
                        "driver_bound": True, "driver": "mechrevo-canglong16x",
                    })
                    (owner / "driver").unlink()
                    self.assertFalse(status_module.machine_status()["acpi"]["driver_bound"])

    def test_physical_key_mapping_uses_corrected_observed_colors(self) -> None:
        self.assertEqual(
            PHYSICAL_KEY_OBSERVED_MAPPING,
            {
                "office": {
                    "raw": "0xa0",
                    "normalized": "0x80",
                    "key_light": "green",
                    "power_profile": "power-saver",
                },
                "balanced": {
                    "raw": "0x20",
                    "normalized": "0x00",
                    "key_light": "blue",
                    "power_profile": "balanced",
                },
                "turbo": {
                    "raw": "0x30",
                    "normalized": "0x10",
                    "key_light": "red",
                    "power_profile": "performance",
                },
            },
        )

    def test_thermal_status_selects_cpu_and_gpu_hwmon_fallbacks(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cpu = root / "hwmon0"
            cpu.mkdir()
            (cpu / "name").write_text("k10temp\n", encoding="utf-8")
            (cpu / "temp1_input").write_text("64250\n", encoding="utf-8")
            (cpu / "temp1_label").write_text("Tctl\n", encoding="utf-8")
            (cpu / "temp3_input").write_text("59000\n", encoding="utf-8")
            (cpu / "temp3_label").write_text("Tccd1\n", encoding="utf-8")

            gpu = root / "hwmon1"
            gpu.mkdir()
            (gpu / "name").write_text("amdgpu\n", encoding="utf-8")
            (gpu / "temp1_input").write_text("61000\n", encoding="utf-8")
            (gpu / "temp1_label").write_text("edge\n", encoding="utf-8")

            with patch("mechrevo_cc.status.HWMON_ROOT", root):
                result = _thermal_status({"available": False, "gpus": []})

        self.assertTrue(result["available"])
        self.assertEqual(result["cpu"]["temperature_c"], 64.25)
        self.assertEqual(result["cpu"]["source"], "hwmon:k10temp:Tctl")
        self.assertEqual(result["gpu"]["temperature_c"], 61.0)
        self.assertEqual(result["gpu"]["source"], "hwmon:amdgpu:edge")

    def test_thermal_status_prefers_nvidia_over_hwmon_gpu(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            gpu = root / "hwmon0"
            gpu.mkdir()
            (gpu / "name").write_text("amdgpu\n", encoding="utf-8")
            (gpu / "temp1_input").write_text("61000\n", encoding="utf-8")
            with patch("mechrevo_cc.status.HWMON_ROOT", root):
                result = _thermal_status({
                    "available": True,
                    "gpus": [{
                        "available": True,
                        "chip": "nvidia",
                        "label": "NVIDIA test GPU",
                        "temperature_c": 55.0,
                        "source": "nvidia-smi",
                    }],
                })

        self.assertEqual(result["gpu"]["temperature_c"], 55.0)
        self.assertEqual(result["gpu"]["source"], "nvidia-smi")

    def test_unapplied_dgpu_mux_does_not_poll_nvidia_or_its_hwmon(self) -> None:
        topology = {"cards": [{"vendor": "0x1002", "boot_vga": "1",
                                "connectors": [{"name": "card1-eDP-2", "status": "connected"}]}]}
        runtime = {"available": True, "gpus": [{"state": "active"}]}
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            root = Path(directory)
            hwmon = root / "hwmon0"
            hwmon.mkdir()
            (hwmon / "name").write_text("nvidia\n")
            (hwmon / "temp1_input").write_text("61000\n")
            for key, value in (
                ("HWMON_ROOT", root),
                ("drm_topology", lambda: topology),
                ("nvidia_runtime_pm_status", lambda: runtime),
                ("collect_display_color_status", dict),
                ("_standard_devices", dict),
                ("_battery", dict),
            ):
                stack.enter_context(patch.object(status_module, key, value))
            with patch.object(status_module, "_run", return_value={}) as run:
                status = standard_linux_status(firmware_mode="dgpu")
                self.assertEqual([call.args[0][0] for call in run.call_args_list], ["powerprofilesctl"])
                self.assertEqual(status["thermal"]["sensors"], [])
                self.assertEqual(status["nvidia_runtime_pm"]["gpus"][0]["state"], "active")
                self.assertTrue(status["nvidia_target_temperature_support"]["skipped"])

    def test_backend_status_includes_sysfs_lease_state(self) -> None:
        class FakeBackend:
            def __enter__(self):
                return self

            def __exit__(self, *_arguments: object) -> None:
                return None

            def snapshot(self):
                return object()

            def igpu_eco_state(self):
                return object()

        with tempfile.TemporaryDirectory() as directory:
            device = Path(directory) / "device"
            lease = Path(directory) / "lease_state"
            screen_flip = Path(directory) / "screen_flip_hotkey_state"
            screen_payload = Path(directory) / "screen_flip_last_payload"
            screen_b0_count = Path(directory) / "screen_flip_candidate_b0_count"
            device.touch()
            lease.write_text("rollback-pending\n", encoding="utf-8")
            screen_flip.write_text("disabled\n", encoding="utf-8")
            screen_payload.write_text("0xb0\n", encoding="utf-8")
            screen_b0_count.write_text("6\n", encoding="utf-8")
            with patch("mechrevo_cc.status.DEVICE_PATH", str(device)), \
                    patch("mechrevo_cc.status.LEASE_STATE_PATH", lease), \
                    patch("mechrevo_cc.status.SCREEN_FLIP_STATE_PATH", screen_flip), \
                    patch("mechrevo_cc.status.SCREEN_FLIP_LAST_PAYLOAD_PATH", screen_payload), \
                    patch("mechrevo_cc.status.SCREEN_FLIP_CANDIDATE_B0_COUNT_PATH", screen_b0_count), \
                    patch("mechrevo_cc.status.Backend", return_value=FakeBackend()), \
                    patch("mechrevo_cc.status.snapshot_dict", return_value={}), \
                    patch("mechrevo_cc.status.igpu_eco_state_dict", return_value={}):
                result = backend_status()
        self.assertEqual(result["lease_state"], "rollback-pending")
        self.assertEqual(result["screen_flip_hotkey"], "disabled")
        self.assertEqual(result["screen_flip_last_payload"], "0xb0")
        self.assertEqual(result["screen_flip_candidate_b0_count"], 6)

    def test_daily_power_matrix_requires_daily_gate_and_per_feature_read_support(self):
        for daily_gate in (0, 1 << 19):
            for power_gate in (0, 1 << 21):
                for read_flags in (0, 1 << 10, 1 << 11, (1 << 10) | (1 << 11)):
                    result = feature_matrix({'exact_match': True}, {
                        'available': True, 'snapshot': {'supported': daily_gate | power_gate | read_flags}}, {}, {})
                    for key, read_bit in (('shutdown_usb', 1 << 11), ('ac_recovery', 1 << 10)):
                        self.assertEqual(result[key].startswith('daily-commit-kernel-ready'),
                                         bool(daily_gate and power_gate and read_flags & read_bit))
        result = feature_matrix({'exact_match': True}, {'available': True, 'snapshot': {
            'supported': (1 << 19) | (1 << 20)}}, {}, {})
        self.assertEqual(result['fixed_oem_modes_ec'], 'daily-commit-kernel-ready-query-settings-service')
        self.assertEqual(result['fan_boost'], 'daily-commit-kernel-ready-query-settings-service')

    def test_feature_matrix_reports_precise_persistent_write_blockers(self) -> None:
        machine = {"exact_match": True}
        backend = {
            "available": True,
            "snapshot": {"writes_enabled": False},
            "igpu_eco": {"available": True},
            "screen_flip_hotkey": "disabled",
        }
        firmware = {
            "available": True,
            "mux": {"known_value": True, "mode": "dgpu"},
        }
        standard = {
            "nvidia_target_temperature_support": {
                "available": True,
                "stdout": "Min : N/A\nMax : N/A",
            },
            "devices": {
                "wifi": {"available": True},
                "bluetooth": {"available": True},
                "camera": {"available": True},
                "touchpad": {"available": True},
                "keyboard": {"available": True},
                "uinput": {"available": True},
            },
            "display_color": {
                "backend": {"available": True},
                "device": {"matches_oem_panel": True},
                "active_profile_readback": True,
                "active_oem_profile": None,
            },
        }

        result = feature_matrix(machine, backend, firmware, standard)

        self.assertEqual(
            result["software_performance_profile"],
            "available-via-standard-linux-interfaces",
        )
        self.assertEqual(
            result["battery_three_modes"],
            "read-only-write-blocked-unknown-threshold-transaction",
        )
        self.assertEqual(
            result["shutdown_usb"],
            "read-only-accepted-ec-protocol-daily-control-gated",
        )
        self.assertEqual(
            result["ac_recovery"],
            "read-only-oem-bios-backend-not-support-accepted-ec-fallback-daily-control-gated",
        )
        self.assertEqual(
            result["fixed_oem_modes_nvidia_tail"],
            "unavailable-driver-confirmed-no-target-temperature-endpoint",
        )
        self.assertEqual(
            result["display_color_calibration"],
            "read-only-colord-device-ready-oem-profile-association-pending",
        )
        self.assertEqual(
            result["nvidia_clock_offsets"],
            "nvml-core-shared-pstate-verified-memory-write-pending",
        )
        self.assertEqual(
            result["turbo_gpu_oc"],
            "userspace-oem-p0-fixed-0-or-150-blocked-all-levels-deferred-xorg-coolbits",
        )
        self.assertEqual(
            result["mux"],
            "read-only-next-boot-controls-unavailable",
        )
        self.assertEqual(result["igpu_eco_read"], "unavailable")
        self.assertEqual(result["igpu_eco_write"], "unavailable-or-oem-unsupported")
        self.assertEqual(result["igpu_eco_write_gate"], "closed")
        self.assertEqual(
            result["input_touchpad_hotkey"],
            "unavailable-partial-oem-evidence-no-authoritative-readback",
        )
        self.assertEqual(
            result["input_windows_key_lock"],
            "standard-linux-keyboard-detected-oem-trigger-recovered-"
            "linux-transaction-validated-on-target-machine",
        )
        self.assertEqual(
            result["system_wifi_radio"],
            "standard-linux-device-detected-session-policy-permissions-not-collected",
        )
        self.assertEqual(
            result["system_bluetooth_radio"],
            "standard-linux-device-detected-session-policy-permissions-not-collected",
        )
        self.assertEqual(
            result["system_webcam"],
            "standard-linux-v4l2-detected",
        )
        self.assertEqual(
            result["input_touchpad"],
            "gnome-session-touchpad-policy-oem-actuator-unresolved",
        )
        self.assertEqual(
            result["system_function_key_osd"],
            "session-fn-win-notifications-available-no-standalone-overlay",
        )
        self.assertEqual(
            result["input_keyboard_remapping"],
            "standard-linux-uinput-detected-integration-pending",
        )
        self.assertEqual(
            result["input_screen_rotation_hotkey"],
            "blocked-shared-wmi-owner-conflict-production-handler-"
            "intentionally-disabled-oem-performance-key-preserved",
        )

        active_screen_flip = feature_matrix(
            machine,
            {**backend, "screen_flip_hotkey": "active"},
            firmware,
            standard,
        )
        self.assertEqual(
            active_screen_flip["input_screen_rotation_hotkey"],
            "blocked-unsafe-shared-wmi-owner-active-suppresses-oem-"
            "performance-key-disable-required",
        )

        supported_backend = {
            "available": True,
            "snapshot": {
                "writes_enabled": True,
                "supported": (1 << 8) | (1 << 15) | (1 << 17) | (1 << 18),
                "win_key_locked": True,
                "fn_key_enabled": True,
                "copilot_key_locked": False,
            },
            "igpu_eco": {
                "available": True, "supported": True, "support_raw": 0x55,
            },
        }
        supported = feature_matrix(machine, supported_backend, firmware, standard)
        self.assertEqual(supported["igpu_eco_read"], "available")
        self.assertEqual(
            supported["igpu_eco_write"],
            "blocked-mux-hybrid-prerequisite-not-verified",
        )
        self.assertEqual(supported["igpu_eco_write_gate"], "closed")
        self.assertEqual(
            supported["input_windows_key_lock"],
            "firmware-state-readable-locked-experimental-lease-validated",
        )
        self.assertEqual(
            supported["input_fn_key_lock"],
            "firmware-state-readable-enabled-experimental-lease-validated",
        )
        self.assertEqual(
            supported["input_copilot_key_lock"],
            "temporarily-considered-software-feature-firmware-state-readable-"
            "unlocked-linux-physical-effect-not-observed-experimental-lease-"
            "firmware-transaction-validated",
        )
        hybrid_firmware = {
            "available": True,
            "mux": {"known_value": True, "mode": "hybrid"},
        }
        hybrid = feature_matrix(
            machine, supported_backend, hybrid_firmware, standard
        )
        self.assertEqual(hybrid["igpu_eco_write"], "supported-write-gated")
        self.assertEqual(hybrid["igpu_eco_write_gate"], "closed")

        test_backend = {
            **supported_backend,
            "snapshot": {**supported_backend["snapshot"], "writes_enabled": False},
            "igpu_eco": {**supported_backend["igpu_eco"], "write_gate_open": True},
        }
        test_window = feature_matrix(machine, test_backend, hybrid_firmware, standard)
        self.assertEqual(test_window["igpu_eco_write"], "experimental-lease-unvalidated")
        self.assertEqual(test_window["igpu_eco_write_gate"], "open")

        gated_backend = {
            **supported_backend,
            "snapshot": {
                "writes_enabled": False,
                "supported": (1 << 8),
            },
        }
        gated = feature_matrix(machine, gated_backend, hybrid_firmware, standard)
        self.assertEqual(gated["igpu_eco_read"], "available")
        self.assertEqual(gated["igpu_eco_write"], "supported-write-gated")
        self.assertEqual(gated["igpu_eco_write_gate"], "closed")

        input_gated = feature_matrix(
            machine,
            {
                **supported_backend,
                "snapshot": {
                    **supported_backend["snapshot"],
                    "writes_enabled": False,
                },
            },
            firmware,
            standard,
        )
        self.assertEqual(
            input_gated["input_windows_key_lock"],
            "firmware-state-readable-locked-implemented-write-gated-validated",
        )
        self.assertEqual(
            input_gated["input_fn_key_lock"],
            "firmware-state-readable-enabled-implemented-write-gated-validated",
        )

        with_sync = feature_matrix(
            machine,
            backend,
            firmware,
            standard,
            {
                "enabled": True,
                "running": True,
                "baseline_established": True,
                "last_error": None,
            },
        )
        self.assertEqual(
            with_sync["software_performance_profile"],
            "available-integrated-physical-key-sync-active",
        )

        initializing_sync = feature_matrix(
            machine,
            backend,
            firmware,
            standard,
            {
                "enabled": True,
                "running": True,
                "baseline_established": False,
                "last_error": None,
            },
        )
        self.assertEqual(
            initializing_sync["software_performance_profile"],
            "available-integrated-physical-key-sync-initializing-no-write",
        )


if __name__ == "__main__":
    unittest.main()
