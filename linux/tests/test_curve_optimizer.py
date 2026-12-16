import json
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "userspace"))
from mechrevo_cc import curve_optimizer as co


class CoTrialTests(unittest.TestCase):
    def setUp(self):
        self.receipt = self.enterContext(tempfile.TemporaryFile())
        self.profile_match = self.enterContext(patch.object(co, "profile_bios_matches", return_value=True))
        self.hardware = co.ZERO.copy()
        self.lost_reply = None
        self.enterContext(patch.object(co, "run_tool", side_effect=self.mailbox))

    def mailbox(self, binary, arg):
        if binary.name == "read-co" and arg == "--read":
            return json.dumps(self.hardware)
        self.assertEqual(binary.name, "ryzenadj")
        self.assertTrue(arg.startswith("--set-coper="))
        value = int(arg.split("=")[1])
        self.assertEqual(value & 0xEF8F0000, 0)  # only CCD0/1, local core0..7 and low 16
        core = ((value >> 28) * 8) + ((value >> 20) & 7)
        offset = int.from_bytes((value & 0xffff).to_bytes(2, "little"), "little", signed=True)
        self.hardware[core] = offset
        if (core, offset) == self.lost_reply:
            raise RuntimeError("lost setter reply")

    def run_trial(self, action):
        co.trial(action, self.receipt.fileno(), lambda: False)

    def test_profile_guard_rejects_apply_before_writing(self):
        self.profile_match.return_value = False
        self.run_trial("read")
        with self.assertRaisesRegex(RuntimeError, "MRO57"):
            self.run_trial("apply")
        self.assertEqual(self.hardware, co.ZERO)

    def test_restore_previous_profile_after_upgrade(self):
        self.hardware[:] = co.PREVIOUS_PROFILE
        self.run_trial("restore")
        self.assertEqual(self.hardware, co.ZERO)

    def test_legacy_receipt_preserves_a_core_changed_to_the_new_target(self):
        self.receipt.truncate(2)
        self.hardware[:2] = [co.PREVIOUS_PROFILE[0], co.PROFILE[1]]
        with self.assertRaisesRegex(RuntimeError, "RESTORE_INCOMPLETE"):
            self.run_trial("restore")
        self.assertEqual(self.hardware, [0, co.PROFILE[1]] + [0] * 14)

    def test_profile_roundtrip_across_both_ccds(self):
        self.run_trial("apply")
        self.assertEqual(self.hardware, co.PROFILE)
        self.run_trial("restore")
        self.assertEqual(self.hardware, co.ZERO)

    def test_failed_after_writing_ccd1_rolls_back_the_uncertain_slot(self):
        self.lost_reply = (8, co.PROFILE[8])
        with self.assertRaisesRegex(RuntimeError, "lost setter reply"):
            self.run_trial("apply")
        self.assertEqual(self.hardware, co.ZERO)

    def test_partial_recovery_preserves_foreign_core(self):
        self.hardware[:3] = [*co.PROFILE[:2], -4]
        co.record_attempt(self.receipt.fileno(), co.PROFILE[:2])
        with self.assertRaisesRegex(RuntimeError, "all-zero baseline"):
            self.run_trial("apply")
        with self.assertRaisesRegex(RuntimeError, "RESTORE_INCOMPLETE"):
            self.run_trial("restore")
        self.assertEqual(self.hardware, [0, 0, -4] + [0] * 13)

    def test_startup_preference_takes_effect_once_next_boot(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(co, "STARTUP_CONFIG", root / "config"))
        self.enterContext(patch.object(co, "STARTUP_ATTEMPT", root / "attempt"))
        def dispatch(action):
            co.dispatch(action, self.receipt.fileno(), lambda: False)

        co.STARTUP_CONFIG.write_bytes(b"enabled\n")
        self.assertFalse(co.startup_enabled())
        with patch.object(co, "run_tool", side_effect=AssertionError("unexpected hardware access")):
            dispatch("apply-at-boot")
            dispatch("enable-startup")
        self.assertTrue(co.startup_enabled())
        dispatch("apply-at-boot")
        self.assertEqual(self.hardware, co.PROFILE)
        dispatch("restore")
        dispatch("apply-at-boot")
        self.assertEqual(self.hardware, co.ZERO)
        co.STARTUP_ATTEMPT.unlink()  # /run is reset on the next boot
        dispatch("apply-at-boot")
        dispatch("disable-startup")
        self.assertEqual(self.hardware, co.PROFILE)
        self.assertFalse(co.startup_enabled())
        co.STARTUP_ATTEMPT.unlink()
        with patch.object(co, "run_tool", side_effect=AssertionError("disabled boot accessed SMU")):
            dispatch("apply-at-boot")
