"""Per-user shortcut ownership shared by install, login, UI and uninstall."""
import argparse
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import tempfile

from gi.repository import Gio, GLib
from .session_hotkeys import ACTIONS, DISPLAY_FIELDS, MEDIA, NativeHotkeys, accelerator

STATE_RELATIVE = Path(".local/state/mechrevo-control-center/session-hotkeys.json")


def restore_value(before, applied, current):
    if current == applied:
        return before
    if isinstance(current, list):
        # Shared arrays may acquire unrelated shortcuts after installation.
        added = [value for value in applied if value not in before]
        return [value for value in current if value not in added]
    return current


class ManagedHotkeys:
    def __init__(self, control=None, *, state_file=None):
        self.control = control if control is not None else NativeHotkeys()
        self.state_file = Path(state_file) if state_file else Path.home() / STATE_RELATIVE

    def status(self, action):
        return self.control.status(action)

    @contextmanager
    def _locked(self):
        self.state_file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        lock = self.state_file.with_suffix(".lock")
        with lock.open("a") as stream:
            os.chmod(lock, 0o600)
            fcntl.flock(stream, fcntl.LOCK_EX)
            yield

    def _read(self):
        if not self.state_file.exists():
            return {"schema_version": 1, "actions": [], "keys": {}}
        state = json.loads(self.state_file.read_text())
        if state.get("schema_version") != 1 or not isinstance(state.get("keys"), dict):
            raise RuntimeError("快捷键原值记录损坏，保留设置等待检查")
        return state

    def _save(self, state):
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.state_file.parent,
                                         prefix=".session-hotkeys-", delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(state, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(self.state_file)

    def _targets(self):
        control = self.control
        targets = {}
        for action, (schema, key, _chord) in ACTIONS.items():
            if schema in control.settings:
                targets[action] = (control.settings[schema], key)
        if MEDIA in control.settings:
            targets["control-center-static"] = (control.settings[MEDIA], "control-center-static")
            targets["display-paths"] = (control.settings[MEDIA], "custom-keybindings")
        if control.display_settings is not None:
            for key in DISPLAY_FIELDS:
                targets["display-" + key] = (control.display_settings, key)
        return targets

    def apply(self, action):
        with self._locked():
            return self._apply(action, self._read())

    def _apply(self, action, state):
        from .session_hotkeys import DISPLAY_PATH, accelerator
        before = self.control.status(action)
        if not before["available"] or before["conflicts"]:
            raise RuntimeError(before["reason"])
        if before["configured"]:
            return before  # Existing user bindings are never claimed as ours.
        if not before["writable"]:
            raise RuntimeError(before["reason"])
        expected = {}
        if action == "display":
            expected.update({"display-" + key: value for key, value in DISPLAY_FIELDS.items()})
            expected["display-paths"] = (before["custom_paths"] if DISPLAY_PATH in before["custom_paths"]
                                         else [*before["custom_paths"], DISPLAY_PATH])
            expected["display"] = [value for value in before["bindings"]
                                   if accelerator(value) != accelerator("<Super>p")]
        else:
            expected["touchpad"] = [*before["bindings"], before["accelerator"]]
        targets = self._targets()
        for identifier, after in expected.items():
            settings, key = targets[identifier]
            current = settings.get_value(key).unpack()
            if current == after:
                continue
            old = state["keys"].get(identifier)
            original = restore_value(old["before"], old["after"], current) if old else current
            user = settings.get_user_value(key)
            state["keys"][identifier] = dict(before=original, after=after,
                reset=old["reset"] if old and current == old["after"] else user is None)
        self._save(state)  # Original values survive interruption during configuration.
        try:
            result = self.control.apply(action)
            if action not in state["actions"]:
                state["actions"].append(action)
            self._save(state)
            return result
        finally:
            Gio.Settings.sync()

    def _remove_old_rotation_binding(self, state):
        from .session_hotkeys import ROTATION_FIELDS, ROTATION_PATH
        custom = self.control.rotation_settings
        media = self.control.settings.get(MEDIA)
        if custom is None or media is None:
            return
        fields = {key: custom.get_string(key) for key in ROTATION_FIELDS}
        paths = list(media.get_strv("custom-keybindings"))
        if ROTATION_PATH in paths and fields in (ROTATION_FIELDS, {**ROTATION_FIELDS, "binding": "0x298"}):
            if not media.set_strv("custom-keybindings", [p for p in paths if p != ROTATION_PATH]):
                raise RuntimeError("无法解除旧版旋转键绑定")
        key = "control-center-static"
        if key in state["keys"]:
            mutter = self.control.settings.get("org.gnome.mutter.keybindings")
            if mutter is not None:
                bindings = list(mutter.get_strv("rotate-monitor"))
                if "0xbf" in bindings and not mutter.set_strv("rotate-monitor", [v for v in bindings if v != "0xbf"]):
                    raise RuntimeError("无法解除旧版旋转动作")
            if not media.get_strv(key):
                media.reset(key)
            del state["keys"][key]
            self._save(state)
        Gio.Settings.sync()

    def configure(self):
        with self._locked():
            state = self._read()
            self._remove_old_rotation_binding(state)
            results = {}
            for action in ACTIONS:
                # Login and upgrade respect later user edits, rather than replaying settings.
                if action in state["actions"]:
                    results[action] = self.control.status(action)
                else:
                    try:
                        results[action] = self._apply(action, state)
                    except Exception as error:
                        results[action] = {"error": str(error)}
            return results

    def adopt_touchpad_report(self, report_file):
        """Migrate the one manually configured pre-package binding using its saved baseline."""
        report = json.loads(Path(report_file).read_text())
        before = report["before"]["touchpad"]["bindings"]
        after = report["after"]["touchpad"]["bindings"]
        if after != [*before, ACTIONS["touchpad"][2]]:
            raise RuntimeError("旧报告不是本项目追加的触摸板绑定")
        with self._locked():
            state = self._read()
            if "touchpad" in state["keys"]:
                return
            settings, key = self._targets()["touchpad"]
            if list(settings.get_strv(key)) != after:
                raise RuntimeError("当前绑定与旧报告不一致，不能接管原值")
            state["keys"]["touchpad"] = dict(before=before, after=after, reset=False)
            if "touchpad" not in state["actions"]:
                state["actions"].append("touchpad")
            self._save(state)

    def restore(self):
        if not self.state_file.exists():
            return {"status": "NOT_OWNED"}
        with self._locked():
            state = self._read()
            targets = self._targets()
            pending, preserved = {}, []
            display_edited = any(identifier in state["keys"] and
                targets[identifier][0].get_value(targets[identifier][1]).unpack() != state["keys"][identifier]["after"]
                for identifier in ("display-name", "display-command", "display-binding") if identifier in targets)
            # Remove our custom path before returning Super+P to its original native action.
            order = sorted(state["keys"], key=lambda key: (key != "display-paths", key == "display"))
            for identifier in order:
                entry = state["keys"][identifier]
                try:
                    if display_edited and (identifier.startswith("display-") or
                            (identifier == "display" and self.control.display_settings is not None
                             and accelerator(self.control.display_settings.get_string("binding")) == accelerator("<Super>p"))):
                        preserved.append(identifier)
                        continue  # User has taken over this standalone, runtime-free entry.
                    settings, key = targets[identifier]
                    current = settings.get_value(key).unpack()
                    value = restore_value(entry["before"], entry["after"], current)
                    if current != entry["after"]:
                        preserved.append(identifier)
                    if value != current:
                        if not settings.is_writable(key):
                            raise RuntimeError("setting locked")
                        if current == entry["after"] and entry["reset"]:
                            settings.reset(key)
                        elif not settings.set_value(key, GLib.Variant("as" if isinstance(value, list) else "s", value)):
                            raise RuntimeError("setting rejected")
                        if settings.get_value(key).unpack() != value:
                            raise RuntimeError("readback mismatch")
                except Exception as error:
                    pending[identifier] = dict(entry, error=str(error))
            Gio.Settings.sync()
            if pending:
                state["keys"] = pending
                self._save(state)
                raise RuntimeError("部分绑定清理未确认，已保留原值记录")
            self.state_file.unlink()
            return {"status": "RESTORED", "preserved_user_edits": preserved}


def _main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("configure", "restore"))
    parser.add_argument("--adopt-touchpad-report", type=Path,
                        help="migrate the saved pre-package touchpad baseline once")
    args = parser.parse_args()
    if args.operation == "configure":
        connection = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        owner = connection.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus",
            "org.freedesktop.DBus", "NameHasOwner", GLib.Variant("(s)", ("org.gnome.Shell",)),
            None, Gio.DBusCallFlags.NO_AUTO_START, 3000, None).unpack()[0]
        if not owner:
            print("SKIPPED: no active GNOME session")
            return 0
    # Restore also works in a private bus after the graphical session has ended.
    control = ManagedHotkeys(NativeHotkeys(desktop="GNOME"))
    try:
        if args.adopt_touchpad_report:
            if args.operation != "configure":
                parser.error("adoption is only available while configuring")
            control.adopt_touchpad_report(args.adopt_touchpad_report)
        result = control.configure() if args.operation == "configure" else control.restore()
    except Exception as error:
        print(json.dumps({"status": "FAILED", "error": str(error)}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 1 if any(isinstance(value, dict) and "error" in value for value in result.values()) else 0


def main():
    if os.environ.get("XDG_RUNTIME_DIR"):
        return _main()
    with tempfile.TemporaryDirectory(prefix="mechrevo-hotkey-session-") as runtime:
        os.environ["XDG_RUNTIME_DIR"] = runtime
        return _main()


if __name__ == "__main__":
    raise SystemExit(main())
