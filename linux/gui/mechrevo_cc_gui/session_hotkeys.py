"""Adapt observed Fn chords to GNOME's native global actions, without grabbing input."""
import os
import re
import shutil

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, Gtk

MEDIA = "org.gnome.settings-daemon.plugins.media-keys"
DISPLAY_PATH = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/mechrevo-fn-f3/"
DISPLAY_FIELDS = {"name": "Mechrevo Fn+F3 显示器设置", "command": "gnome-control-center display", "binding": "<Super>p"}
ROTATION_PATH = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/mechrevo-rotation/"
ROTATION_FIELDS = {"name": "机械革命控制中心", "command": "mechrevo-control-center", "binding": "0x298"}
ACTIONS = {
    "display": ("org.gnome.mutter.keybindings", "switch-monitor", "<Super>p"),
    "touchpad": (MEDIA, "touchpad-toggle", "<Control><Super>F24"),
}
SCHEMAS = ("org.gnome.mutter.keybindings", "org.gnome.mutter.wayland.keybindings", "org.gnome.desktop.wm.keybindings",
           "org.gnome.shell.keybindings", "org.gnome.shell.extensions.tiling-assistant", MEDIA)


def accelerator(value):
    # Older GNOME profiles may spell Super as Mod4; modifier order is irrelevant.
    value = re.sub(r"<Mod4>", "<Super>", value, flags=re.I)
    valid, key, modifiers = Gtk.accelerator_parse(value)
    return (Gdk.keyval_to_lower(key), int(modifiers)) if valid else None


