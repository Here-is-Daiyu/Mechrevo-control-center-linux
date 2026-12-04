from __future__ import annotations

import unittest

from mechrevo_cc_gui.model import capability_view
from mechrevo_cc_gui.ui_text import (
    capability_subtitle_zh,
    capability_detail_zh,
    status_text,
)


class UiTextTests(unittest.TestCase):
    def test_pending_runtime_states_do_not_look_verified(self) -> None:
        self.assertEqual(status_text("experimental-lease-unvalidated"), "等待验收")
        self.assertEqual(status_text("blocked-mux-hybrid-prerequisite-not-verified"), "已限制")
        self.assertEqual(status_text("linux-transaction-validated-on-target-machine"), "已验证")

    def test_screen_rotation_subtitle_exposes_shared_owner_blocker(self) -> None:
        view = capability_view({
            "features": {
                "input_screen_rotation_hotkey": (
                    "blocked-shared-wmi-owner-conflict-production-handler-"
                    "intentionally-disabled-oem-performance-key-preserved"
                )
            },
            "backend": {"available": True, "screen_flip_hotkey": "disabled"},
        }, "input_screen_rotation_hotkey")

        subtitle = capability_detail_zh(view)
        self.assertLess(len(capability_subtitle_zh(view)), 70)
        self.assertIn("短时旋转链已验证", subtitle)
        self.assertIn("已关闭（保留原厂性能键）", subtitle)
        self.assertIn("常驻共享 WMI/AP 所有权会抑制原厂性能键", subtitle)
        self.assertIn("成熟度：证据或安全条件阻塞 · 控制关闭", subtitle)
        self.assertIn("候选底层（待证据）：共享 WMI/AP 多事件分发器", subtitle)
        self.assertNotIn("阻塞：无", subtitle)
        self.assertTrue(view.blockers)


if __name__ == "__main__":
    unittest.main()
