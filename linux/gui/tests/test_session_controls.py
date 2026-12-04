import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from mechrevo_cc_gui.session_controls import SessionRadios, NM, BLUEZ, NM_PATH, WIFI_PERMISSION
from mechrevo_cc_gui.ui_preferences import UiPreferences


class RadiosFixture(SessionRadios):
    def __init__(self):
        self.wifi = False
        self.hardware = True
        self.permission = "yes"
        self.adapters = {"/org/bluez/hci0": {BLUEZ + ".Adapter1": {"Powered": False, "Address": "12:34:56:78:9A:BC"}}}
        self.writes = []
        self.readback = True
    def _call(self, destination, path, interface, method, arguments=None, *, write=False):
        args = arguments.unpack() if arguments else ()
        if method == "GetAll":
            if path == NM_PATH:
                return ({"WirelessEnabled": self.wifi, "WirelessHardwareEnabled": self.hardware},)
            return ({"DeviceType": 2},)
        if method == "GetDevices": return (["/org/freedesktop/NetworkManager/Devices/1"],)
        if method == "GetPermissions": return ({WIFI_PERMISSION: self.permission},)
        if method == "GetManagedObjects": return (self.adapters,)
        if method == "Set":
            self.writes.append((destination, path, args, write))
            if self.readback:
                if destination == NM: self.wifi = args[2]
                else: self.adapters[path][BLUEZ + ".Adapter1"]["Powered"] = args[2]
            return ()
        raise AssertionError((destination, path, method))


class SessionControlTests(unittest.TestCase):
    def test_status_never_writes_and_explicit_wifi_change_reads_back(self):
        radios = RadiosFixture()
        self.assertFalse(radios.status("wifi")["enabled"])
        self.assertEqual(radios.writes, [])
        state = radios.apply("wifi", True, expected_target=NM_PATH)
        self.assertTrue(state["enabled"])
        self.assertEqual(len(radios.writes), 1)
        self.assertTrue(radios.writes[0][3])
        radios.apply("wifi", True, expected_target=NM_PATH)
        self.assertEqual(len(radios.writes), 1)

    def test_hardware_block_and_denied_permission_prevent_write(self):
        radios = RadiosFixture()
        radios.hardware = False
        with self.assertRaisesRegex(RuntimeError, "硬件无线"):
            radios.apply("wifi", True, expected_target=NM_PATH)
        radios.hardware = True
        radios.permission = "no"
        with self.assertRaisesRegex(RuntimeError, "权限"):
            radios.apply("wifi", True, expected_target=NM_PATH)
        self.assertEqual(radios.writes, [])

    def test_multi_adapter_and_hotplug_do_not_switch_arbitrary_controller(self):
        radios = RadiosFixture()
        radios.adapters["/org/bluez/hci1"] = {BLUEZ + ".Adapter1": {"Powered": False, "Address": "12:34:56:78:9A:BC"}}
        self.assertFalse(radios.status("bluetooth")["writable"])
        with self.assertRaises(RuntimeError): radios.apply("bluetooth", True, expected_target="/org/bluez/hci0", expected_identity="12:34:56:78:9A:BC")
        del radios.adapters["/org/bluez/hci0"]
        with self.assertRaisesRegex(RuntimeError, "设备已变化"):
            radios.apply("bluetooth", True, expected_target="/org/bluez/hci0", expected_identity="12:34:56:78:9A:BC")
        self.assertEqual(radios.writes, [])
        # Reusing hci0 after hotplug must not target a different adapter.
        radios.adapters = {"/org/bluez/hci0": {BLUEZ + ".Adapter1": {"Powered": False, "Address": "AA:BB:CC:DD:EE:FF"}}}
        with self.assertRaisesRegex(RuntimeError, "设备已变化"):
            radios.apply("bluetooth", True, expected_target="/org/bluez/hci0", expected_identity="12:34:56:78:9A:BC")
        self.assertEqual(radios.writes, [])

    def test_bluetooth_power_readback_and_unknown_result_never_replays(self):
        radios = RadiosFixture()
        self.assertTrue(radios.apply("bluetooth", True, expected_target="/org/bluez/hci0", expected_identity="12:34:56:78:9A:BC")["enabled"])
        radios.readback = False
        with self.assertRaisesRegex(RuntimeError, "最终状态未确认"):
            radios.apply("bluetooth", False, expected_target="/org/bluez/hci0", expected_identity="12:34:56:78:9A:BC")
        self.assertEqual(len(radios.writes), 2)

    def test_invalid_requests_never_write(self):
        radios = RadiosFixture()
        for kind, enabled in (("camera", True), ("wifi", 1), ("bluetooth", "yes")):
            with self.assertRaises(ValueError): radios.apply(kind, enabled, expected_target=NM_PATH)
        self.assertEqual(radios.writes, [])

    def test_preferences_are_explicit_and_persist_between_instances(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "ui.json"
            preferences = UiPreferences(path)
            self.assertFalse(path.exists())
            preferences.set("desktop_notifications", True)
            self.assertTrue(UiPreferences(path).values["desktop_notifications"])
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_failed_preference_save_retains_last_confirmed_state(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "ui.json"
            preferences = UiPreferences(path)
            with mock.patch("mechrevo_cc_gui.ui_preferences.os.replace", side_effect=OSError("full")):
                with self.assertRaises(OSError): preferences.set("state_notifications", False)
            self.assertTrue(preferences.values["state_notifications"])
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_unknown_or_corrupt_config_is_not_silently_replaced(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "ui.json"
            for data in ("{broken", json.dumps({"schema_version": 99}),
                         json.dumps({"schema_version": 1, "state_notifications": "yes", "desktop_notifications": False})):
                path.write_text(data)
                preferences = UiPreferences(path)
                self.assertIsNotNone(preferences.error)
                with self.assertRaises(RuntimeError): preferences.set("state_notifications", False)
                self.assertEqual(path.read_text(), data)