class NativeHotkeys:
    def __init__(self, settings=None, *, desktop=None, display_settings=None):
        self.reason = ""
        self.settings = settings
        self.rotation_settings = None
        self.source = None
        self.display_settings = display_settings
        if settings is not None:
            return
        desktop = os.environ.get("XDG_CURRENT_DESKTOP", "") if desktop is None else desktop
        self.settings = {}
        if "GNOME" not in desktop.upper().split(":"):
            self.reason = "当前桌面不是 GNOME，尚未接入原生快捷键"
            return
        self.source = Gio.SettingsSchemaSource.get_default()
        for name in SCHEMAS:
            schema = self.source.lookup(name, True) if self.source else None
            if schema is not None:
                self.settings[name] = Gio.Settings.new_full(schema, None, None)
        custom_schema = self.source.lookup(MEDIA + ".custom-keybinding", True) if self.source else None
        if custom_schema is not None:
            self.rotation_settings = Gio.Settings.new_full(custom_schema, None, ROTATION_PATH)
            self.display_settings = Gio.Settings.new_full(custom_schema, None, DISPLAY_PATH)

    def _inventory(self):
        for name, settings in self.settings.items():
            for key in settings.props.settings_schema.list_keys():
                value = settings.get_value(key)
                if value.get_type_string() == "as" and key != "custom-keybindings":
                    yield name, key, value.unpack()
        media = self.settings.get(MEDIA)
        schema = self.source.lookup(MEDIA + ".custom-keybinding", True) if self.source else None
        if media is not None and schema is not None:
            for path in media.get_strv("custom-keybindings"):
                custom = Gio.Settings.new_full(schema, None, path)
                yield path, "binding", [custom.get_string("binding")]

    def rotation_status(self):
        custom, media = self.rotation_settings, self.settings.get(MEDIA)
        if custom is None or media is None:
            return False, False, self.reason or "GNOME 自定义快捷键不可用"
        paths = media.get_strv("custom-keybindings")
        fields = {key: custom.get_string(key) for key in ROTATION_FIELDS}
        owned = fields == ROTATION_FIELDS
        active = ROTATION_PATH in paths
        if (active or any(fields.values())) and not owned:
            return False, False, "专用快捷键已被手动修改"
        if active:
            return True, media.is_writable("custom-keybindings"), "收到宏键时打开控制中心"
        # Mutter accepts a hexadecimal XKB keycode. Linux KEY_MACRO1 (656)
        # becomes 664 (0x298); GTK's keysym parser does not know XF86Macro1.
        aliases = {"0x298", "xf86macro1"}
        if any(v.strip().lower() in aliases for _, _, values in self._inventory() for v in values):
            return False, False, "宏键已有桌面绑定"
        writable = media.is_writable("custom-keybindings") and all(custom.is_writable(k) for k in fields)
        return False, writable and bool(shutil.which("mechrevo-control-center")), "收到宏键时仅保留键盘涟漪"

    def set_rotation(self, enable):
        active, writable, reason = self.rotation_status()
        if active == enable:
            return
        if not writable:
            raise RuntimeError(reason)
        custom, media = self.rotation_settings, self.settings[MEDIA]
        if enable:
            custom.delay()
            for key, value in ROTATION_FIELDS.items():
                if not custom.set_string(key, value):
                    custom.revert()
                    raise RuntimeError("宏键设置写入失败")
            custom.apply()
            if any(custom.get_string(k) != v for k, v in ROTATION_FIELDS.items()):
                raise RuntimeError("宏键配置回读失败")
        paths = [path for path in media.get_strv("custom-keybindings") if path != ROTATION_PATH]
        if enable:
            paths.append(ROTATION_PATH)
        if not media.set_strv("custom-keybindings", paths) or self.rotation_status()[0] != enable:
            raise RuntimeError("宏键绑定回读失败")

    def _native_status(self, action):
        schema, key, chord = ACTIONS[action]
        settings = self.settings.get(schema)
        state = dict(action=action, schema=schema, key=key, accelerator=chord,
                     available=False, writable=False, configured=False, conflicts=[],
                     bindings=[], reason=self.reason, source="gnome-native-action",
                     physical_verified=False)
        if self.reason:
            return state
        if settings is None or not settings.props.settings_schema.has_key(key):
            state["reason"] = "缺少当前 GNOME 快捷键设置"
            return state
        try:
            wanted = accelerator(chord)
            current = list(settings.get_strv(key))
            conflicts = [name + ":" + other for name, other, values in self._inventory()
                         if (name, other) != (schema, key)
                         and not (action == "display" and name == DISPLAY_PATH)
                         and any(accelerator(value) == wanted for value in values)]
            state.update(available=True, writable=settings.is_writable(key), bindings=current,
                         configured=any(accelerator(value) == wanted for value in current),
                         conflicts=conflicts)
            if conflicts:
                state["reason"] = "组合键被其他系统动作或自定义快捷键占用"
            elif not state["writable"]:
                state["reason"] = "当前会话不允许修改快捷键"
        except Exception as error:
            state.update(available=False, writable=False, reason="快捷键读取失败：" + str(error))
        return state

    def status(self, action):
        state = self._native_status(action)
        if action != "display" or not state["available"]:
            return state
        custom, media = self.display_settings, self.settings.get(MEDIA)
        if custom is None or media is None or not shutil.which("gnome-control-center"):
            state.update(available=False, writable=False, configured=False, reason="缺少 GNOME 显示设置入口")
            return state
        try:
            fields = {key: custom.get_string(key) for key in DISPLAY_FIELDS}
            paths = list(media.get_strv("custom-keybindings"))
            native_bound = state["configured"]
            fields_match = (fields["command"] == DISPLAY_FIELDS["command"]
                            and accelerator(fields["binding"]) == accelerator(DISPLAY_FIELDS["binding"]))
            occupied = any(fields.values()) and not fields_match and fields != {key: "" for key in DISPLAY_FIELDS}
            writable = ((not native_bound or state["writable"])
                        and (DISPLAY_PATH in paths or media.is_writable("custom-keybindings"))
                        and all(custom.is_writable(key) or fields[key] == value
                                for key, value in DISPLAY_FIELDS.items()))
            state.update(custom_path=DISPLAY_PATH, custom=fields, custom_paths=paths,
                         native_configured=native_bound, source="gnome-display-settings-shortcut",
                         configured=fields_match and DISPLAY_PATH in paths and not native_bound,
                         writable=writable)
            if occupied:
                state["conflicts"].append(DISPLAY_PATH)
            state["reason"] = ("组合键或专用入口已被其他设置占用" if state["conflicts"] else
                               "当前会话不允许修改快捷键" if not writable else "")
        except Exception as error:
            state.update(available=False, writable=False, configured=False, reason="显示快捷键读取失败：" + str(error))
        return state

    def _apply_display(self):
        before = self.status("display")
        if not before["available"] or before["conflicts"]:
            raise RuntimeError(before["reason"])
        if before["configured"]:
            return before
        if not before["writable"]:
            raise RuntimeError(before["reason"])
        journal = []

        def write(settings, key, value):
            get = settings.get_strv if isinstance(value, list) else settings.get_string
            set_value = settings.set_strv if isinstance(value, list) else settings.set_string
            old = get(key)
            if old == value:
                return
            if not set_value(key, value):
                raise RuntimeError("显示快捷键设置未被接受")
            journal.append((settings, key, old, value))
            if get(key) != value:
                raise RuntimeError("显示快捷键回读未确认")

        try:
            for key, value in DISPLAY_FIELDS.items():
                write(self.display_settings, key, value)
            write(self.settings[MEDIA], "custom-keybindings",
                  before["custom_paths"] if DISPLAY_PATH in before["custom_paths"] else
                  [*before["custom_paths"], DISPLAY_PATH])
            write(self.settings[before["schema"]], before["key"],
                  [value for value in before["bindings"] if accelerator(value) != accelerator("<Super>p")])
            after = self.status("display")
            if not after["configured"] or after["conflicts"]:
                raise RuntimeError("显示快捷键最终状态未确认")
            return after
        except Exception as error:
            restored = True
            for settings, key, old, expected in reversed(journal):
                get = settings.get_strv if isinstance(old, list) else settings.get_string
                set_value = settings.set_strv if isinstance(old, list) else settings.set_string
                try:
                    restored = (get(key) == expected and set_value(key, old) and get(key) == old) and restored
                except Exception:
                    restored = False
            raise RuntimeError(str(error) + ("；已恢复本次设置" if restored else "；部分设置未恢复，请刷新检查")) from error

    def apply(self, action):
        if action == "display":
            return self._apply_display()
        before = self.status(action)
        if not before["available"] or before["conflicts"]:
            raise RuntimeError(before["reason"])
        if before["configured"]:
            return before  # Do not rewrite an already working native binding.
        if not before["writable"]:
            raise RuntimeError(before["reason"])
        settings = self.settings[before["schema"]]
        expected = [*before["bindings"], before["accelerator"]]
        if not settings.set_strv(before["key"], expected):
            raise RuntimeError("快捷键设置未被接受")
        after = self.status(action)
        if not after["available"] or after["bindings"] != expected or after["conflicts"]:
            raise RuntimeError("快捷键回读未确认；请刷新检查，不自动重试或覆盖其他设置")
        return after


