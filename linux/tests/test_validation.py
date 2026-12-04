from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path


USERSPACE = Path(__file__).resolve().parents[1] / "userspace"
sys.path.insert(0, str(USERSPACE))

from mechrevo_cc.backend import (  # noqa: E402
    SUPPORT_CUSTOM_CPU,
    SUPPORT_CUSTOM_GPU_EC,
    SUPPORT_EXPLICIT_LEASE_END,
    SUPPORT_FAN_TABLE,
    SUPPORT_FULL_FAN_TABLE_VERIFY,
    SUPPORT_INPUT_KEY_STATE,
    SUPPORT_INPUT_KEY_WRITE,
)
from mechrevo_cc.profile import load_profile, validate_profile  # noqa: E402
from mechrevo_cc.validation import (  # noqa: E402
    custom_active_mismatches,
    custom_cpu_power_command_state,
    custom_runtime_blockers,
    custom_validation_preflight,
    default_fan_active_mismatches,
    fan_boost_active_mismatches,
    fixed_mode_active_mismatches,
    fixed_mode_runtime_blockers,
    fixed_mode_validation_preflight,
    input_key_runtime_blockers,
    input_key_validation_preflight,
    logo_active_mismatches,
)

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/custom-runtime-default.json"
CUSTOM_PROFILE = validate_profile(load_profile(EXAMPLE))
CUSTOM_SUPPORT = (
    SUPPORT_EXPLICIT_LEASE_END | SUPPORT_CUSTOM_CPU |
    SUPPORT_CUSTOM_GPU_EC | SUPPORT_FAN_TABLE |
    SUPPORT_FULL_FAN_TABLE_VERIFY
)


def create_hwmon(root: Path, directory: str, name: str,
                 temperatures: list[int]) -> None:
    hwmon = root / directory
    hwmon.mkdir(parents=True)
    (hwmon / "name").write_text(name, encoding="utf-8")
    for index, value in enumerate(temperatures, start=1):
        (hwmon / f"temp{index}_input").write_text(
            str(value * 1000), encoding="utf-8"
        )


def create_ac(root: Path, online: bool) -> None:
    supply = root / "AC0"
    supply.mkdir(parents=True)
    (supply / "type").write_text("Mains\n", encoding="utf-8")
    (supply / "online").write_text("1\n" if online else "0\n", encoding="utf-8")


def snapshot() -> dict[str, object]:
    return {
        "writes_enabled": True,
        "supported": CUSTOM_SUPPORT,
        "project_id": 0x1A,
        "mode_name": "balanced",
        "fan_mode_raw": 0x20,
        "custom_mode": 0,
        "candidate_cpu_temp_c": 85,
        "candidate_gpu_temp_c": 55,
    }


