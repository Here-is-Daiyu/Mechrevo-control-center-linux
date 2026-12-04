from __future__ import annotations

import argparse
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


USERSPACE = Path(__file__).resolve().parents[1] / "userspace"
sys.path.insert(0, str(USERSPACE))

from mechrevo_cc import __main__ as cli  # noqa: E402
from mechrevo_cc.igpu_eco import (  # noqa: E402
    IgpuEcoPlanError,
    collect_igpu_eco_preflight,
    command_buffer,
    command_value,
    igpu_eco_transition_corroboration,
    igpu_eco_plan,
    nvidia_runtime_pm_status,
)


def add_panel(sys_root: Path, vendor: str = "0x1002") -> None:
    drm = sys_root / "class/drm"
    panel = drm / "card2-eDP-1"
    device = drm / "card2/device"
    panel.mkdir(parents=True)
    device.mkdir(parents=True)
    (panel / "status").write_text("connected")
    (device / "vendor").write_text(vendor)
    (device / "boot_vga").write_text("1")


class IgpuEcoTests(unittest.TestCase):
    def test_oem_command_encoding_matches_defaulttool_constants(self) -> None:
        self.assertEqual(command_value(0), 0x0000030000000000)
        self.assertEqual(command_value(1), 0x0000030000000001)
        self.assertEqual(command_value(2), 0x0000030000000002)
        self.assertEqual(command_value(3), 0x0000030000000003)
        self.assertEqual(command_buffer(2), bytes.fromhex("02 00 00 00 00 03 00 00"))

    def test_on_disables_dgpu_only_in_hybrid(self) -> None:
        plan = igpu_eco_plan("on", power_source="dc", mux_mode="hybrid")
        self.assertTrue(plan["preconditions_satisfied"])
        self.assertEqual(plan["command"]["selector"], 1)
        self.assertEqual(plan["command"]["expected_dgpu_power"], "off")

    def test_auto_is_userspace_ac_dc_policy(self) -> None:
        ac = igpu_eco_plan("auto", power_source="ac", mux_mode="hybrid")
        dc = igpu_eco_plan("auto", power_source="dc", mux_mode="hybrid")
        self.assertEqual(ac["resolved_target"], "off")
        self.assertEqual(dc["resolved_target"], "on")
        self.assertIsNotNone(ac["auto_policy"])

    def test_auto_rejects_unknown_power_and_dgpu_mux_is_blocked(self) -> None:
        with self.assertRaisesRegex(IgpuEcoPlanError, "known AC or DC"):
            igpu_eco_plan("auto", power_source=None, mux_mode="hybrid")
        plan = igpu_eco_plan("off", power_source="ac", mux_mode="dgpu")
        self.assertFalse(plan["preconditions_satisfied"])

    def test_read_only_preflight_finds_users_and_connected_connectors(self) -> None:
        with tempfile.TemporaryDirectory() as root_text:
            root = Path(root_text)
            sys_root = root / "sys"
            proc_root = root / "proc"
            dev_root = root / "dev"
            gpu = sys_root / "bus/pci/devices/0000:01:00.0"
            (gpu / "power").mkdir(parents=True)
            (gpu / "drm/card1").mkdir(parents=True)
            (gpu / "drm/renderD128").mkdir()
            (gpu / "vendor").write_text("0x10de\n", encoding="utf-8")
            (gpu / "class").write_text("0x030000\n", encoding="utf-8")
            (gpu / "power/runtime_status").write_text("active\n", encoding="utf-8")
            (gpu / "power_state").write_text("D0")
            driver = sys_root / "bus/pci/drivers/nvidia"
            driver.mkdir(parents=True)
            (gpu / "driver").symlink_to(driver)
            connector = sys_root / "class/drm/card1-HDMI-A-1"
            connector.mkdir(parents=True)
            (connector / "status").write_text("connected\n", encoding="utf-8")

            process = proc_root / "123/fd"
            process.mkdir(parents=True)
            (proc_root / "123/comm").write_text("cuda-app\n", encoding="utf-8")
            (dev_root / "dri").mkdir(parents=True)
            device_node = dev_root / "nvidia0"
            device_node.touch()
            (process / "4").symlink_to(device_node)
            (sys_root / "bus/pci/devices/0000:01:00.1/sound/card4").mkdir(parents=True)
            (dev_root / "snd").mkdir()
            audio = dev_root / "snd/pcmC4D3p"
            audio.touch()
            (process / "5").symlink_to(audio)
            add_panel(sys_root, vendor="0x10de")

            preflight = collect_igpu_eco_preflight(
                "on",
                mux_mode="hybrid",
                machine_exact_match=True,
                sys_root=sys_root,
                proc_root=proc_root,
                dev_root=dev_root,
                euid=0,
            )
            self.assertEqual(preflight["nvidia_gpus"][0]["driver"], "nvidia")
            self.assertEqual(
                preflight["open_device_inspection"]["users"][0]["comm"],
                "cuda-app",
            )
            self.assertIn(
                "NVIDIA/DRM or dGPU audio device nodes have open users", preflight["blockers"]
            )
            self.assertIn(str(audio), preflight["open_device_inspection"]["users"][0]["device_nodes"])
            self.assertFalse(preflight["internal_display_route"]["amd_primary_verified"])
            self.assertIn("the running internal display route is not confirmed on the AMD boot GPU",
                          preflight["blockers"])
            self.assertIn(
                "the NVIDIA GPU owns connected DRM connectors",
                preflight["blockers"],
            )
            self.assertFalse(preflight["apply_ready"])

    def test_preflight_requires_root_for_complete_fd_inspection(self) -> None:
        with tempfile.TemporaryDirectory() as root_text:
            root = Path(root_text)
            preflight = collect_igpu_eco_preflight(
                "off",
                mux_mode="hybrid",
                machine_exact_match=True,
                sys_root=root / "sys",
                proc_root=root / "proc",
                dev_root=root / "dev",
                euid=1000,
            )
            self.assertTrue(
                preflight["open_device_inspection"]["requires_root"]
            )
            self.assertIn(
                "open NVIDIA/DRM device inspection is incomplete",
                preflight["blockers"],
            )

    def test_enable_dgpu_allows_the_ejected_device_to_be_absent(self) -> None:
        with tempfile.TemporaryDirectory() as root_text:
            root = Path(root_text)
            (root / "sys/bus/pci/devices").mkdir(parents=True)
            add_panel(root / "sys")
            (root / "proc").mkdir()
            preflight = collect_igpu_eco_preflight(
                "off",
                mux_mode="hybrid",
                machine_exact_match=True,
                sys_root=root / "sys",
                proc_root=root / "proc",
                dev_root=root / "dev",
                euid=0,
            )
            self.assertEqual(preflight["nvidia_gpus"], [])
            self.assertTrue(preflight["userspace_quiescence_passed"])
            self.assertFalse(preflight["apply_ready"])

    def test_preflight_can_open_when_kernel_write_contract_is_ready(self) -> None:
        with tempfile.TemporaryDirectory() as root_text:
            root = Path(root_text)
            (root / "sys/bus/pci/devices").mkdir(parents=True)
            add_panel(root / "sys")
            (root / "proc").mkdir()
            preflight = collect_igpu_eco_preflight(
                "off",
                mux_mode="hybrid",
                machine_exact_match=True,
                kernel_write_ready=True,
                kernel_state={
                    "snapshot": {"supported": (1 << 8) | (1 << 15)},
                    "igpu_eco": {"supported": True},
                },
                sys_root=root / "sys",
                proc_root=root / "proc",
                dev_root=root / "dev",
                euid=0,
            )
            self.assertTrue(preflight["userspace_quiescence_passed"])
            self.assertTrue(preflight["apply_ready"])

    def test_transition_corroboration_rejects_absent_off_and_accepts_active_on(self) -> None:
        with tempfile.TemporaryDirectory() as root_text:
            root = Path(root_text)
            sys_root = root / "sys"
            (sys_root / "bus/pci/devices").mkdir(parents=True)
            missing = igpu_eco_transition_corroboration("off", sys_root=sys_root)
            self.assertFalse(missing["passed"])
            self.assertEqual(missing["observation"], "pci-functions-not-enumerated")
            gpu = sys_root / "bus/pci/devices/0000:01:00.0"
            (gpu / "power").mkdir(parents=True)
            (gpu / "vendor").write_text("0x10de\n", encoding="utf-8")
            (gpu / "class").write_text("0x030000\n", encoding="utf-8")
            (gpu / "power/runtime_status").write_text("active\n", encoding="utf-8")
            (gpu / "power_state").write_text("D0")
            driver = sys_root / "bus/pci/drivers/nvidia"
            driver.mkdir(parents=True)
            (gpu / "driver").symlink_to(driver)
            result = igpu_eco_transition_corroboration("on", sys_root=sys_root)
            self.assertTrue(result["passed"])

    def test_off_requires_all_functions_suspended_in_d3cold(self):
        with tempfile.TemporaryDirectory() as text:
            root = Path(text)
            slot = root / "bus/pci/devices"
            for address in ("0000:01:00.0", "0000:01:00.1"):
                device = slot / address
                (device / "power").mkdir(parents=True)
                (device / "vendor").write_text("0x10de")
                (device / "class").write_text("0x030000" if address.endswith("0") else "0x040300")
                (device / "power/runtime_status").write_text("suspended")
                (device / "power_state").write_text("D3cold")
            result = igpu_eco_transition_corroboration("off", sys_root=root)
            self.assertTrue(result["passed"])
            self.assertFalse(result["physical_power_off_verified"])
            self.assertEqual(nvidia_runtime_pm_status(root)["gpus"][0]["state"], "d3cold")
            audio = slot / "0000:01:00.1"
            for status in ("active", "suspending", "resuming", "unknown"):
                (audio / "power/runtime_status").write_text(status)
                self.assertFalse(igpu_eco_transition_corroboration("off", sys_root=root)["passed"])
            (audio / "power/runtime_status").write_text("suspended")
            for state in ("D0", "D3hot", "unknown"):
                (audio / "power_state").write_text(state)
                self.assertFalse(igpu_eco_transition_corroboration("off", sys_root=root)["passed"])
                self.assertEqual(nvidia_runtime_pm_status(root)["gpus"][0]["state"], "unconfirmed")
            audio.rename(slot / "removed")
            original = {"0000:01:00.0": "nvidia", "0000:01:00.1": "snd_hda_intel"}
            self.assertFalse(igpu_eco_transition_corroboration(
                "off", sys_root=root, original_functions=original)["passed"])
            (slot / "removed").rename(audio)
            (slot / "0000:01:00.0").rename(slot / "removed")
            partial = igpu_eco_transition_corroboration("off", sys_root=root, original_functions=original)
            self.assertEqual(partial["observation"], "pci-functions-changed")
            self.assertEqual([f["pci_address"] for f in partial["slot_functions"]], ["0000:01:00.1"])

    def test_failed_power_off_still_checks_pci_after_lease_end(self):
        before = {"dgpu_power_state": "on", "dgpu_power_raw": 0xaa}
        after = {"dgpu_power_state": "off", "dgpu_power_raw": 0x55}
        ready = {"apply_ready": True, "kernel_state": {"igpu_eco": before},
                 "nvidia_gpus": [{"slot_functions": [{"pci_address": "0000:01:00.0", "driver": "nvidia"}]}]}
        args = argparse.Namespace(acknowledge=cli.IGPU_ECO_TEST_ACKNOWLEDGEMENT, duration=5)
        with patch.object(cli.os, "geteuid", return_value=0), \
             patch.object(cli.signal, "signal"), \
             patch.object(cli, "_igpu_resolved_plan", return_value=({"resolved_target": "on"}, "hybrid")), \
             patch.object(cli, "_igpu_test_preflight", return_value=ready), \
             patch.object(cli, "_igpu_power_source_check", return_value={"blockers": []}), \
             patch.object(cli, "_lease_state", return_value="idle"), \
             patch.object(cli, "_json") as events, \
             patch.object(cli, "Backend") as backend, \
             patch.object(cli, "igpu_eco_state_dict", side_effect=(after, before)), \
             patch.object(cli, "igpu_eco_transition_corroboration", side_effect=(
                 {"passed": False, "reason": "still active"}, {"passed": True})), \
             patch.object(cli.time, "monotonic", side_effect=(0, 5, 6)):
            with self.assertRaisesRegex(cli.HardwareTransactionError, "corroboration failed: still active"):
                cli.command_apply_igpu_eco(args)
        backend.return_value.__enter__.return_value.end_lease.assert_called_once_with()
        self.assertTrue(events.call_args.args[0]["rollback_confirmed"])


if __name__ == "__main__":
    unittest.main()
