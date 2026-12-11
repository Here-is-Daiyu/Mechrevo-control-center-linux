"""Independent Fn+F3/F5 adapters; global handling stays in GNOME."""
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
        self.rotation = Adw.ActionRow(title="旋转键 · 打开控制中心")
        self.rotation_button = Gtk.Button(valign=Gtk.Align.CENTER)
        self.rotation_button.connect("clicked", self.toggle_rotation)
        self.rotation.add_suffix(self.rotation_button)
        self.add(self.rotation)
        self.timer = GLib.timeout_add_seconds(3, self.refresh)
        self.refresh()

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
        active, writable, reason = self.control.rotation_status()
        self.rotation.set_subtitle(reason + " · 需要内核提供 KEY_MACRO1")
        self.rotation_button.set_label("解除绑定" if active else "绑定")
        self.rotation_button.set_sensitive(writable)
        return GLib.SOURCE_CONTINUE

    def toggle_rotation(self, _button):
        if self.closed:
            return
        try:
            self.control.set_rotation(not self.control.rotation_status()[0])
        except Exception as error:
            self.notify("旋转键设置未确认：" + str(error))
        self.refresh()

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
