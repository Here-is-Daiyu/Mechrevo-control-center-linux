"""Finite asynchronous session controls, separate from the EC broker."""
import threading
from gi.repository import Adw, GLib, Gtk


class SessionControlsGroup(Adw.PreferencesGroup):
    def __init__(self, radios):
        super().__init__(title="系统无线开关", description="使用当前用户的系统权限；关闭无线可能中断网络或蓝牙输入设备。")
        self.radios = radios
        self.closed = self.busy = False
        self._dispatch_lock = threading.Lock()
        self.rows, self.buttons, self.states, self.errors = {}, {}, {}, {}
        for kind, title in (("wifi", "Wi-Fi"), ("bluetooth", "蓝牙")):
            row = Adw.ActionRow(title=title, subtitle="正在读取系统状态")
            button = Gtk.Button(label="等待状态", sensitive=False, valign=Gtk.Align.CENTER)
            button.set_name("session-" + kind + "-toggle")
            button.connect("clicked", lambda _button, kind=kind: self._apply(kind))
            row.add_suffix(button)
            self.rows[kind], self.buttons[kind] = row, button
            self.add(row)
        self.refresh_button = Gtk.Button(label="刷新无线状态", valign=Gtk.Align.CENTER)
        self.refresh_button.connect("clicked", lambda *_: self.refresh())
        row = Adw.ActionRow(title="系统状态同步", subtitle="更改后回读；外部变化每三秒同步")
        row.add_suffix(self.refresh_button)
        self.add(row)
        self.timer = GLib.timeout_add_seconds(3, self._tick)
        self.refresh()

    def _render(self):
        for kind, row in self.rows.items():
            state = self.states.get(kind, {})
            enabled = state.get("enabled")
            text = (("当前策略：开启" if enabled else "当前策略：关闭") + " · " + state["source"]
                    if state.get("available") else "无法控制")
            if state.get("reason"):
                text += "；" + state["reason"]
            if kind in self.errors:
                text += "；" + self.errors[kind]
            row.set_subtitle(text)
            self.buttons[kind].set_label("关闭" if enabled else "开启")
            self.buttons[kind].set_sensitive(bool(state.get("available") and state.get("writable"))
                and not (state.get("hardware_blocked") and not enabled) and not self.busy and not self.closed)
        self.refresh_button.set_sensitive(not self.busy and not self.closed)

    def _run(self, work, complete):
        if self.closed or self.busy:
            return
        self.busy = True
        self._render()
        def finish(result, error):
            if not self.closed:
                self.busy = False
                complete(result, error)
                self._render()
            return GLib.SOURCE_REMOVE
        def worker():
            with self._dispatch_lock:
                if self.closed:
                    return
            try:
                result = work()
            except Exception as error:
                GLib.idle_add(finish, None, error)
            else:
                GLib.idle_add(finish, result, None)
        try:
            threading.Thread(target=worker, name="session-controls", daemon=True).start()
        except Exception as error:
            finish(None, error)

    def refresh(self):
        def complete(states, error):
            if error:
                for kind in self.rows:
                    self.states[kind] = {"available": False, "writable": False, "reason": str(error)}
            else:
                for kind, state in states.items():
                    self.states[kind] = state
        self._run(lambda: {kind: self.radios.status(kind) for kind in self.rows}, complete)

    def _apply(self, kind):
        if not self.buttons[kind].get_sensitive():
            return
        state = dict(self.states[kind])
        self.errors.pop(kind, None)
        def complete(result, error):
            if error:
                self.errors[kind] = "切换未确认：" + str(error)
                # Retain the last observed value until a fresh read, never infer success.
                self.states[kind] = {"available": False, "writable": False, "reason": "等待重新读取系统状态"}
            else:
                self.states[kind] = result
        self._run(lambda: self.radios.apply(kind, not state["enabled"], expected_target=state["target"],
                                           expected_identity=state.get("identity")), complete)

    def _tick(self):
        if self.closed:
            return GLib.SOURCE_REMOVE
        self.refresh()
        return GLib.SOURCE_CONTINUE

    def close(self):
        with self._dispatch_lock:
            self.closed = True
        if self.timer is not None:
            GLib.source_remove(self.timer)
            self.timer = None
        self._render()
