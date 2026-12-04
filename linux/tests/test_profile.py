from __future__ import annotations

import copy
import sys
import unittest
from pathlib import Path

LINUX_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LINUX_ROOT / "userspace"))

from mechrevo_cc.backend import (
    API_VERSION as BACKEND_API_VERSION,
    CustomProfile,
    FanBoostRequest,
    FixedProfileRequest,
    InputKeyRequest,
    LogoRequest,
    Snapshot,
    SUPPORT_EXPLICIT_LEASE_END,
    SUPPORT_FULL_FAN_TABLE_VERIFY,
    SUPPORT_INPUT_KEY_STATE,
    SUPPORT_INPUT_KEY_WRITE,
    lease_restore_view,
    native_profile,
    snapshot_dict,
)
from mechrevo_cc.profile import (
    API_VERSION as PROFILE_SCHEMA_VERSION,
    FLAG_CTGP_CONTROL_ENABLED,
    ProfileError,
    custom_wire_plan,
    default_fan_wire_plan,
    fan_boost_wire_plan,
    fixed_profile_ec_wire_plan,
    lid_logo_wire_plan,
    load_profile,
    validate_profile,
)

EXAMPLE = LINUX_ROOT / "examples" / "custom-runtime-default.json"
class ProfileTests(unittest.TestCase):
    def setUp(self) -> None:
        self.raw = load_profile(EXAMPLE)

    def test_runtime_default_validates(self) -> None:
        profile = validate_profile(self.raw)
        self.assertEqual(profile.cpu_spl_w, 75)
        self.assertEqual(profile.cpu_sppt_w, 85)
        self.assertEqual(profile.cpu_fppt_w, 85)
        self.assertEqual(profile.gpu_ctgp_target_w, 115)
        self.assertTrue(profile.flags & FLAG_CTGP_CONTROL_ENABLED)
        self.assertEqual(profile.cpu_duty[-1], 100)

    def test_custom_plan_matches_recovered_wire_layout(self) -> None:
        plan = custom_wire_plan(validate_profile(self.raw))
        self.assertEqual(len(plan), 114)
        self.assertEqual(
            [(write.offset, write.value, write.operation, write.mask)
             for write in plan[:3]],
            [
                (0x743, 0x04, "set-bits", 0x04),
                (0x743, 0x01, "set-bits", 0x01),
                (0x743, 0x02, "set-bits", 0x02),
            ],
        )
        self.assertEqual(plan[3].offset, 0x727)
        self.assertEqual(plan[3].value, 0x40)
        self.assertEqual(plan[3].field, "CustomerModeLightOn: custom status")
        self.assertEqual(plan[3].operation, "set-bits")
        self.assertEqual(plan[3].mask, 0x40)
        self.assertNotIn(0x706, [write.offset for write in plan])
        offsets = [write.offset for write in plan]
        self.assertNotIn(0xF10, offsets)
        self.assertNotIn(0xF40, offsets)
        self.assertIn(0xF0F, offsets)
        self.assertIn(0xF3F, offsets)

        fan_offsets = offsets[7:101]
        self.assertEqual(fan_offsets[:16], list(range(0xF00, 0xF10)))
        self.assertEqual(fan_offsets[16:31], list(range(0xF11, 0xF20)))
        self.assertEqual(fan_offsets[31:47], list(range(0xF20, 0xF30)))
        self.assertEqual(fan_offsets[47:63], list(range(0xF30, 0xF40)))
        self.assertEqual(fan_offsets[63:78], list(range(0xF41, 0xF50)))
        self.assertEqual(fan_offsets[78:94], list(range(0xF50, 0xF60)))

        by_field = {write.field: write for write in plan}
        self.assertEqual(by_field["cpu SPL W"].value, 75)
        self.assertEqual(by_field["cpu sPPT W"].value, 85)
        self.assertEqual(by_field["cpu fPPT W"].value, 85)
        self.assertEqual(by_field["GPU cTGP target - 65 W"].value, 50)
        self.assertEqual(
            by_field["Configurable TGP function control"].value, 0x04
        )
        self.assertEqual(
            by_field["Configurable TGP function control"].mask, 0x04
        )
        self.assertLess(
            plan.index(by_field["Configurable TGP function control"]),
            plan.index(by_field["GPU cTGP target - 65 W"]),
        )
        self.assertEqual(by_field["Dynamic Boost processing target"].value, 0)
        self.assertEqual(by_field["Dynamic Boost maximum W"].value, 0)
        self.assertEqual(by_field["fan.cpu.up_tail"].value, 0xFF)
        self.assertEqual(by_field["fan.gpu.up_tail"].value, 0xFF)
        self.assertEqual(by_field["fan.cpu.duty[10]*2"].value, 200)

    def test_power_relationship_is_enforced(self) -> None:
        raw = copy.deepcopy(self.raw)
        raw["cpu"]["spl_w"] = 90
        with self.assertRaisesRegex(ProfileError, "spl_w <= sppt_w"):
            validate_profile(raw)

    def test_unknown_fields_are_rejected(self) -> None:
        raw = copy.deepcopy(self.raw)
        raw["gpu"]["raw_ec_offset"] = 0x743
        with self.assertRaisesRegex(ProfileError, "unknown keys"):
            validate_profile(raw)

    def test_ctgp_control_is_explicit_and_required(self) -> None:
        raw = copy.deepcopy(self.raw)
        del raw["gpu"]["ctgp_control_enabled"]
        with self.assertRaisesRegex(ProfileError, "missing keys"):
            validate_profile(raw)

    def test_sparse_or_reordered_curve_is_rejected(self) -> None:
        raw = copy.deepcopy(self.raw)
        raw["fan"]["cpu"][3]["id"] = 4
        with self.assertRaisesRegex(ProfileError, "expected 3"):
            validate_profile(raw)

    def test_nonmonotonic_duty_is_rejected(self) -> None:
        raw = copy.deepcopy(self.raw)
        raw["fan"]["gpu"][8]["duty_percent"] = 20
        with self.assertRaisesRegex(ProfileError, "must be nondecreasing"):
            validate_profile(raw)

    def test_repeated_active_temperature_is_rejected(self) -> None:
        raw = copy.deepcopy(self.raw)
        raw["fan"]["gpu"][2]["up_c"] = raw["fan"]["gpu"][1]["up_c"]
        with self.assertRaisesRegex(ProfileError, "strictly increasing"):
            validate_profile(raw)

    def test_empty_firmware_fan_sentinel_is_rejected(self) -> None:
        raw = copy.deepcopy(self.raw)
        raw["fan"]["cpu"][1]["up_c"] = 0
        raw["fan"]["cpu"][2]["up_c"] = 0
        with self.assertRaisesRegex(ProfileError, "strictly increasing|cannot both"):
            validate_profile(raw)

    def test_noncanonical_up_tail_is_rejected(self) -> None:
        raw = copy.deepcopy(self.raw)
        raw["fan"]["cpu"][15]["up_c"] = 254
        with self.assertRaisesRegex(ProfileError, "point 15 up_c must be 255"):
            validate_profile(raw)

    def test_userspace_abi_layout(self) -> None:
        # These constants are also asserted by the kernel UAPI compilation test.
        self.assertEqual(CustomProfile.api_version.offset, 0)
        self.assertEqual(CustomProfile.cpu_up.offset, 18)
        self.assertEqual(CustomProfile.gpu_duty.offset, 98)
        self.assertEqual(__import__("ctypes").sizeof(CustomProfile), 116)
        self.assertEqual(Snapshot.gpu_ctgp_target_w.offset, 22)
        self.assertEqual(Snapshot.battery_health_raw.offset, 44)
        self.assertEqual(Snapshot.usb_charger_enabled.offset, 47)
        self.assertEqual(Snapshot.fan_mode_raw.offset, 48)
        self.assertEqual(Snapshot.custom_status_raw.offset, 50)
        self.assertEqual(Snapshot.custom_mode_ec_raw.offset, 52)
        self.assertEqual(Snapshot.custom_aml_enabled.offset, 53)
        self.assertEqual(Snapshot.win_key_locked.offset, 56)
        self.assertEqual(Snapshot.fn_key_enabled.offset, 57)
        self.assertEqual(Snapshot.copilot_key_locked.offset, 58)
        self.assertEqual(__import__("ctypes").sizeof(Snapshot), 60)
        self.assertEqual(__import__("ctypes").sizeof(FixedProfileRequest), 8)
        self.assertEqual(__import__("ctypes").sizeof(FanBoostRequest), 8)
        self.assertEqual(__import__("ctypes").sizeof(LogoRequest), 12)
        self.assertEqual(InputKeyRequest.selector.offset, 4)
        self.assertEqual(InputKeyRequest.value.offset, 5)
        self.assertEqual(__import__("ctypes").sizeof(InputKeyRequest), 8)
        self.assertEqual(SUPPORT_EXPLICIT_LEASE_END, 1 << 13)
        self.assertEqual(SUPPORT_FULL_FAN_TABLE_VERIFY, 1 << 14)
        self.assertEqual(SUPPORT_INPUT_KEY_STATE, 1 << 17)
        self.assertEqual(SUPPORT_INPUT_KEY_WRITE, 1 << 18)
        self.assertEqual(BACKEND_API_VERSION, 9)
        self.assertEqual(PROFILE_SCHEMA_VERSION, 2)

        native = native_profile(validate_profile(self.raw))
        self.assertEqual(native.cpu_up[1], 48)
        self.assertEqual(native.cpu_duty[10], 100)

    def test_persistent_setting_snapshot_decode(self) -> None:
        snapshot = Snapshot(
            battery_health_raw=0xA5,
            battery_health_mode=2,
            ac_recovery_enabled=1,
            usb_charger_enabled=0,
            fan_mode_raw=0x20,
            custom_command_raw=0x08,
            custom_status_raw=0x00,
            win_key_locked=1,
            fn_key_enabled=1,
            copilot_key_locked=0,
        )
        decoded = snapshot_dict(snapshot)
        self.assertEqual(decoded["battery_health_raw_hex"], "0xa5")
        self.assertEqual(decoded["battery_health_mode_name"], "healthy")
        self.assertIs(decoded["ac_recovery_enabled"], True)
        self.assertIs(decoded["usb_charger_enabled"], False)
        self.assertEqual(decoded["fan_mode_raw_hex"], "0x20")
        self.assertEqual(decoded["custom_command_raw_hex"], "0x08")
        self.assertEqual(decoded["custom_status_raw_hex"], "0x00")
        self.assertIs(decoded["win_key_locked"], True)
        self.assertIs(decoded["fn_key_enabled"], True)
        self.assertIs(decoded["copilot_key_locked"], False)

    def test_lease_restore_view_ignores_only_volatile_and_fan_bit5(self) -> None:
        first = snapshot_dict(Snapshot(
            mode=1,
            fan_mode_raw=0x20,
            custom_command_raw=0x08,
            custom_status_raw=0,
            candidate_cpu_temp_c=80,
            candidate_fan1_rpm=2000,
        ))
        second = snapshot_dict(Snapshot(
            mode=1,
            fan_mode_raw=0x00,
            custom_command_raw=0x00,
            custom_status_raw=0,
            candidate_cpu_temp_c=95,
            candidate_fan1_rpm=3000,
        ))
        self.assertEqual(lease_restore_view(first), lease_restore_view(second))
        second["fan_boost"] = 1
        second["fan_mode_raw"] = 0x40
        self.assertNotEqual(lease_restore_view(first), lease_restore_view(second))

    def test_lease_restore_view_includes_custom_gate_state(self) -> None:
        first = snapshot_dict(Snapshot(
            custom_mode_ec_raw=0x40,
            custom_aml_enabled=0,
        ))
        second = dict(first)
        second["custom_mode_ec_raw"] = 0x41
        self.assertNotEqual(lease_restore_view(first), lease_restore_view(second))

    def test_fixed_profile_plans_use_verified_mode_mapping(self) -> None:
        expected = {
            "office": (0xA0, 0),
            "balanced": (0x00, 50),
            "turbo": (0x10, 50),
        }
        for mode, (fan_mode, ctgp_delta) in expected.items():
            with self.subTest(mode=mode):
                plan = fixed_profile_ec_wire_plan(mode)
                self.assertEqual(len(plan), 105)
                self.assertEqual(plan[0].offset, 0x751)
                self.assertEqual(plan[0].value, fan_mode)
                self.assertEqual(plan[1].offset, 0x727)
                self.assertEqual(plan[1].operation, "clear-bits")
                self.assertEqual(plan[1].mask, 0x40)
                by_field = {write.field: write for write in plan}
                self.assertEqual(by_field["clear CPU SPL software override"].value, 0)
                self.assertEqual(by_field["clear CPU sPPT software override"].value, 0)
                self.assertEqual(by_field["clear CPU fPPT software override"].value, 0)
                self.assertEqual(
                    by_field["GPU cTGP target - 65 W"].value, ctgp_delta
                )
                self.assertNotIn(0x786, [write.offset for write in plan])
                self.assertNotIn(0x745, [write.offset for write in plan])
                self.assertNotIn(0x746, [write.offset for write in plan])

    def test_fixed_mode_commands_do_not_copy_physical_key_bit5(self) -> None:
        observed = {"office": 0xA0, "balanced": 0x20, "turbo": 0x30}
        expected_commands = {"office": 0xA0, "balanced": 0x00, "turbo": 0x10}
        for mode, raw in observed.items():
            with self.subTest(mode=mode):
                command = fixed_profile_ec_wire_plan(mode)[0].value
                self.assertEqual(command, expected_commands[mode])
                self.assertEqual(command & 0x90, raw & 0x90)

    def test_fan_boost_encoding_for_every_mode(self) -> None:
        expected_on = {
            "office": 0xE0,
            "balanced": 0x40,
            "turbo": 0x50,
            "custom": 0x40,
        }
        expected_off = {
            "office": 0xA0,
            "balanced": 0x00,
            "turbo": 0x10,
            "custom": 0x00,
        }
        for mode in expected_on:
            with self.subTest(mode=mode):
                on = fan_boost_wire_plan(True, mode)
                off = fan_boost_wire_plan(False, mode)
                self.assertEqual(on[0].value, expected_on[mode])
                self.assertEqual(off[0].value, expected_off[mode])
                custom_bit = 0x80 if mode == "custom" else 0
                self.assertEqual(on[1].value, custom_bit)
                self.assertEqual(off[1].value, custom_bit)

    def test_default_fan_restore_is_fan_only_and_runtime_identical(self) -> None:
        plans = {
            mode: default_fan_wire_plan(mode)
            for mode in ("office", "balanced", "turbo", "custom")
        }
        self.assertEqual(len({tuple(plan) for plan in plans.values()}), 1)
        plan = plans["custom"]
        self.assertEqual(len(plan), 97)
        self.assertEqual(plan[0].offset, 0x7C6)
        self.assertEqual(plan[-2].offset, 0x7C5)
        self.assertEqual(plan[-1].offset, 0x7C6)
        offsets = {write.offset for write in plan}
        self.assertNotIn(0x751, offsets)
        self.assertNotIn(0x726, offsets)
        self.assertNotIn(0x783, offsets)
        self.assertNotIn(0x744, offsets)

    def test_default_fan_plan_matches_same_machine_runtime_curve(self) -> None:
        writes = {
            write.offset: write.value
            for write in default_fan_wire_plan("balanced")
        }
        cpu_up = (48, 52, 56, 60, 64, 68, 72, 76, 80, 85,
                  255, 255, 255, 255, 255, 255)
        cpu_down = (46, 50, 54, 58, 62, 66, 70, 74, 78, 82,
                    255, 255, 255, 255, 255)
        gpu_up = (46, 50, 54, 58, 62, 66, 70, 74, 78, 81,
                  255, 255, 255, 255, 255, 255)
        gpu_down = (44, 48, 52, 56, 60, 64, 68, 72, 76, 80,
                    255, 255, 255, 255, 255)
        duty = (0, 30, 35, 40, 50, 55, 60, 70,
                80, 90, 100, 100, 100, 100, 100, 100)
        self.assertEqual(tuple(writes[0xF00 + i] for i in range(16)), cpu_up)
        self.assertEqual(tuple(writes[0xF11 + i] for i in range(15)), cpu_down)
        self.assertEqual(tuple(writes[0xF20 + i] for i in range(16)),
                         tuple(value * 2 for value in duty))
        self.assertEqual(tuple(writes[0xF30 + i] for i in range(16)), gpu_up)
        self.assertEqual(tuple(writes[0xF41 + i] for i in range(15)), gpu_down)
        self.assertEqual(tuple(writes[0xF50 + i] for i in range(16)),
                         tuple(value * 2 for value in duty))

    def test_logo_single_matches_oem_quantization(self) -> None:
        plan = lid_logo_wire_plan(
            enabled=True, effect="single", brightness=4, rgb=(0, 255, 255)
        )
        by_offset = {write.offset: write for write in plan}
        self.assertEqual(by_offset[0x769].value, 0)
        self.assertEqual(by_offset[0x76A].value, 50)
        self.assertEqual(by_offset[0x76B].value, 50)
        self.assertEqual(by_offset[0x7AB].value, 0x80)
        self.assertEqual(plan[-1].offset, 0x78C)
        self.assertEqual(plan[-1].value, 0x10)

    def test_logo_effects_mask_shared_fields(self) -> None:
        breathing = lid_logo_wire_plan(
            enabled=True, effect="breathing", breathing_color="cyan"
        )
        color = next(write for write in breathing if write.offset == 0x7C5)
        self.assertEqual((color.mask, color.value), (0x07, 7))
        mix = lid_logo_wire_plan(enabled=True, effect="mix")
        mode = next(write for write in mix if write.offset == 0x767)
        self.assertEqual((mode.mask, mode.value), (0x80, 0x80))

    def test_logo_rejects_quantized_black(self) -> None:
        with self.assertRaisesRegex(ProfileError, "all-black"):
            lid_logo_wire_plan(
                enabled=True, effect="single", rgb=(1, 1, 1)
            )


if __name__ == "__main__":
    unittest.main()
