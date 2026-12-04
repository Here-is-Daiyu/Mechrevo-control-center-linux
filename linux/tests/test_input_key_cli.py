from __future__ import annotations

import io
import json
import sys
import unittest
from argparse import Namespace
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch


LINUX_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LINUX_ROOT / "userspace"))

from mechrevo_cc.__main__ import (  # noqa: E402
    ACKNOWLEDGEMENT,
    command_apply_input_key,
    command_plan_input_key,
)
from mechrevo_cc.backend import (  # noqa: E402
    INPUT_COPILOT_KEY_LOCKED,
    INPUT_FN_KEY_ENABLED,
    INPUT_WIN_KEY_LOCKED,
)


class RecordingBackend:
    def __init__(self) -> None:
        self.request: tuple[int, bool] | None = None

    def set_input_key_state(self, selector: int, value: bool) -> None:
        self.request = (selector, value)


class InputKeyCliTests(unittest.TestCase):
    def arguments(self, target: str, state: str = "on") -> Namespace:
        return Namespace(
            target=target,
            state=state,
            duration=5,
            acknowledge=ACKNOWLEDGEMENT,
        )

    def test_plan_is_named_and_contains_no_raw_interface(self) -> None:
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(
                command_plan_input_key(self.arguments("win-lock")), 0
            )
        plan = json.loads(output.getvalue())
        self.assertEqual(plan["field"], "win_key_locked")
        self.assertIs(plan["value"], True)
        self.assertIs(plan["raw_ec_interface"], False)
        self.assertIn("authoritative", plan["named_transaction"])

    def test_each_named_target_reaches_only_its_selector(self) -> None:
        expected = {
            "win-lock": INPUT_WIN_KEY_LOCKED,
            "fn-enable": INPUT_FN_KEY_ENABLED,
            "copilot-lock": INPUT_COPILOT_KEY_LOCKED,
        }
        for target, selector in expected.items():
            with self.subTest(target=target):
                backend = RecordingBackend()
                captured: dict[str, object] = {}

                def run_lease(
                    _arguments: object,
                    event: dict[str, object],
                    apply: object,
                    monitor: object,
                    pre_apply: object,
                    **kwargs: object,
                ) -> int:
                    captured.update(event)
                    captured.update(kwargs)
                    apply(backend, {})
                    captured["monitor_callable"] = callable(monitor)
                    captured["pre_apply_callable"] = callable(pre_apply)
                    return 0

                with patch(
                    "mechrevo_cc.__main__._run_lease",
                    side_effect=run_lease,
                ):
                    self.assertEqual(
                        command_apply_input_key(self.arguments(target)), 0
                    )
                self.assertEqual(backend.request, (selector, True))
                self.assertEqual(captured["operation"], "input-key-state")
                self.assertEqual(captured["monitor_interval_seconds"], 0.2)
                self.assertTrue(captured["monitor_callable"])
                self.assertTrue(captured["pre_apply_callable"])

    def test_fn_plan_exposes_verified_direct_f_key_semantics(self) -> None:
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(
                command_plan_input_key(self.arguments("fn-enable")), 0
            )
        plan = json.loads(output.getvalue())
        self.assertEqual(plan["field"], "fn_key_enabled")
        self.assertEqual(plan["value_semantics"], "f1-f12-direct")

    def test_copilot_plan_exposes_lock_semantics(self) -> None:
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(
                command_plan_input_key(self.arguments("copilot-lock")), 0
            )
        plan = json.loads(output.getvalue())
        self.assertEqual(plan["field"], "copilot_key_locked")
        self.assertEqual(plan["value_semantics"], "locked")


if __name__ == "__main__":
    unittest.main()
