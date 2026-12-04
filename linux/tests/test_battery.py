import ctypes
import errno
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

LINUX = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LINUX / "userspace"))

from mechrevo_cc.backend import API_VERSION, ChargeDiagnostics, Backend, MCC_IOC_GET_CHARGE_DIAGNOSTICS
from mechrevo_cc.battery import collect_battery_diagnostics, decode_charge_diagnostics
from mechrevo_cc.status import _battery
from test_kernel_contract import function_body, KERNEL_SOURCE


class BatteryTests(unittest.TestCase):
    def test_candidate_flags_sentinels_and_zero_are_not_success(self):
        state = ChargeDiagnostics(api_version=API_VERSION, project_id=0x1A,
                                  activation_raw=0x26, health_support_raw=8,
                                  health_raw=0x20, upper_raw=0xBC, lower_raw=55)
        result = decode_charge_diagnostics(state)
        self.assertEqual(result["candidate"]["upper_percent"], 60)
        self.assertTrue(result["candidate"]["upper_reached_bit7"])
        self.assertEqual(result["candidate"]["health_mode"], "stationary")
        current = decode_charge_diagnostics(state)
        self.assertEqual(current["raw"]["lower_raw"], 55)
        self.assertIsNone(current["candidate"]["lower_percent"])
        for raw in (0, 0xFF, 0x7F):
            state.upper_raw = state.lower_raw = raw
            state.activation_raw = state.health_raw = state.health_support_raw = 0xFF
            result = decode_charge_diagnostics(state)
            self.assertTrue(all(value is None for key, value in result["candidate"].items()
                                if key != "upper_reached_bit7"))
        state.project_id = 0
        with self.assertRaises(ValueError): decode_charge_diagnostics(state)

    def test_old_module_and_identity_mismatch_keep_standard_data(self):
        with patch("mechrevo_cc.battery.machine_status", return_value={"exact_match": False}) as machine, \
             patch("mechrevo_cc.battery._battery", return_value={"available": True}) as standard, \
             patch("mechrevo_cc.battery.Backend") as backend:
            result = collect_battery_diagnostics()
            backend.assert_not_called()
            self.assertEqual(result["ec"]["reason"], "machine-mismatch")
            machine.return_value = {"exact_match": True}
            backend.return_value.__enter__.return_value.charge_diagnostics.side_effect = OSError(errno.ENOTTY, "old module")
            result = collect_battery_diagnostics()
            backend.assert_called_once_with(writable=False)
            self.assertEqual(result["ec"]["reason"], "module-update-required")
            self.assertEqual(result["standard"], standard.return_value)
            self.assertFalse(result["charge_limit_verified"])

    def test_standard_telemetry_preserves_units_and_missing_fields(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); bat = root / "BAT0"; bat.mkdir()
            for name, value in {"type": "Battery", "status": "Not charging", "capacity": "60",
                                "current_now": "0", "energy_now": "48048000", "energy_full": "80080000"}.items():
                (bat / name).write_text(value)
            ac = root / "AC0"; ac.mkdir()
            (ac / "type").write_text("Mains"); (ac / "online").write_text("1")
            status = _battery(root)
            self.assertEqual(status["power_sources"], [{"name": "AC0", "type": "Mains", "online": "1"}])
            result = status["batteries"][0]
            self.assertEqual(result["energy_now"], "48048000")
            self.assertEqual(result["current_now"], "0")
            self.assertIsNone(result["power_now"])
            self.assertIsNone(result["charge_control_end_threshold"])

    def test_readonly_ioctl_decodes_real_ctypes_and_rejects_wrong_abi(self):
        self.assertEqual(ctypes.sizeof(ChargeDiagnostics), 32)
        backend = Backend.__new__(Backend); backend._fd = 42
        def read(fd, command, value, mutate):
            self.assertEqual((fd, command, mutate), (42, MCC_IOC_GET_CHARGE_DIAGNOSTICS, True))
            value.api_version = API_VERSION
        with patch("mechrevo_cc.backend.fcntl.ioctl", side_effect=read):
            self.assertEqual(backend.charge_diagnostics().api_version, API_VERSION)
        with patch("mechrevo_cc.backend.fcntl.ioctl"):
            with self.assertRaises(RuntimeError): backend.charge_diagnostics()

    def test_production_reader_fixed_addresses_and_each_read_failure(self):
        # Compile the actual reader with a transport that has no write function.
        defines = "\n".join(line for line in KERNEL_SOURCE.splitlines() if line.startswith("#define EC_"))
        source = '''
#include <assert.h>
#include <errno.h>
#include <stdint.h>
#include <string.h>
#include "mechrevo_canglong16x_uapi.h"
typedef uint8_t u8; typedef uint16_t u16;
#define ARRAY_SIZE(a) (sizeof(a) / sizeof((a)[0]))
#define MCC_EXPECTED_PROJECT_ID 0x1a
struct mcc_device { int unused; };
static int reads, fail_at, wrong_project;
static int mcc_ec_read(struct mcc_device *d, u16 off, u8 *value) {
    (void)d;
    assert(off == EC_PROJECT_ID || off == EC_CHARGE_ACTIVATION ||
           off == EC_HEALTH_SUPPORT || off == EC_BATTERY_HEALTH ||
           off == EC_CHARGE_UPPER || off == EC_DBD1 ||
           off == EC_PLATFORM_CODE || (off >= EC_ROM_ID_BASE && off < EC_ROM_ID_BASE+14));
    if (++reads == fail_at) return -EIO;
    *value = off == EC_PROJECT_ID ? (wrong_project ? 0 : 0x1a) : off & 255;
    return 0;
}
'''
        body = function_body("mcc_read_charge_diagnostics")
        source = source.replace("struct mcc_device {", defines + "\nstruct mcc_device {")
        source += "static int reader(struct mcc_device *mdev, struct mcc_charge_diagnostics *state) {" + body + "}\n"
        source += '''
int main(void) {
    struct mcc_device d = {0}; struct mcc_charge_diagnostics s;
    memset(&s, 255, sizeof(s));
    assert(!reader(&d, &s) && reads == 21 && s.api_version == MCC_API_VERSION);
    for (unsigned i=0; i<sizeof(s.reserved); i++) assert(s.reserved[i] == 0);
    for (int i=1; i<=21; i++) {
        reads=0; fail_at=i; assert(reader(&d, &s) == -EIO && reads == i);
    }
    reads=fail_at=0; wrong_project=1; assert(reader(&d, &s) == -ENODEV && reads == 7);
}
'''
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); (root / "reader.c").write_text(source)
            subprocess.run(["cc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-Wno-sign-compare",
                            "-I", str(LINUX / "kernel"), str(root / "reader.c"), "-o", str(root / "reader")], check=True)
            subprocess.run([str(root / "reader")], check=True)
