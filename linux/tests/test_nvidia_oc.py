from __future__ import annotations

import subprocess
import sys
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import MagicMock, patch


USERSPACE = Path(__file__).resolve().parents[1] / "userspace"
sys.path.insert(0, str(USERSPACE))

from mechrevo_cc.nvidia_oc import (  # noqa: E402
    CORE_ATTRIBUTE,
    MEMORY_ATTRIBUTE,
    NvidiaOcError,
    NvidiaSettingsBackend,
    nvidia_oc_plan,
    nvidia_validation_preflight,
    turbo_gpu_oc_plan,
)
from mechrevo_cc.__main__ import (  # noqa: E402
    ACKNOWLEDGEMENT,
    command_apply_nvidia_oc,
    command_apply_turbo_gpu_oc,
)


class FakeNvidiaSettings:
    def __init__(self) -> None:
        self.values = {CORE_ATTRIBUTE: 0, MEMORY_ATTRIBUTE: 0}
        self.commands: list[list[str]] = []
        self.fail_assignment: str | None = None
        self.fail_assignment_once: str | None = None
        self.bad_readback: str | None = None

    def __call__(self, command: list[str]) -> subprocess.CompletedProcess[str]:
        self.commands.append(command)
        if command[1:3] == ["-t", "-q"]:
            attribute = command[3].split("/", 1)[1]
            value = self.values[attribute]
            if attribute == self.bad_readback:
                value += 1
            return subprocess.CompletedProcess(command, 0, f"{value}\n", "")
        assignment = command[2]
        attribute, raw_value = assignment.split("/", 1)[1].split("=", 1)
        if attribute == self.fail_assignment_once:
            self.fail_assignment_once = None
            return subprocess.CompletedProcess(command, 1, "", "injected failure")
        if attribute == self.fail_assignment:
            return subprocess.CompletedProcess(command, 1, "", "injected failure")
        self.values[attribute] = int(raw_value)
        return subprocess.CompletedProcess(command, 0, "assigned\n", "")


