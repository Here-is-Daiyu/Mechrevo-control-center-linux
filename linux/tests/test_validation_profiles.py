from __future__ import annotations

import sys
import unittest
from pathlib import Path


LINUX_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LINUX_ROOT / "userspace"))

from mechrevo_cc.validation_profiles import (  # noqa: E402
    FORBIDDEN_CUSTOM_OFFSETS,
    load_validation_variant,
    validation_variant_names,
)
from mechrevo_cc.profile import custom_wire_plan  # noqa: E402


EXPECTED_VARIANTS = (
    "runtime-default",
    "cpu-spl-76",
    "cpu-sppt-84",
    "cpu-fppt-86",
    "cpu-tcc-95-on",
    "gpu-ctgp-110",
    "gpu-dynamic-boost-5-on",
    "fan-switch-300-on",
    "fan-respective-on",
    "fan-cpu-captured",
    "fan-gpu-captured",
)


class ValidationProfileTests(unittest.TestCase):
    def test_catalog_is_complete_and_ordered(self) -> None:
        self.assertEqual(validation_variant_names(), EXPECTED_VARIANTS)

    def test_every_variant_validates_and_changes_one_category(self) -> None:
        categories = set()
        for name in EXPECTED_VARIANTS:
            raw, encoded, metadata = load_validation_variant(name)
            self.assertEqual(raw["evidence"]["validation_variant"], name)
            self.assertGreater(encoded.cpu_spl_w, 0)
            categories.add(metadata["control_category"])
            if name == "runtime-default":
                self.assertEqual(metadata["changes"], [])
            else:
                self.assertTrue(metadata["changes"])
        self.assertEqual(len(categories), len(EXPECTED_VARIANTS))

    def test_no_variant_contains_super_performance_endpoint(self) -> None:
        self.assertEqual(FORBIDDEN_CUSTOM_OFFSETS, frozenset({0x728}))
        for name in EXPECTED_VARIANTS:
            _raw, encoded, _metadata = load_validation_variant(name)
            offsets = {write.offset for write in custom_wire_plan(encoded)}
            self.assertTrue(
                offsets.isdisjoint(FORBIDDEN_CUSTOM_OFFSETS),
                f"{name} unexpectedly touches SuperPerformance",
            )

    def test_scalar_variants_change_only_the_named_scalar(self) -> None:
        base, _encoded, _metadata = load_validation_variant("runtime-default")
        expectations = {
            "cpu-spl-76": (["cpu", "spl_w"], 76),
            "cpu-sppt-84": (["cpu", "sppt_w"], 84),
            "cpu-fppt-86": (["cpu", "fppt_w"], 86),
            "cpu-tcc-95-on": (["cpu", "tcc_enabled"], True),
            "gpu-ctgp-110": (["gpu", "ctgp_target_w"], 110),
            "gpu-dynamic-boost-5-on": (
                ["gpu", "dynamic_boost_enabled"], True
            ),
            "fan-switch-300-on": (
                ["fan", "switch_speed_enabled"], True
            ),
            "fan-respective-on": (["fan", "respective"], True),
        }
        base.pop("evidence")
        for name, (path, expected) in expectations.items():
            with self.subTest(name=name):
                raw, _encoded, metadata = load_validation_variant(name)
                raw.pop("evidence")
                self.assertEqual(metadata["changes"], [
                    {"path": path, "value": expected}
                ])
                current = raw
                original = base
                for component in path[:-1]:
                    current = current[component]
                    original = original[component]
                self.assertEqual(current[path[-1]], expected)
                current[path[-1]] = original[path[-1]]
                self.assertEqual(raw, base)

    def test_captured_curve_variants_match_windows_requests(self) -> None:
        cpu, _encoded, _metadata = load_validation_variant("fan-cpu-captured")
        gpu, _encoded, _metadata = load_validation_variant("fan-gpu-captured")
        self.assertEqual(
            [point["duty_percent"] for point in cpu["fan"]["cpu"]],
            [0, 31, 35, 40, 50, 56, 60, 70, 80, 90,
             90, 90, 90, 90, 90, 90],
        )
        self.assertEqual(
            [point["duty_percent"] for point in gpu["fan"]["gpu"]],
            [0, 28, 34, 40, 50, 55, 60, 70, 80, 90,
             90, 90, 90, 90, 90, 90],
        )


if __name__ == "__main__":
    unittest.main()