def main():
    """Named session setup; defaults to observation and never changes touchpad policy."""
    import argparse
    import json
    from datetime import datetime, timezone
    from pathlib import Path

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", choices=(*ACTIONS, "all"), help="bind the named native action")
    parser.add_argument("--output", type=Path, help="new evidence file; will not overwrite")
    args = parser.parse_args()
    if args.output and args.output.exists():
        parser.error("output already exists")
    control = NativeHotkeys()
    report = dict(schema_version=1, created_utc=datetime.now(timezone.utc).isoformat(),
                  status="PLAN_ONLY", before={action: control.status(action) for action in ACTIONS},
                  applied={}, hardware_writes=False, input_grab=False, physical_verified=False)
    code = 0
    if args.apply:
        actions = tuple(ACTIONS) if args.apply == "all" else (args.apply,)
        try:
            # Precheck both before making a partial change when --apply all is requested.
            for action in actions:
                state = report["before"][action]
                if not state["available"] or state["conflicts"] or (not state["configured"] and not state["writable"]):
                    raise RuntimeError(action + ": " + state["reason"])
            for action in actions:
                report["applied"][action] = control.apply(action)
            Gio.Settings.sync()
            report["status"] = "CONFIGURED_AWAITING_PHYSICAL_TEST"
        except Exception as error:
            report.update(status="FAILED", error=str(error))
            code = 1
    report["after"] = {action: control.status(action) for action in ACTIONS}
    body = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        with args.output.open("x", encoding="utf-8") as output:
            output.write(body)
    print(body, end="")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
