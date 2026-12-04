"""Current GNOME user's touchpad policy; never an EC control."""
import os
from gi.repository import Gio

MODES = ("enabled", "disabled", "disabled-on-external-mouse")

class TouchpadControl:
    def __init__(self, settings=None, *, desktop=None):
        self.settings = settings
        self.reason = None
        if settings is not None:
            return
        desktop = os.environ.get("XDG_CURRENT_DESKTOP", "") if desktop is None else desktop
        if "GNOME" not in desktop.upper().split(":"):
            self.reason = "当前桌面不是 GNOME，尚未接入此会话的触控板设置"
            return
        source = Gio.SettingsSchemaSource.get_default()
        schema = source.lookup("org.gnome.desktop.peripherals.touchpad", True) if source else None
        if schema is None or not schema.has_key("send-events"):
            self.reason = "缺少 GNOME 触控板设置"
        else:
            self.settings = Gio.Settings.new_full(schema, None, None)

    def status(self):
        if self.settings is None:
            return {"available": False, "writable": False, "reason": self.reason}
        value = self.settings.get_string("send-events")
        return {"available": value in MODES,
                "writable": value in MODES and self.settings.is_writable("send-events"),
                "mode": value, "source": "gnome-session-policy",
                "input_suppression_verified": False, "ec_synchronized": False}

    def apply(self, mode):
        if mode not in MODES:
            raise ValueError("未知触控板策略")
        if not self.status()["writable"]:
            raise RuntimeError("当前会话不允许更改触控板策略")
        if not self.settings.set_string("send-events", mode):
            raise RuntimeError("触控板策略未被接受")
        state = self.status()
        if state.get("mode") != mode:
            raise RuntimeError("触控板策略回读与请求不一致")
        return state

    def subscribe(self, callback):
        """Watch both external policy edits and session permission changes."""
        settings = self.settings
        handlers = []
        if settings is not None:
            for signal in ("changed::send-events", "writable-changed::send-events"):
                handlers.append(settings.connect(signal, lambda *_: callback(self.status())))
        def unsubscribe():
            for handler in handlers:
                settings.disconnect(handler)
            handlers.clear()
        return unsubscribe
