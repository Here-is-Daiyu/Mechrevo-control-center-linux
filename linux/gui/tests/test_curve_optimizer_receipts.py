import unittest
from unittest.mock import patch

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
from mechrevo_cc_gui import curve_optimizer_page as page


class CoReceiptTests(unittest.TestCase):
    def test_success_requires_the_requested_hardware_values(self):
        for action, reply in (("apply", f"APPLIED {page.ZERO}"),
                              ("restore", f"RESTORED {page.PROFILE}")):
            with self.subTest(action=action), self.assertRaises(ValueError):
                page.operation_message(action, 0, reply, "")

    def test_incomplete_rollback_preserves_error(self):
        error = "core 8 still has its previous offset"
        self.assertEqual(page.operation_message("apply", 1, f"RESTORED {page.PROFILE}", error), error)

    def test_startup_receipt_requires_matching_saved_preference(self):
        with patch.object(page, "startup_enabled", return_value=False), self.assertRaises(ValueError):
            page.operation_message("enable-startup", 0, "STARTUP_ENABLED", "")
