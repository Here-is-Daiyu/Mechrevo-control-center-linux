from __future__ import annotations

import unittest

from mechrevo_cc_gui.ui_text import status_text


class UiTextTests(unittest.TestCase):
    def test_pending_runtime_states_do_not_look_verified(self) -> None:
        self.assertEqual(status_text("experimental-lease-unvalidated"), "等待验收")
        self.assertEqual(status_text("blocked-mux-hybrid-prerequisite-not-verified"), "已限制")
        self.assertEqual(status_text("linux-transaction-validated-on-target-machine"), "已验证")


if __name__ == "__main__":
    unittest.main()