class ValidationTests(unittest.TestCase):
    def roots(self, directory: str) -> tuple[Path, Path, Path]:
        base = Path(directory)
        proc = base / "proc"
        hwmon = base / "hwmon"
        power = base / "power"
        proc.mkdir()
        hwmon.mkdir()
        power.mkdir()
        return proc, hwmon, power

    def test_ready_uses_standard_temperature_and_ac(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            proc, hwmon, power = self.roots(directory)
            create_hwmon(hwmon, "hwmon0", "k10temp", [72, 74])
            create_hwmon(hwmon, "hwmon1", "amdgpu", [60])
            create_ac(power, True)
            result = fixed_mode_validation_preflight(
                snapshot(), proc_root=proc, hwmon_root=hwmon,
                power_root=power, load_average=(1.0, 1.0, 1.0), cpu_count=32,
                lease_state="idle",
            )
        self.assertTrue(result["ready"])
        self.assertEqual(result["standard_temperatures"]["cpu_max_c"], 74.0)
        self.assertEqual(
            result["candidate_oem_temperatures_c"]["cpu"], 85
        )

    def test_blocks_hot_cpu_missing_ac_and_running_sync(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            proc, hwmon, power = self.roots(directory)
            create_hwmon(hwmon, "hwmon0", "k10temp", [82])
            create_ac(power, False)
            process = proc / "321"
            process.mkdir()
            (process / "cmdline").write_bytes(
                b"python3\0mechrevo-power-profile-sync\0"
            )
            result = fixed_mode_validation_preflight(
                snapshot(), proc_root=proc, hwmon_root=hwmon,
                power_root=power, load_average=(1.0, 1.0, 1.0), cpu_count=32,
                lease_state="idle",
            )
        self.assertFalse(result["ready"])
        joined = "\n".join(result["blockers"])
        self.assertIn("AC mains", joined)
        self.assertIn("82.0 C", joined)
        self.assertIn("synchronizer is running", joined)

    def test_blocks_closed_gate_and_ambiguous_mode(self) -> None:
        value = snapshot()
        value.update({
            "writes_enabled": False,
            "supported": 0,
            "fan_mode_raw": 0x90,
        })
        with tempfile.TemporaryDirectory() as directory:
            proc, hwmon, power = self.roots(directory)
            create_hwmon(hwmon, "hwmon0", "k10temp", [70])
            create_ac(power, True)
            result = fixed_mode_validation_preflight(
                value, proc_root=proc, hwmon_root=hwmon,
                power_root=power, load_average=(1.0, 1.0, 1.0), cpu_count=32,
                lease_state="rollback-pending",
            )
        joined = "\n".join(result["blockers"])
        self.assertIn("write gate is closed", joined)
        self.assertIn("synchronous lease-end", joined)
        self.assertIn("ambiguous", joined)
        self.assertIn("rollback-pending", joined)

    def test_input_key_preflight_requires_named_v9_contract(self) -> None:
        value = {
            "writes_enabled": True,
            "supported": (
                SUPPORT_EXPLICIT_LEASE_END |
                SUPPORT_INPUT_KEY_STATE |
                SUPPORT_INPUT_KEY_WRITE
            ),
            "project_id": 0x1A,
            "win_key_locked": False,
        }
        with tempfile.TemporaryDirectory() as directory:
            proc, hwmon, power = self.roots(directory)
            create_hwmon(hwmon, "hwmon0", "k10temp", [70])
            create_ac(power, True)
            result = input_key_validation_preflight(
                value,
                field="win_key_locked",
                expected_current=False,
                lease_state="idle",
                proc_root=proc,
                hwmon_root=hwmon,
                power_root=power,
                load_average=(1.0, 1.0, 1.0),
                cpu_count=32,
            )
        self.assertTrue(result["ready"])
        self.assertEqual(result["current"], False)
        self.assertTrue(result["ac_online"])

        value["supported"] = SUPPORT_EXPLICIT_LEASE_END
        value["win_key_locked"] = True
        with tempfile.TemporaryDirectory() as directory:
            proc, hwmon, power = self.roots(directory)
            create_hwmon(hwmon, "hwmon0", "k10temp", [70])
            create_ac(power, True)
            result = input_key_validation_preflight(
                value,
                field="win_key_locked",
                expected_current=False,
                lease_state="idle",
                proc_root=proc,
                hwmon_root=hwmon,
                power_root=power,
                load_average=(1.0, 1.0, 1.0),
                cpu_count=32,
            )
        joined = "\n".join(result["blockers"])
        self.assertIn("named input key state read-back", joined)
        self.assertIn("named input key write transaction", joined)
        self.assertIn("expected False", joined)

    def test_input_key_preflight_reuses_platform_environment_guards(self) \
            -> None:
        value = snapshot()
        value.update({
            "supported": (
                CUSTOM_SUPPORT | SUPPORT_INPUT_KEY_STATE |
                SUPPORT_INPUT_KEY_WRITE
            ),
            "win_key_locked": False,
            "candidate_cpu_temp_c": 100,
        })
        with tempfile.TemporaryDirectory() as directory:
            proc, hwmon, power = self.roots(directory)
            create_hwmon(hwmon, "hwmon0", "k10temp", [82])
            create_ac(power, False)
            result = input_key_validation_preflight(
                value,
                field="win_key_locked",
                expected_current=False,
                lease_state="idle",
                proc_root=proc,
                hwmon_root=hwmon,
                power_root=power,
                load_average=(20.0, 1.0, 1.0),
                cpu_count=32,
            )
        joined = "\n".join(result["blockers"])
        self.assertIn("AC mains", joined)
        self.assertIn("82.0 C", joined)
        self.assertIn("load per CPU", joined)
        self.assertIn("candidate OEM CPU temperature 100 C", joined)

    def test_input_key_runtime_monitor_changes_only_named_target(self) -> None:
        before = {
            "mode_name": "balanced",
            "fan_boost": 0,
            "win_key_locked": False,
            "fn_key_enabled": False,
            "copilot_key_locked": False,
        }
        active = {**before, "win_key_locked": True}
        with tempfile.TemporaryDirectory() as directory:
            _proc, hwmon, power = self.roots(directory)
            create_hwmon(hwmon, "hwmon0", "k10temp", [70])
            create_ac(power, True)
            blockers, details = input_key_runtime_blockers(
                "win_key_locked", True, before, active,
                hwmon_root=hwmon, power_root=power,
            )
            self.assertEqual(blockers, [])
            self.assertEqual(details["active_mismatches"], {})

            active["fn_key_enabled"] = True
            blockers, details = input_key_runtime_blockers(
                "win_key_locked", True, before, active,
                hwmon_root=hwmon, power_root=power,
            )
        self.assertTrue(blockers)
        self.assertIn("fn_key_enabled", details["active_mismatches"])

    def test_input_key_runtime_reuses_platform_environment_abort(self) -> None:
        before = {
            "win_key_locked": False,
            "fn_key_enabled": False,
            "copilot_key_locked": False,
        }
        active = {
            **before,
            "win_key_locked": True,
            "candidate_cpu_temp_c": 100,
        }
        with tempfile.TemporaryDirectory() as directory:
            _proc, hwmon, power = self.roots(directory)
            create_hwmon(hwmon, "hwmon0", "k10temp", [91])
            create_ac(power, False)
            blockers, details = input_key_runtime_blockers(
                "win_key_locked", True, before, active,
                hwmon_root=hwmon, power_root=power,
            )
        joined = "\n".join(blockers)
        self.assertIn("went offline", joined)
        self.assertIn("91.0 C", joined)
        self.assertIn("candidate OEM CPU temperature 100 C", joined)
        self.assertEqual(details["active_mismatches"], {})

    def test_fixed_mode_active_state_contract(self) -> None:
        before = {
            "fan_boost": 0,
            "gpu_ctgp_control_enabled": 0,
        }
        active = {
            "mode_name": "office",
            "fan_boost": 0,
            "custom_mode": 0,
            "ram_fan_active": 1,
            "fan_respective": 0,
            "fan_switch_enabled": 0,
            "fan_switch_ms": 0,
            "cpu_spl_w": 0,
            "cpu_sppt_w": 0,
            "cpu_fppt_w": 0,
            "gpu_ctgp_control_enabled": 0,
            "gpu_ctgp_target_w": 65,
        }
        self.assertEqual(
            fixed_mode_active_mismatches("office", before, active), {}
        )
        active["gpu_ctgp_target_w"] = 115
        self.assertIn(
            "gpu_ctgp_target_w",
            fixed_mode_active_mismatches("office", before, active),
        )
        active["gpu_ctgp_target_w"] = 65
        active["gpu_ctgp_control_enabled"] = 1
        self.assertIn(
            "gpu_ctgp_control_enabled",
            fixed_mode_active_mismatches("office", before, active),
        )

    def test_runtime_monitor_aborts_on_heat_or_ac_loss(self) -> None:
        before = {"fan_boost": 0, "gpu_ctgp_control_enabled": 0}
        active = {
            "mode_name": "balanced",
            "fan_boost": 0,
            "custom_mode": 0,
            "ram_fan_active": 1,
            "fan_respective": 0,
            "fan_switch_enabled": 0,
            "fan_switch_ms": 0,
            "cpu_spl_w": 0,
            "cpu_sppt_w": 0,
            "cpu_fppt_w": 0,
            "gpu_ctgp_control_enabled": 0,
            "gpu_ctgp_target_w": 115,
            "candidate_cpu_temp_c": 101,
            "candidate_gpu_temp_c": 60,
        }
        with tempfile.TemporaryDirectory() as directory:
            proc, hwmon, power = self.roots(directory)
            del proc
            create_hwmon(hwmon, "hwmon0", "k10temp", [91])
            create_ac(power, False)
            blockers, details = fixed_mode_runtime_blockers(
                "balanced", before, active,
                hwmon_root=hwmon, power_root=power,
            )
        joined = "\n".join(blockers)
        self.assertIn("went offline", joined)
        self.assertIn("91.0 C", joined)
        self.assertIn("101 C", joined)
        self.assertFalse(details["ac_online"])

    def test_specialized_active_state_contracts(self) -> None:
        before = {
            "mode_name": "balanced",
            "fan_boost": 0,
            "custom_mode": 0,
            "custom_command_raw": 0,
        }
        boost = {**before, "fan_boost": 1}
        self.assertEqual(
            fan_boost_active_mismatches(True, before, boost), {}
        )
        fan = {**before, "ram_fan_active": 1, "fan_respective": 0}
        self.assertEqual(default_fan_active_mismatches(before, fan), {})

        logo_before = {**before}
        active = {
            **before,
            "logo_effectively_on": True,
            "logo_effect_name": "single",
            "logo_brightness": 4,
            "logo_red_raw": 0,
            "logo_green_raw": 50,
            "logo_blue_raw": 50,
            "logo_breathing_color": 0,
        }
        expected = {
            "enabled": True,
            "effect": "single",
            "brightness": 4,
            "red_raw": 0,
            "green_raw": 50,
            "blue_raw": 50,
            "breathing_color": 0,
        }
        self.assertEqual(
            logo_active_mismatches(expected, logo_before, active), {}
        )

    def test_specialized_active_state_rejects_unrelated_stable_drift(
        self,
    ) -> None:
        before = {
            "mode_name": "balanced",
            "fan_boost": 0,
            "custom_mode": 0,
            "custom_command_raw": 0,
            "battery_health_raw": 9,
        }

        boost = {**before, "fan_boost": 1, "battery_health_raw": 10}
        self.assertIn(
            "battery_health_raw",
            fan_boost_active_mismatches(True, before, boost),
        )

        fan = {
            **before,
            "ram_fan_active": 1,
            "fan_respective": 0,
            "battery_health_raw": 10,
        }
        self.assertIn(
            "battery_health_raw",
            default_fan_active_mismatches(before, fan),
        )

        logo_active = {
            **before,
            "battery_health_raw": 10,
            "logo_effectively_on": True,
            "logo_effect_name": "single",
            "logo_brightness": 4,
            "logo_red_raw": 0,
            "logo_green_raw": 50,
            "logo_blue_raw": 50,
            "logo_breathing_color": 0,
        }
        logo_expected = {
            "enabled": True,
            "effect": "single",
            "brightness": 4,
            "red_raw": 0,
            "green_raw": 50,
            "blue_raw": 50,
            "breathing_color": 0,
        }
        self.assertIn(
            "battery_health_raw",
            logo_active_mismatches(logo_expected, before, logo_active),
        )

    def test_custom_preflight_requires_complete_kernel_contract(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            proc, hwmon, power = self.roots(directory)
            create_hwmon(hwmon, "hwmon0", "k10temp", [70])
            create_hwmon(hwmon, "hwmon1", "amdgpu", [55])
            create_ac(power, True)
            result = custom_validation_preflight(
                snapshot(), CUSTOM_PROFILE, proc_root=proc,
                hwmon_root=hwmon, power_root=power,
                load_average=(1.0, 1.0, 1.0), cpu_count=32,
                lease_state="idle",
            )
        self.assertTrue(result["ready"])
        self.assertTrue(
            result["profile_contract"]["gpu_ctgp_control_enabled"]
        )
        self.assertEqual(result["profile_contract"]["cpu_spl_w"], 75)

    def test_custom_preflight_blocks_old_module_and_wrong_source_mode(self) -> None:
        value = snapshot()
        value["supported"] = SUPPORT_EXPLICIT_LEASE_END
        value["mode_name"] = "office"
        with tempfile.TemporaryDirectory() as directory:
            proc, hwmon, power = self.roots(directory)
            create_hwmon(hwmon, "hwmon0", "k10temp", [70])
            create_ac(power, True)
            result = custom_validation_preflight(
                value, CUSTOM_PROFILE, proc_root=proc, hwmon_root=hwmon,
                power_root=power, load_average=(1.0, 1.0, 1.0),
                cpu_count=32, lease_state="idle",
            )
        joined = "\n".join(result["blockers"])
        self.assertIn("Custom CPU controls", joined)
        self.assertIn("full fan-table verification", joined)
        self.assertIn("requires 'balanced'", joined)

    def test_custom_active_state_contract(self) -> None:
        before = {"fan_boost": 0}
        active = {
            "mode_name": "custom",
            "fan_boost": 0,
            "custom_mode": 1,
            "ram_fan_active": 1,
            "fan_respective": 0,
            "fan_switch_enabled": 0,
            "fan_switch_ms": 0,
            "cpu_spl_w": 75,
            "cpu_sppt_w": 85,
            "cpu_fppt_w": 85,
            "cpu_tcc_enabled": 0,
            "cpu_tcc_c": 0,
            "gpu_ctgp_control_enabled": 1,
            "gpu_ctgp_target_w": 115,
            "gpu_dynamic_boost_control_enabled": 1,
            "gpu_dynamic_boost_enabled": 0,
            "gpu_dynamic_boost_w": 0,
        }
        self.assertEqual(
            custom_active_mismatches(CUSTOM_PROFILE, before, active), {}
        )
        active["cpu_tcc_c"] = 87
        self.assertEqual(custom_active_mismatches(CUSTOM_PROFILE, before, active), {})
        active["cpu_tcc_enabled"] = 1
        self.assertIn("cpu_tcc_enabled", custom_active_mismatches(CUSTOM_PROFILE, before, active))
        active["gpu_ctgp_control_enabled"] = 0
        self.assertIn(
            "gpu_ctgp_control_enabled",
            custom_active_mismatches(CUSTOM_PROFILE, before, active),
        )

    def test_custom_active_state_accepts_consumed_cpu_command_group(self) -> None:
        before = {"fan_boost": 0}
        active = {
            "mode_name": "custom",
            "fan_boost": 0,
            "custom_mode": 1,
            "ram_fan_active": 1,
            "fan_respective": 0,
            "fan_switch_enabled": 0,
            "fan_switch_ms": 0,
            "cpu_spl_w": 0,
            "cpu_sppt_w": 0,
            "cpu_fppt_w": 0,
            "cpu_tcc_enabled": 0,
            "cpu_tcc_c": 0,
            "gpu_ctgp_control_enabled": 1,
            "gpu_ctgp_target_w": 115,
            "gpu_dynamic_boost_control_enabled": 1,
            "gpu_dynamic_boost_enabled": 0,
            "gpu_dynamic_boost_w": 0,
        }
        self.assertEqual(
            custom_cpu_power_command_state(CUSTOM_PROFILE, active),
            "consumed",
        )
        self.assertEqual(
            custom_active_mismatches(CUSTOM_PROFILE, before, active), {}
        )
        active.update({
            "candidate_cpu_temp_c": 70,
            "candidate_gpu_temp_c": 55,
        })
        with tempfile.TemporaryDirectory() as directory:
            _proc, hwmon, power = self.roots(directory)
            create_hwmon(hwmon, "hwmon0", "k10temp", [70])
            create_ac(power, True)
            blockers, details = custom_runtime_blockers(
                CUSTOM_PROFILE, before, active,
                hwmon_root=hwmon, power_root=power,
            )
        self.assertEqual(blockers, [])
        self.assertEqual(details["cpu_power_command_state"], "consumed")
        self.assertFalse(details["cpu_power_effect_corroborated"])

        active["cpu_sppt_w"] = 85
        self.assertEqual(
            custom_cpu_power_command_state(CUSTOM_PROFILE, active),
            "invalid",
        )
        self.assertIn(
            "cpu_spl_w",
            custom_active_mismatches(CUSTOM_PROFILE, before, active),
        )

    def test_custom_runtime_monitor_aborts_on_drift(self) -> None:
        before = {"fan_boost": 0}
        active = {
            "mode_name": "custom",
            "fan_boost": 0,
            "custom_mode": 1,
            "ram_fan_active": 1,
            "fan_respective": 0,
            "fan_switch_enabled": 0,
            "fan_switch_ms": 0,
            "cpu_spl_w": 74,
            "cpu_sppt_w": 85,
            "cpu_fppt_w": 85,
            "cpu_tcc_enabled": 0,
            "cpu_tcc_c": 0,
            "gpu_ctgp_control_enabled": 1,
            "gpu_ctgp_target_w": 115,
            "gpu_dynamic_boost_control_enabled": 1,
            "gpu_dynamic_boost_enabled": 0,
            "gpu_dynamic_boost_w": 0,
            "candidate_cpu_temp_c": 70,
            "candidate_gpu_temp_c": 55,
        }
        with tempfile.TemporaryDirectory() as directory:
            _proc, hwmon, power = self.roots(directory)
            create_hwmon(hwmon, "hwmon0", "k10temp", [70])
            create_ac(power, True)
            blockers, details = custom_runtime_blockers(
                CUSTOM_PROFILE, before, active,
                hwmon_root=hwmon, power_root=power,
            )
        self.assertIn("active Custom state mismatch", "\n".join(blockers))
        self.assertIn("cpu_spl_w", details["active_mismatches"])
        self.assertEqual(details["cpu_power_command_state"], "invalid")
        self.assertFalse(details["cpu_power_effect_corroborated"])


if __name__ == "__main__":
    unittest.main()
