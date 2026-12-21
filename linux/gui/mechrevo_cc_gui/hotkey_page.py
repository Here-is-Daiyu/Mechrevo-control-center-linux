"""GNOME shortcuts and the driver's native radio hotkey."""
from pathlib import Path

from .power_settings import apply_setting
from gi.repository import Adw, GLib, Gtk


class NativeHotkeysGroup(Adw.PreferencesGroup):
    def __init__(self, control, notify):
        super().__init__(title="系统快捷键",
                         description="绑定保存在 GNOME，关闭窗口后继续生效。")
        self.control, self.notify = control, notify
        self.rows, self.buttons = {}, {}
        self.closed = False
        for action, title in (("display", "Fn+F3 · 显示器设置"),
                              ("touchpad", "Fn+F5 · 触摸板开关")):
            row = Adw.ActionRow(title=title)
            button = Gtk.Button(label="适配", valign=Gtk.Align.CENTER)
            button.set_name("native-hotkey-" + action)
            button.connect("clicked", lambda _button, action=action: self.apply(action))
            row.add_suffix(button)
            self.rows[action], self.buttons[action] = row, button
            self.add(row)
        self.radio = Adw.ActionRow(title="Fn+F4 · 飞行模式", icon_name="airplane-mode-symbolic")
        self.add(self.radio)
        self.dispatch = Adw.ActionRow(title="接管 EC 快捷键消息")
        self.dispatch_button = Gtk.Button(valign=Gtk.Align.CENTER)
        self.dispatch_button.connect("clicked", self.toggle_dispatch)
        self.dispatch.add_suffix(self.dispatch_button)
        self.add(self.dispatch)
        self.dispatch_pending = False
        self.dispatch_active = None
        self.timer = None
        self.refresh()
        self.timer = GLib.timeout_add_seconds(3, self.refresh)

    def refresh(self):
        if self.closed:
            return GLib.SOURCE_REMOVE
        for action, row in self.rows.items():
            state = self.control.status(action)
            ready = state["configured"] and not state["conflicts"]
            shortcut = "Super+P" if action == "display" else "Super+Ctrl+F24"
            row.set_subtitle(state["reason"] or shortcut)
            self.buttons[action].set_label("已适配" if ready else "适配")
            self.buttons[action].set_sensitive(bool(state["available"] and state["writable"]
                                                   and not ready and not state["conflicts"]))
        root = Path("/sys/class/misc/mechrevo-canglong16x/device")
        try:
            raw = (root / "ec_dispatch").read_text().strip()
        except OSError:
            raw = ""
        try:
            radio = "rfkill=1" in (root / "shared_hotkey_state").read_text().split()
        except OSError:
            radio = False
        self.radio.set_subtitle(
            "已启用标准无线键，由桌面切换飞行模式" if raw == "1" and radio else
            "接管 EC 快捷键消息后可用" if raw == "0" else
            "当前内核未报告支持，请检查日用控制模块"
        )
        self.dispatch_active = {"1": True, "0": False}.get(raw)
        self.dispatch.set_subtitle({"1": "旋转键发送宏键，性能键切换档位，Fn+F6/F7 使用灯光页的步进",
                                    "0": "固件处理快捷键消息，键盘调光使用固件档位"}.get(raw, "需要支持此开关的日用内核模块"))
        self.dispatch_button.set_label("关闭接管" if raw == "1" else "启用接管")
        self.dispatch_button.set_sensitive(self.dispatch_active is not None and not self.dispatch_pending)
        return GLib.SOURCE_CONTINUE

    def toggle_dispatch(self, _button):
        if self.closed or self.dispatch_pending or self.dispatch_active is None:
            return
        self.dispatch_pending = True
        self.dispatch_button.set_sensitive(False)

        def done(error):
            self.dispatch_pending = False
            if not self.closed:
                if error:
                    self.notify("EC 消息分发设置失败：" + error)
                self.refresh()

        apply_setting(["ec-dispatch", "0" if self.dispatch_active else "1"], done)

    def apply(self, action):
        if self.closed or not self.buttons[action].get_sensitive():
            return
        try:
            self.control.apply(action)
        except Exception as error:
            self.notify("快捷键适配未确认：" + str(error))
        else:
            self.notify("快捷键已绑定")
        self.refresh()

    def close(self):
        self.closed = True
        if self.timer is not None:
            GLib.source_remove(self.timer)
            self.timer = None
        for button in self.buttons.values():
            button.set_sensitive(False)
