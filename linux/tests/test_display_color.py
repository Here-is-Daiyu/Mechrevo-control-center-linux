from __future__ import annotations

import hashlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


USERSPACE = Path(__file__).resolve().parents[1] / "userspace"
sys.path.insert(0, str(USERSPACE))

from mechrevo_cc.display_color import (  # noqa: E402
    PROFILE_SPECS,
    collect_display_color_status,
    display_color_plan,
    display_color_preflight,
)


class DisplayColorTests(unittest.TestCase):
    @staticmethod
    def snapshot(profile_path: Path) -> dict[str, object]:
        return {
            "available": True,
            "daemon_version": "1.4.8",
            "devices": [{
                "device_id": "xrandr-BOE-NE160QDM-NZL-0x00000000",
                "vendor": "BOE",
                "model": "NE160QDM-NZL",
                "serial": "0x00000000",
                "kind": "display",
                "embedded": True,
                "enabled": True,
                "owner": 1000,
                "metadata": {
                    "XRANDR_name": "eDP-1",
                    "OutputPriority": "primary",
                },
                "profiles": [{
                    "profile_id": "fixture",
                    "title": "Fixture profile",
                    "filename": str(profile_path),
                    "metadata": {},
                }],
            }],
        }

    def test_discovers_exact_panel_and_verified_local_profiles(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            default = root / "Default.icm"
            srgb = root / "sRGB.icm"
            generic = root / "generic.icc"
            default.write_bytes(b"fixture-default")
            srgb.write_bytes(b"fixture-srgb")
            generic.write_bytes(b"fixture-generic")
            specs = {
                "default": {
                    "filename": "Default.icm",
                    "title": "Default",
                    "sha256": hashlib.sha256(default.read_bytes()).hexdigest(),
                },
                "srgb": {
                    "filename": "sRGB.icm",
                    "title": "sRGB",
                    "sha256": hashlib.sha256(srgb.read_bytes()).hexdigest(),
                },
            }
            with patch.dict(PROFILE_SPECS, specs, clear=True), patch(
                "mechrevo_cc.display_color._profile_roots",
                return_value=((root, "machine-evidence"),),
            ):
                result = collect_display_color_status(
                    snapshot_reader=lambda: self.snapshot(generic)
                )

        self.assertTrue(result["available"])
        self.assertTrue(result["device"]["matches_oem_panel"])
        self.assertEqual(result["device"]["metadata"]["XRANDR_name"], "eDP-1")
        self.assertTrue(result["active_profile_readback"])
        self.assertIsNone(result["active_oem_profile"])
        self.assertEqual(
            result["oem_profiles"]["default"]["local_files"][0]["source"],
            "machine-evidence",
        )
        self.assertFalse(result["oem_profiles"]["default"]["associated"])

    def test_identifies_oem_profile_as_active_from_sha256(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            default = root / "Default.icm"
            default.write_bytes(b"fixture-default")
            digest = hashlib.sha256(default.read_bytes()).hexdigest()
            specs = {
                "default": {
                    "filename": "Default.icm",
                    "title": "Default",
                    "sha256": digest,
                },
                "srgb": {
                    "filename": "sRGB.icm",
                    "title": "sRGB",
                    "sha256": "0" * 64,
                },
            }
            with patch.dict(PROFILE_SPECS, specs, clear=True), patch(
                "mechrevo_cc.display_color._profile_roots",
                return_value=((root, "user-import"),),
            ):
                result = collect_display_color_status(
                    snapshot_reader=lambda: self.snapshot(default)
                )

        self.assertEqual(result["active_oem_profile"], "default")
        self.assertTrue(result["oem_profiles"]["default"]["associated"])
        self.assertTrue(result["oem_profiles"]["default"]["active"])

    def test_backend_failure_is_structured_and_read_only(self) -> None:
        result = collect_display_color_status(
            snapshot_reader=lambda: (_ for _ in ()).throw(RuntimeError("offline"))
        )

        self.assertFalse(result["available"])
        self.assertTrue(result["read_only"])
        self.assertIn("offline", result["backend"]["reason"])
        self.assertFalse(result["active_profile_readback"])

    def test_plan_and_preflight_never_execute_colord_writes(self) -> None:
        status = {
            "backend": {"available": True, "daemon_version": "1.4.8"},
            "device": {"matches_oem_panel": True},
            "active_profile": {"title": "Fixture"},
            "active_profile_readback": True,
            "oem_profiles": {
                "default": {
                    "local_files": [{"path": "/fixture/Default.icm"}],
                    "associated": False,
                },
            },
        }

        plan = display_color_plan("default", status=status)
        preflight = display_color_preflight("default", status=status)

        self.assertEqual(plan["write_count"], 0)
        self.assertTrue(plan["read_only"])
        self.assertTrue(all(
            step.get("executed") is False
            for step in plan["steps"] if step["state_change"]
        ))
        self.assertFalse(preflight["ready"])
        self.assertTrue(preflight["read_only_backend_ready"])
        self.assertTrue(any("not associated" in item for item in preflight["blockers"]))
        self.assertTrue(any("temporary Mutter gamma" in item for item in preflight["blockers"]))
        self.assertTrue(any("no Apply" in item for item in preflight["blockers"]))


if __name__ == "__main__":
    unittest.main()
