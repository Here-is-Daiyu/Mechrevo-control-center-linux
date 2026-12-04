from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path


USERSPACE = Path(__file__).resolve().parents[1] / "userspace"
sys.path.insert(0, str(USERSPACE))

from mechrevo_cc.readonly_contract import (  # noqa: E402
    METHODS,
    OPERATIONS,
    ReadonlyContract,
)


class _Runner:
    def __init__(self, *, returncode: int = 0, stdout: str = '{"ready":true}') -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.commands: list[list[str]] = []

    def __call__(self, command: list[str]) -> subprocess.CompletedProcess[str]:
        self.commands.append(command)
        return subprocess.CompletedProcess(
            command, self.returncode, stdout=self.stdout, stderr=""
        )


class ReadonlyContractTests(unittest.TestCase):
    def contract(self, runner: _Runner | None = None) -> ReadonlyContract:
        return ReadonlyContract(
            collector=lambda: {"machine": {"exact_match": True}},
            cli_path=Path("/fixture/mechrevo-cc"),
            runner=runner or _Runner(),
        )

    def test_status_declares_complete_read_only_surface(self) -> None:
        status = self.contract().status()

        self.assertIs(status["read_only"], True)
        self.assertEqual(status["contract"]["methods"], list(METHODS))
        self.assertEqual(status["contract"]["operations"], sorted(OPERATIONS))
        self.assertIs(status["contract"]["apply_exposed"], False)
        self.assertNotIn("Apply", status["contract"]["methods"])
        catalog = status["capability_catalog"]
        self.assertEqual(catalog["schema_version"], 1)
        self.assertEqual(
            catalog["features"]["fixed_oem_modes_ec"]["maturity"],
            "validated",
        )

    def test_status_failure_is_structured_and_keeps_read_only_contract(self) -> None:
        def fail() -> dict[str, object]:
            raise RuntimeError("fixture collector failed")

        status = ReadonlyContract(collector=fail).status()

        self.assertIs(status["read_only"], True)
        self.assertFalse(status["backend"]["available"])
        self.assertEqual(
            status["status_error"]["code"], "status-collection-failed"
        )
        self.assertIn("fixture collector failed", status["status_error"]["message"])
        self.assertEqual(status["contract"]["methods"], list(METHODS))
        self.assertFalse(status["contract"]["apply_exposed"])
        self.assertIn("features", status["capability_catalog"])

    def test_plan_maps_only_to_whitelisted_plan_subcommand(self) -> None:
        runner = _Runner(stdout='{"steps":[]}')
        result = self.contract(runner).plan(
            "set-nvidia-offset", {"core_mhz": 25, "memory_mhz": 100}
        )

        self.assertTrue(result["ok"])
        self.assertEqual(runner.commands, [[
            "/fixture/mechrevo-cc", "plan-nvidia-oc",
            "--core-mhz", "25", "--memory-mhz", "100",
        ]])
        preflight = self.contract(runner).preflight(
            "set-nvidia-offset", {"core_mhz": 25, "memory_mhz": 100}
        )
        self.assertFalse(preflight["result"]["ready"])
        self.assertTrue(any(
            "P0 only" in blocker and "all performance levels" in blocker
            for blocker in preflight["result"]["blockers"]
        ))
        self.assertTrue(any(
            "memory-clock MHz" in blocker
            for blocker in preflight["result"]["blockers"]
        ))

    def test_turbo_preflight_queries_nvidia_without_assignment(self) -> None:
        runner = _Runner(returncode=2, stdout='{"ready":false,"blockers":["fixture"]}')
        result = self.contract(runner).preflight(
            "set-turbo-gpu-oc", {"state": "on"}
        )

        self.assertTrue(result["ok"])
        self.assertEqual(runner.commands, [[
            "/fixture/mechrevo-cc", "preflight-nvidia-validation"
        ]])
        self.assertFalse(result["result"]["ready"])
        self.assertTrue(any(
            "P0 only" in blocker and "all performance levels" in blocker
            for blocker in result["result"]["blockers"]
        ))
        self.assertTrue(any(
            "deferred by the user" in blocker
            for blocker in result["result"]["blockers"]
        ))

    def test_logo_uses_cli_color_names(self) -> None:
        runner = _Runner(stdout='{"steps":[]}')
        self.contract(runner).plan(
            "set-logo",
            {"state": "on", "effect": "breathing", "color": "purple"},
        )

        self.assertIn("purple", runner.commands[0])
        error = json.loads(self.contract().dispatch_json(
            "Plan", "set-logo",
            '{"state":"on","effect":"breathing","color":"magenta"}',
        ))
        self.assertEqual(error["error"]["code"], "invalid-argument")

    def test_unknown_operation_is_rejected_before_runner(self) -> None:
        runner = _Runner()
        payload = json.loads(self.contract(runner).dispatch_json(
            "Plan", "apply-custom", "{}"
        ))

        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"]["code"], "unknown-operation")
        self.assertEqual(runner.commands, [])

    def test_unexpected_argument_is_rejected_before_runner(self) -> None:
        runner = _Runner()
        payload = json.loads(self.contract(runner).dispatch_json(
            "Plan", "set-fixed-mode", '{"mode":"office","duration":5}'
        ))

        self.assertEqual(payload["error"]["code"], "unexpected-argument")
        self.assertEqual(runner.commands, [])

    def test_invalid_json_and_non_object_are_rejected(self) -> None:
        contract = self.contract()

        malformed = json.loads(contract.dispatch_json("Plan", "set-mux", "{"))
        sequence = json.loads(contract.dispatch_json("Plan", "set-mux", "[]"))
        self.assertEqual(malformed["error"]["code"], "invalid-json")
        self.assertEqual(sequence["error"]["code"], "invalid-argument")

    def test_software_profile_has_explicit_blocked_preflight(self) -> None:
        runner = _Runner()
        result = self.contract(runner).preflight(
            "set-software-profile", {"profile": "balanced"}
        )

        self.assertTrue(result["ok"])
        self.assertFalse(result["result"]["ready"])
        self.assertEqual(runner.commands, [])

    def test_display_color_maps_only_to_read_only_cli_commands(self) -> None:
        runner = _Runner(returncode=0, stdout='{"ready":false,"blockers":[]}')
        contract = self.contract(runner)

        contract.plan("set-display-color-profile", {"profile": "srgb"})
        contract.preflight("set-display-color-profile", {"profile": "srgb"})

        self.assertEqual(runner.commands, [
            ["/fixture/mechrevo-cc", "plan-display-color-profile", "srgb"],
            ["/fixture/mechrevo-cc", "preflight-display-color-profile", "srgb"],
        ])
        error = json.loads(contract.dispatch_json(
            "Plan", "set-display-color-profile", '{"profile":"p3"}'
        ))
        self.assertEqual(error["error"]["code"], "invalid-argument")

    def test_backend_must_return_json_object(self) -> None:
        payload = json.loads(self.contract(_Runner(stdout="[]")).dispatch_json(
            "Plan", "set-mux", '{"target":"hybrid"}'
        ))

        self.assertEqual(payload["error"]["code"], "invalid-backend-response")


if __name__ == "__main__":
    unittest.main()
