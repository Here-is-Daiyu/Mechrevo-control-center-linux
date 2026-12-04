import importlib.machinery
import importlib.util
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from gi.repository import Gio
from mechrevo_cc_gui.hotkey_lifecycle import ManagedHotkeys, STATE_RELATIVE
from mechrevo_cc_gui.session_hotkeys import ACTIONS, DISPLAY_PATH, MEDIA, NativeHotkeys


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        source = Gio.SettingsSchemaSource.get_default()
        backend = Gio.memory_settings_backend_new()
        self.settings = {schema: Gio.Settings.new_full(source.lookup(schema, True), backend, None)
                         for schema in (ACTIONS["display"][0], MEDIA)}
        self.custom = Gio.Settings.new_full(source.lookup(MEDIA + ".custom-keybinding", True), backend, DISPLAY_PATH)
        self.native = NativeHotkeys(self.settings, display_settings=self.custom)
        self.managed = ManagedHotkeys(self.native, state_file=Path(self.directory.name) / "ownership.json")
        program = patch("mechrevo_cc_gui.session_hotkeys.shutil.which", return_value="/usr/bin/gnome-control-center")
        program.start()
        self.addCleanup(program.stop)

    def values(self):
        return {name: settings.get_value(key).unpack() for name, (settings, key) in self.managed._targets().items()}

    def test_install_upgrade_remove_restore_original_values_and_default_inheritance(self):
        before = self.values()
        results = self.managed.configure()
        self.assertTrue(all(value["configured"] for value in results.values()))
        self.managed.configure()
        self.assertEqual(self.managed.restore()["status"], "RESTORED")
        self.assertEqual(self.values(), before)
        self.assertIsNone(self.settings[MEDIA].get_user_value("touchpad-toggle"))
        self.assertIsNone(self.custom.get_user_value("command"))
        self.assertFalse(self.managed.state_file.exists())
        self.assertEqual(self.managed.restore()["status"], "NOT_OWNED")

    def test_upgrade_respects_user_edits_and_remove_only_our_array_entries(self):
        self.managed.configure()
        media = self.settings[MEDIA]
        media.set_strv("touchpad-toggle", ["<Control><Super>F24", "<Alt>F24"])
        media.set_strv("custom-keybindings", [DISPLAY_PATH, "/user-added/"])
        display = self.settings[ACTIONS["display"][0]]
        display.set_strv("switch-monitor", ["XF86Display", "<Alt>p"])
        edited = self.values()
        self.managed.configure()
        self.assertEqual(self.values(), edited)
        self.managed.restore()
        self.assertEqual(media.get_strv("touchpad-toggle"), ["<Alt>F24"])
        self.assertEqual(media.get_strv("custom-keybindings"), ["/user-added/"])
        self.assertEqual(display.get_strv("switch-monitor"), ["XF86Display", "<Alt>p"])

    def test_user_takeover_of_display_entry_keeps_working_and_unowned_bindings_stay(self):
        self.settings[MEDIA].set_strv("touchpad-toggle", ["<Control><Super>F24"])
        self.managed.configure()
        self.custom.set_string("command", "user-command")
        self.managed.restore()
        self.assertEqual(self.custom.get_string("command"), "user-command")
        self.assertIn(DISPLAY_PATH, self.settings[MEDIA].get_strv("custom-keybindings"))
        self.assertNotIn("<Super>p", self.settings[ACTIONS["display"][0]].get_strv("switch-monitor"))
        self.assertEqual(self.settings[MEDIA].get_strv("touchpad-toggle"), ["<Control><Super>F24"])


class PackageHookTests(unittest.TestCase):
    def load_helper(self):
        helper = Path(__file__).resolve().parents[2] / "packaging/mechrevo-control-center-package-hotkeys"
        loader = importlib.machinery.SourceFileLoader("package_hotkeys", str(helper))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        module = importlib.util.module_from_spec(spec)
        # The extensionless installed helper is executable source, not an import package.
        with patch("sys.dont_write_bytecode", True):
            loader.exec_module(module)
        return helper, module

    def test_offline_uninstall_runs_cleanup_as_owner_on_a_private_bus(self):
        helper, module = self.load_helper()
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory) / STATE_RELATIVE
            state.parent.mkdir(parents=True)
            state.write_text("{}")
            account = SimpleNamespace(pw_uid=10001, pw_dir=directory, pw_name="fixture")
            with patch.object(module.os, "geteuid", return_value=0), \
                 patch.object(module.pwd, "getpwall", return_value=[account]), \
                 patch.object(module.Path, "is_socket", return_value=False), \
                 patch.object(module.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run, \
                 patch("sys.argv", [str(helper), "restore"]):
                self.assertEqual(module.main(), 0)
                command = run.call_args.args[0]
                self.assertEqual(command[:4], ["/usr/bin/runuser", "--user", "fixture", "--"])
                self.assertIn("/usr/bin/dbus-run-session", command)
                self.assertEqual(command[-1], "restore")
                self.assertNotIn("DBUS_SESSION_BUS_ADDRESS", run.call_args.kwargs["env"])

    def test_install_only_runs_for_human_sessions_and_leaves_greeter_alone(self):
        helper, module = self.load_helper()
        accounts = [SimpleNamespace(pw_uid=120, pw_dir="/var/lib/gdm", pw_name="gdm"),
                    SimpleNamespace(pw_uid=10001, pw_dir="/home/fixture", pw_name="fixture")]
        with patch.object(module.os, "geteuid", return_value=0), \
             patch.object(module.pwd, "getpwall", return_value=accounts), \
             patch.object(module.Path, "is_socket", return_value=True), \
             patch.object(module.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run, \
             patch("sys.argv", [str(helper), "configure"]):
            self.assertEqual(module.main(), 0)
            self.assertEqual(run.call_count, 1)
            self.assertEqual(run.call_args.args[0][:4], ["/usr/bin/runuser", "--user", "fixture", "--"])
            self.assertEqual(run.call_args.args[0][-1], "configure")