class NvidiaOcTests(unittest.TestCase):
    def test_plan_uses_narrow_oem_ranges(self) -> None:
        plan = nvidia_oc_plan(150, -500)
        self.assertEqual(plan["oem_ranges_mhz"]["core"], [0, 250])
        self.assertEqual(plan["oem_ranges_mhz"]["memory"], [-1000, 1000])
        self.assertIn("not executed", plan["notice"])

    def test_oem_ranges_are_enforced(self) -> None:
        with self.assertRaisesRegex(NvidiaOcError, "core offset"):
            nvidia_oc_plan(-1, 0)
        with self.assertRaisesRegex(NvidiaOcError, "memory offset"):
            nvidia_oc_plan(0, 1001)

    def test_read_only_preflight_requires_graphical_user_and_queries(self) -> None:
        blocked = nvidia_validation_preflight(
            environ={}, effective_uid=0
        )
        self.assertFalse(blocked["ready"])
        self.assertIn("graphical-session user", "\n".join(blocked["blockers"]))

        fake = FakeNvidiaSettings()
        ready = nvidia_validation_preflight(
            NvidiaSettingsBackend(fake),
            environ={"DISPLAY": ":0", "WAYLAND_DISPLAY": "wayland-0"},
            effective_uid=1000,
        )
        self.assertTrue(ready["ready"])
        self.assertEqual(
            ready["current_offsets_mhz"],
            {"core_mhz": 0, "memory_mhz": 0},
        )
        self.assertTrue(ready["session"]["xwayland_expected"])

    def test_turbo_gpu_oc_is_a_fixed_oem_toggle(self) -> None:
        enabled = turbo_gpu_oc_plan(True)
        disabled = turbo_gpu_oc_plan(False)
        self.assertEqual(enabled["target_core_mhz"], 150)
        self.assertEqual(disabled["target_core_mhz"], 0)
        self.assertEqual(enabled["required_oem_mode"], "turbo")
        self.assertEqual(enabled["evidence"]["oem_control"], "TurboOcToggle")

    def test_verified_set_and_restore(self) -> None:
        fake = FakeNvidiaSettings()
        backend = NvidiaSettingsBackend(fake)
        before = backend.snapshot()
        backend.set_offsets(150, -250)
        self.assertEqual(fake.values[CORE_ATTRIBUTE], 150)
        self.assertEqual(fake.values[MEMORY_ATTRIBUTE], -250)
        backend.restore(before)
        self.assertEqual(fake.values[CORE_ATTRIBUTE], 0)
        self.assertEqual(fake.values[MEMORY_ATTRIBUTE], 0)

    def test_restore_attempts_both_attributes(self) -> None:
        fake = FakeNvidiaSettings()
        backend = NvidiaSettingsBackend(fake)
        fake.values[CORE_ATTRIBUTE] = 100
        fake.values[MEMORY_ATTRIBUTE] = 200
        fake.fail_assignment = CORE_ATTRIBUTE
        with self.assertRaisesRegex(NvidiaOcError, "rollback failed"):
            backend.restore({"core_mhz": 0, "memory_mhz": 0})
        self.assertEqual(fake.values[CORE_ATTRIBUTE], 100)
        self.assertEqual(fake.values[MEMORY_ATTRIBUTE], 0)

    def test_partial_set_can_be_restored_after_memory_failure(self) -> None:
        fake = FakeNvidiaSettings()
        backend = NvidiaSettingsBackend(fake)
        before = backend.snapshot()
        fake.fail_assignment = MEMORY_ATTRIBUTE
        with self.assertRaisesRegex(NvidiaOcError, "injected failure"):
            backend.set_offsets(150, -250)
        self.assertEqual(fake.values[CORE_ATTRIBUTE], 150)
        fake.fail_assignment = None
        backend.restore(before)
        self.assertEqual(fake.values[CORE_ATTRIBUTE], 0)
        self.assertEqual(fake.values[MEMORY_ATTRIBUTE], 0)

    def test_assignment_rejects_mismatched_readback(self) -> None:
        fake = FakeNvidiaSettings()
        backend = NvidiaSettingsBackend(fake)
        fake.bad_readback = CORE_ATTRIBUTE
        with self.assertRaisesRegex(NvidiaOcError, "read back 151"):
            backend.assign_verified(CORE_ATTRIBUTE, 150)

    def test_cli_restores_after_partial_assignment_failure(self) -> None:
        fake = FakeNvidiaSettings()
        fake.fail_assignment_once = MEMORY_ATTRIBUTE
        backend = NvidiaSettingsBackend(fake)
        arguments = Namespace(
            acknowledge=ACKNOWLEDGEMENT,
            core_mhz=150,
            memory_mhz=-250,
            duration=5,
        )
        with patch("mechrevo_cc.__main__.os.geteuid", return_value=1000), \
                patch("mechrevo_cc.__main__.machine_status",
                      return_value={"exact_match": True}), \
                patch("mechrevo_cc.__main__.nvidia_validation_preflight",
                      return_value={
                          "ready": True,
                          "blockers": [],
                          "current_offsets_mhz": {
                              "core_mhz": 0, "memory_mhz": 0,
                          },
                      }), \
                patch("mechrevo_cc.__main__.NvidiaSettingsBackend",
                      return_value=backend), \
                patch("mechrevo_cc.__main__._json"):
            with self.assertRaisesRegex(NvidiaOcError, "injected failure"):
                command_apply_nvidia_oc(arguments)
        self.assertEqual(fake.values[CORE_ATTRIBUTE], 0)
        self.assertEqual(fake.values[MEMORY_ATTRIBUTE], 0)

    def test_turbo_oc_rejects_non_turbo_before_assignment_and_restores(self) -> None:
        fake = FakeNvidiaSettings()
        backend = NvidiaSettingsBackend(fake)
        platform = MagicMock()
        platform.__enter__.return_value = platform
        platform.snapshot.return_value = MagicMock(mode=1)
        arguments = Namespace(
            acknowledge=ACKNOWLEDGEMENT,
            state="on",
            duration=5,
        )
        with patch("mechrevo_cc.__main__.os.geteuid", return_value=1000), \
                patch("mechrevo_cc.__main__.machine_status",
                      return_value={"exact_match": True}), \
                patch("mechrevo_cc.__main__.Path.exists", return_value=True), \
                patch("mechrevo_cc.__main__.nvidia_validation_preflight",
                      return_value={
                          "ready": True,
                          "blockers": [],
                          "current_offsets_mhz": {
                              "core_mhz": 0, "memory_mhz": 0,
                          },
                      }), \
                patch("mechrevo_cc.__main__.NvidiaSettingsBackend",
                      return_value=backend), \
                patch("mechrevo_cc.__main__.Backend", return_value=platform), \
                patch("mechrevo_cc.__main__.snapshot_dict",
                      return_value={"mode_name": "balanced"}), \
                patch("mechrevo_cc.__main__._json"):
            with self.assertRaisesRegex(NvidiaOcError, "requires 'turbo'"):
                command_apply_turbo_gpu_oc(arguments)
        self.assertEqual(fake.values[CORE_ATTRIBUTE], 0)
        assignments = [command for command in fake.commands if command[1] == "-a"]
        self.assertEqual(assignments, [])


if __name__ == "__main__":
    unittest.main()
