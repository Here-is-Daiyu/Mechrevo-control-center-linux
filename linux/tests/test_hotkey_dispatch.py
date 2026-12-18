import subprocess
import tempfile
import unittest
from pathlib import Path
from test_kernel_contract import function_body


class SharedHotkeyPolicyTests(unittest.TestCase):
    def test_production_notify_expiry_busy_unknown_and_gate_faults(self):
        signatures = {
            "mcc_screen_flip_key": "static unsigned int mcc_screen_flip_key(void)",
            "mcc_screen_flip_gate_restore": "static int mcc_screen_flip_gate_restore(struct mcc_device *mdev)",
            "mcc_screen_flip_gate_enable": "static int mcc_screen_flip_gate_enable(struct mcc_device *mdev)",
            "mcc_screen_flip_payload_decode": "static bool mcc_screen_flip_payload_decode(const union acpi_object *data, u64 *payload)",
            "mcc_screen_flip_payload_valid": "static bool mcc_screen_flip_payload_valid(const union acpi_object *data)",
            "mcc_screen_flip_validation_work": "static void mcc_screen_flip_validation_work(struct work_struct *work)",
            "mcc_light_hint": "static bool mcc_light_hint(struct mcc_device *mdev, u8 expected, u8 scan)",
            "mcc_panel_notify": "static int mcc_panel_notify(struct notifier_block *nb, unsigned long action, void *data)",
            "mcc_screen_flip_notify": "static void mcc_screen_flip_notify(struct wmi_device *wdev, union acpi_object *data)",
        }
        with tempfile.TemporaryDirectory() as directory:
            header = Path(directory) / "hotkey_notify_under_test.h"
            header.write_text("\n".join(signature + " {" + function_body(name) + "}\n"
                                       for name, signature in signatures.items()))
            executable = str(Path(directory) / "hotkey-notify")
            subprocess.run(["cc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-I", directory,
                            str(Path(__file__).with_name("hotkey_notify_harness.c")), "-o", executable], check=True)
            subprocess.run([executable], check=True)

    def test_production_c_routes_and_bounded_unknown_evidence(self):
        source = Path(__file__).with_name("hotkey_dispatch_harness.c")
        with tempfile.TemporaryDirectory() as directory:
            executable = str(Path(directory) / "hotkey-dispatch")
            subprocess.run(["cc", "-std=c11", "-Wall", "-Wextra", "-Werror",
                            str(source), "-o", executable], check=True)
            subprocess.run([executable], check=True)
