import ctypes
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "userspace"))
from mechrevo_cc.backend import Backend, API_VERSION, MCC_IOC_MUX_WAKE_DGPU, MuxWakeRequest
from mechrevo_cc.mux_switch import run_mux_switch


class MuxSequenceTests(unittest.TestCase):
    def test_both_directions_follow_upstream_timing_and_stop_on_every_failure(self):
        common = [("unlock-oem-magic-door", None), ("write-oem-display-mode", None), ("nvram-settle", .8),
            ("postwrite-selector-off", None), ("verify-exact-efi-image", None), ("prereboot-selector-off", None),
            ("prereboot-pipeline-rescan", None), ("prereboot-pipeline-settle", .3),
            ("prereboot-selector-sync-off", None), ("stop-nvidia-services", None), ("prereboot-pci-rescan", None),
            ("prereboot-stabilize", 1.8), ("save-pre-reboot", None)]
        for target in ("hybrid", "dgpu"):
            expected = [("freeze-and-quiesce", None)]
            if target == "hybrid":
                expected += [("prewrite-selector-off", None), ("prewrite-pci-rescan", None), ("prewrite-settle", .3)]
            expected += common
            calls = []
            run_mux_switch(target, lambda *step: calls.append(step))
            self.assertEqual(calls, expected)
            for index in range(len(expected)):
                calls = []
                def fail(*step):
                    calls.append(step)
                    if len(calls) == index + 1:
                        raise OSError("injected operation failure")
                with self.assertRaises(OSError):
                    run_mux_switch(target, fail)
                self.assertEqual(calls, expected[:index + 1])  # No retry, later write or reboot.
        with self.assertRaises(ValueError):
            run_mux_switch("igpu", self.fail)

    def test_backend_sends_only_fixed_wake_with_expected_power_and_zero_reserved(self):
        backend = object.__new__(Backend)
        backend._fd = 123
        with mock.patch("mechrevo_cc.backend.fcntl.ioctl") as ioctl:
            backend.mux_wake_dgpu(0xaa)
            fd, command, request, mutate = ioctl.call_args.args
            self.assertEqual((fd, command, mutate), (123, MCC_IOC_MUX_WAKE_DGPU, False))
            self.assertIsInstance(request, MuxWakeRequest)
            self.assertEqual((request.api_version, request.expected_power_raw), (API_VERSION, 0xaa))
            self.assertEqual(bytes(request.reserved), b"\0" * 3)
            self.assertEqual(ctypes.sizeof(request), 8)
            ioctl.reset_mock()
            for invalid in (0, 1, -1, 256):
                with self.assertRaises(ValueError):
                    backend.mux_wake_dgpu(invalid)
            ioctl.assert_not_called()
