from __future__ import annotations

import sys
import unittest
from pathlib import Path


USERSPACE = Path(__file__).resolve().parents[1] / "userspace"
sys.path.insert(0, str(USERSPACE))

from mechrevo_cc.capabilities import (  # noqa: E402
    CAPABILITY_DEFINITIONS,
    CONTROL_SURFACES,
    MATURITY_STATES,
    capability_catalog,
    capability_metadata,
)
from mechrevo_cc.readonly_contract import OPERATIONS  # noqa: E402
from mechrevo_cc.status import feature_matrix  # noqa: E402


class CapabilityCatalogTests(unittest.TestCase):
    def test_session_controls_are_software_integrated_without_root_broker_writer(self):
        for key in ("system_wifi_radio", "system_bluetooth_radio", "system_function_key_osd"):
            metadata = capability_metadata(key)
            self.assertEqual((metadata["maturity"], metadata["control_surface"]),
                             ("validation-pending", "integrated"))
            self.assertIsNone(metadata["broker_operation"])

    def test_catalog_covers_every_runtime_feature(self) -> None:
        runtime = feature_matrix(
            {"exact_match": False},
            {"available": False},
            {"available": False},
            {},
        )

        self.assertEqual(set(CAPABILITY_DEFINITIONS), set(runtime))

    def test_catalog_uses_only_declared_states_and_serializes_candidates(self) -> None:
        catalog = capability_catalog()

        self.assertEqual(catalog["schema_version"], 1)
        preview = catalog["optional_short_previews"]
        self.assertFalse(preview["default_enabled"])
        self.assertFalse(preview["native_end_to_end_validated"])
        self.assertEqual(set(preview["operations"]), {"logo", "win-lock", "fn-mode",
            "fixed-mode", "fan-boost", "default-fan", "custom-variant"})
        operations = {
            item["operation"]: item["features"]
            for item in catalog["next_broker_operations"]
        }
        daily = catalog["optional_daily_controls"]
        self.assertEqual(set(daily["operations"]), {"fixed-mode", "fan-boost", "win-lock", "fn-mode", "logo", "shutdown-usb", "ac-recovery", "logo-on-lock",
                                                   "profile-follow", "custom-profile-map", "webcam"})
        self.assertEqual(daily["lifecycle"], "commit-until-next-change")
        self.assertFalse(daily["startup_replay"] or daily["default_enabled"])
        self.assertEqual(daily["required_support_bits"]["fixed-mode"], [19, 20])
        self.assertEqual(daily["required_support_bits"]["logo"], [19])
        self.assertEqual(daily["required_support_bits"]["shutdown-usb"], [19, 21])
        self.assertNotIn("set-fixed-mode", operations)
        self.assertNotIn("set-fan-boost", operations)
        self.assertNotIn("set-mux", operations)
        self.assertNotIn("set-keyboard-light", operations)
        self.assertLessEqual(set(operations), set(OPERATIONS))
        for metadata in catalog["features"].values():
            self.assertIn(metadata["maturity"], MATURITY_STATES)
            self.assertIn(metadata["control_surface"], CONTROL_SURFACES)
            self.assertIsInstance(metadata["lower_level_candidates"], tuple)
            for candidate in metadata["lower_level_candidates"]:
                self.assertIn(candidate["state"], ("evidence-required", "software-integration-pending"))

    def test_validated_integration_and_lower_level_candidates_are_separate(self) -> None:
        keyboard = capability_metadata("keyboard_light_effect")
        fixed_mode = capability_metadata("fixed_oem_modes_ec")
        mux = capability_metadata("mux")

        self.assertEqual(
            (keyboard["maturity"], keyboard["control_surface"]),
            ("validated", "integrated"),
        )
        self.assertEqual(
            (fixed_mode["maturity"], fixed_mode["control_surface"]),
            ("validated", "integrated"),
        )
        self.assertEqual((mux["maturity"], mux["control_surface"], mux["broker_operation"]),
                         ("validated", "integrated", None))

        logo_speed = capability_metadata("lid_logo_speed")
        self.assertEqual(
            (logo_speed["maturity"], logo_speed["control_surface"]),
            ("blocked", "status-only"),
        )
        self.assertIsNone(logo_speed["broker_operation"])
        for writes_enabled in (False, True):
            runtime = feature_matrix(
                {"exact_match": True},
                {"available": True, "snapshot": {"writes_enabled": writes_enabled}},
                {},
            )
            self.assertEqual(
                runtime["lid_logo_speed"],
                "unavailable-firmware-paced-no-adjustable-speed-endpoint",
            )

    def test_daily_acceptance_is_scoped_and_independent_of_upstream_software(self):
        for key in ("fixed_oem_modes_ec", "fan_boost", "shutdown_usb", "ac_recovery", "custom_cpu_power"):
            metadata = capability_metadata(key)
            acceptance = metadata["daily_acceptance"]
            self.assertEqual(acceptance["state"], "accepted-for-daily-use")
            self.assertTrue(acceptance["scopes"])
            self.assertFalse(acceptance["requires_upstream_software_validation"])
            self.assertFalse(acceptance["requires_repeated_protocol_test"])
            self.assertFalse(acceptance["new_hardware_test_claimed"])
        for key in ("mux", "igpu_eco", "battery_three_modes", "input_screen_rotation_hotkey"):
            self.assertEqual(capability_metadata(key)["daily_acceptance"]["state"], "not-confirmed-matching")
        self.assertEqual(capability_metadata("shutdown_usb")["control_surface"], "integrated")
        self.assertIn("enabled encoding only", " ".join(capability_metadata("custom_fan_curve")["daily_acceptance"]["scopes"]))


if __name__ == "__main__":
    unittest.main()
