from __future__ import annotations

import sys
import unittest
from pathlib import Path


USERSPACE = Path(__file__).resolve().parents[1] / "userspace"
sys.path.insert(0, str(USERSPACE))
EVIDENCE = (
    Path(__file__).resolve().parents[2]
    / "assets" / "icc"
)

from mechrevo_cc.icc_calibration import inspect_icc_calibration  # noqa: E402


class IccCalibrationTests(unittest.TestCase):
    def test_default_contains_a_three_channel_256_entry_vcgt(self) -> None:
        result = inspect_icc_calibration(EVIDENCE / "Default.icm")

        self.assertEqual(
            result["file_sha256"],
            "499534fa99f50d670e0809113c6b74dc589523a7cacec253f74712da6254c28c",
        )
        self.assertIsNone(result["mhc2"])
        self.assertEqual(result["vcgt"]["channels"], 3)
        self.assertEqual(result["vcgt"]["entries"], 256)
        self.assertEqual(result["vcgt"]["entry_bytes"], 2)

    def test_srgb_mhc2_has_nonidentity_matrix_and_three_monotonic_luts(self) -> None:
        result = inspect_icc_calibration(EVIDENCE / "sRGB.icm")
        mhc2 = result["mhc2"]

        self.assertEqual(
            result["file_sha256"],
            "46f3338a4f7c8cbc09099b2449736514bf0ad949f42db9d9ee24486a28e18b2f",
        )
        self.assertIsNone(result["vcgt"])
        self.assertEqual(mhc2["lut_size"], 256)
        self.assertAlmostEqual(mhc2["minimum_luminance_cd_m2"], 0.1739654541)
        self.assertAlmostEqual(mhc2["maximum_luminance_cd_m2"], 197.5527954102)
        self.assertFalse(mhc2["matrix_is_identity"])
        self.assertTrue(mhc2["matrix_offsets_zero"])
        self.assertAlmostEqual(mhc2["matrix_3x4"][0][0], 0.9879150391)
        self.assertAlmostEqual(mhc2["matrix_3x4"][2][1], 0.0580139160)
        for curve in mhc2["curves"].values():
            self.assertEqual(curve["entries"], 256)
            self.assertTrue(curve["monotonic_nondecreasing"])


if __name__ == "__main__":
    unittest.main()
