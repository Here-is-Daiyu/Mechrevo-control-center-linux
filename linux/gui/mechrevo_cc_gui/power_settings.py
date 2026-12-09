"""Battery threshold controls and authorized settings transactions."""
from pathlib import Path

from gi.repository import Adw, GLib, Gtk

from . import authorized_helper

HELPER = "/usr/libexec/mechrevo-control-center-power-settings"
BAT0 = Path("/sys/class/power_supply/BAT0/charge_control_end_threshold")
BOOT = Path("/etc/modprobe.d/mechrevo-charge.conf")
AUDIO = Path("/etc/mkinitcpio.conf.d/85-mechrevo-audio.conf")


def apply_setting(args, callback):
    def done(process, result):
        try:
            code, _, err = authorized_helper.read_reply(process, result)
            callback((err or "操作失败") if code else "")
        except (GLib.Error, authorized_helper.HelperInterrupted) as error:
            callback(str(error))
    try:
        authorized_helper.start_helper(HELPER, args, done)
    except GLib.Error as error:
        callback(str(error))


class ChargeGroup(Adw.PreferencesGroup):
    def __init__(self):
        super().__init__(title="充电上限")
        self.current = Adw.ActionRow(title="当前上限", use_markup=False)
        refresh = Gtk.Button(icon_name="view-refresh-symbolic", valign=Gtk.Align.CENTER,
                             tooltip_text="重新读取系统上限")
        refresh.connect("clicked", lambda *_: self.reload())
        self.current.add_suffix(refresh)
        self.add(self.current)
        self.target = Adw.SpinRow.new_with_range(40, 99, 1)
        self.target.set_title("目标上限（%）")
        self.target.set_value(89)
        self.add(self.target)
        self.boot = Adw.SwitchRow(title="开机应用", subtitle="关闭后应用会清除已保存的开机上限")
        self.add(self.boot)
        self.actions = Adw.ActionRow(title="上限设置", use_markup=False)
        for label, clear in (("解除上限", True), ("应用", False)):
            button = Gtk.Button(label=label, valign=Gtk.Align.CENTER)
            if not clear:
                button.add_css_class("suggested-action")
            button.connect("clicked", lambda _, off=clear: self.apply(off))
            self.actions.add_suffix(button)
        self.add(self.actions)
        self.reload()

    def reload(self):
        try:
            self.actual = int(BAT0.read_text())
            saved = BOOT.read_text().strip() if BOOT.exists() else ""
            prefix = "options mechrevo_canglong16x boot_charge_end_threshold="
            boot_value = int(saved.removeprefix(prefix)) if saved else None
            text = "已解除（100%）" if self.actual == 100 else f"{self.actual}%"
            if boot_value is not None:
                text += f" · 开机 {boot_value}%"
            self.current.set_subtitle(text)
            self.boot.set_active(boot_value is not None)
            if 40 <= self.actual < 100:
                self.target.set_value(self.actual)
            available = authorized_helper.helper_available(HELPER)
            self.actions.set_subtitle("" if available else "需要安装配套的授权组件")
        except (OSError, ValueError):
            self.current.set_subtitle("无法读取 BAT0 标准接口或开机配置")
            available = False
        for row in (self.target, self.boot, self.actions):
            row.set_sensitive(available)

    def apply(self, clear):
        value = 100 if clear else int(self.target.get_value())
        remember = "boot" if self.boot.get_active() and not clear else "session"
        self.set_sensitive(False)
        def done(error):
            self.set_sensitive(True)
            self.reload()
            self.actions.set_subtitle(error or "已应用并核对系统读数")
        apply_setting(["charge", str(value), str(self.actual), remember], done)
