from types import SimpleNamespace
import unittest
from unittest.mock import patch
from gi.repository import GLib
from mechrevo_cc_gui.session_hotkeys import ACTIONS, DISPLAY_FIELDS, DISPLAY_PATH, MEDIA, NativeHotkeys


class Settings:
    def __init__(self, values):
        self.values = values
        self.writes = []
        self.writable = self.accept = self.readback = True
        self.fail_key = None
        self.props = SimpleNamespace(settings_schema=SimpleNamespace(
            list_keys=lambda: list(self.values), has_key=lambda key: key in self.values))

    def get_strv(self, key): return list(self.values[key])
    def get_string(self, key): return self.values[key]
    def get_value(self, key): return GLib.Variant("s" if isinstance(self.values[key], str) else "as", self.values[key])
    def is_writable(self, key): return self.writable
    def set_strv(self, key, value):
        self.writes.append((key, value))
        if self.accept and self.readback and key != self.fail_key:
            self.values[key] = value
        return self.accept and key != self.fail_key
    set_string = set_strv


class NativeHotkeyTests(unittest.TestCase):
    def setUp(self):
        self.display = Settings({"switch-monitor": ["<Super>p", "XF86Display"]})
        self.touchpad = Settings({"touchpad-toggle": ["XF86TouchpadToggle"], "custom-keybindings": ["/existing/"]})
        self.custom = Settings({key: "" for key in DISPLAY_FIELDS})
        program = patch("mechrevo_cc_gui.session_hotkeys.shutil.which", return_value="/usr/bin/gnome-control-center")
        program.start()
        self.addCleanup(program.stop)
        self.control = NativeHotkeys({ACTIONS["display"][0]: self.display, MEDIA: self.touchpad},
                                     display_settings=self.custom)

    def test_separate_display_handler_preserves_other_shortcuts_and_is_idempotent(self):
        self.assertTrue(self.control.apply("display")["configured"])
        self.assertEqual(self.display.values["switch-monitor"], ["XF86Display"])
        self.assertEqual(self.touchpad.values["custom-keybindings"], ["/existing/", DISPLAY_PATH])
        self.assertEqual(self.custom.values, DISPLAY_FIELDS)
        counts = [len(settings.writes) for settings in [self.display, self.touchpad, self.custom]]
        self.control.apply("display")
        self.assertEqual(counts, [len(settings.writes) for settings in [self.display, self.touchpad, self.custom]])

    def test_touchpad_setup_preserves_other_bindings(self):
        result = self.control.apply("touchpad")
        self.assertEqual(result["bindings"], ["XF86TouchpadToggle", "<Control><Super>F24"])
        self.assertFalse(result["physical_verified"])
        self.control.apply("touchpad")
        self.assertEqual(len(self.touchpad.writes), 1)

    def test_display_failure_restores_only_our_completed_changes(self):
        self.display.fail_key = "switch-monitor"
        with self.assertRaisesRegex(RuntimeError, "已恢复"):
            self.control.apply("display")
        self.assertEqual(self.custom.values, {key: "" for key in DISPLAY_FIELDS})
        self.assertEqual(self.touchpad.values["custom-keybindings"], ["/existing/"])
        self.assertEqual(self.display.values["switch-monitor"], ["<Super>p", "XF86Display"])
        self.custom.values["command"] = "user-command"
        with self.assertRaisesRegex(RuntimeError, "占用"):
            self.control.apply("display")
        self.assertEqual(self.custom.values["command"], "user-command")

    def test_binding_aliases_are_idempotent_and_conflicting_actions_block(self):
        self.touchpad.values["touchpad-toggle"] = ["<Super><Primary>F24"]
        self.control.apply("touchpad")
        self.assertEqual(self.touchpad.writes, [])
        self.touchpad.values["other-action"] = ["<Ctrl><Mod4>F24"]
        with self.assertRaisesRegex(RuntimeError, "占用"):
            self.control.apply("touchpad")
        self.assertEqual(self.touchpad.writes, [])

    def test_locked_and_unconfirmed_changes_are_not_reported_as_success(self):
        self.touchpad.writable = False
        with self.assertRaises(RuntimeError): self.control.apply("touchpad")
        self.assertEqual(self.touchpad.writes, [])
        self.touchpad.writable = True
        self.touchpad.accept = False
        with self.assertRaisesRegex(RuntimeError, "接受"): self.control.apply("touchpad")
        self.touchpad.accept = True
        self.touchpad.readback = False
        with self.assertRaisesRegex(RuntimeError, "回读"): self.control.apply("touchpad")

    def test_external_change_is_observed_and_non_gnome_never_writes(self):
        self.touchpad.values["touchpad-toggle"] = ["<Super><Control>F24"]
        self.assertTrue(self.control.status("touchpad")["configured"])
        self.touchpad.values["touchpad-toggle"] = []
        self.assertFalse(self.control.status("touchpad")["configured"])
        control = NativeHotkeys(desktop="KDE")
        with self.assertRaises(RuntimeError): control.apply("display")
        self.assertFalse(control.status("touchpad")["available"])


if __name__ == "__main__":
    unittest.main()
