"""On-demand per-core CO controls. No mailbox access during page refresh."""

from pathlib import Path

from .model import connect_visible
from gi.repository import Adw, GLib, Gtk

from mechrevo_cc.curve_optimizer import HELPER, PROFILE, ZERO, parse_core_values, startup_enabled
from .authorized_helper import HelperInterrupted, helper_available, read_reply, start_helper


STARTUP_RECEIPTS = {"enable-startup": "STARTUP_ENABLED", "disable-startup": "STARTUP_DISABLED"}


def core_values(values):
    rows = []
    for start in range(0, len(values), 8):
        offsets = "  ".join(map(str, values[start:start + 8]))
        rows.append(f"Core {start}–{start + 7}　{offsets}")
    return "\n".join(rows)


def operation_message(action, status, stdout, stderr):
    if status:
        if action == "apply" and stdout:
            tag, _, raw = stdout.splitlines()[-1].partition(" ")
            if tag == "RESTORED" and parse_core_values(raw) == ZERO:
                return "应用失败，已确认恢复为零。"
        return stderr or "操作失败，请重新读取。"

    if action in STARTUP_RECEIPTS:
        enabled = action == "enable-startup"
        if stdout != STARTUP_RECEIPTS[action] or startup_enabled() != enabled:
            raise ValueError("startup preference readback mismatch")
        return ""

    tag, raw = stdout.splitlines()[-1].split(" ", 1)
    values = parse_core_values(raw)
    if action == "read" and tag == "BEFORE":
        label = "已读取"
    elif action == "apply" and tag in ("APPLIED", "ALREADY_APPLIED") and values == PROFILE:
        label = "已应用" if tag == "APPLIED" else "已是该方案"
    elif action == "restore" and tag == "RESTORED" and values == ZERO:
        label = "已恢复为零"
    else:
        raise ValueError("unexpected CO readback")
    return label + "\n" + core_values(values)


class CurveOptimizerGroup(Adw.PreferencesGroup):
    def __init__(self, model):
        super().__init__(title="CPU 逐核降压（Curve Optimizer）",
                         description="适用于本机 9955HX。手动应用会立即生效，请先保存工作。")
        self.model = model
        self.busy = False
        self.message = "尚未读取"
        self.startup_message = ""
        self.syncing_switch = False
        target = Adw.ExpanderRow(title="LaoYing 逐核方案", subtitle="16 个物理核 · CO 步数 · 原方案在旧固件取得，新版稳定性待验证")
        target.add_row(Adw.ActionRow(title="目标值", subtitle=core_values(PROFILE), use_markup=False))
        self.add(target)
        self.row = Adw.ActionRow(title="最近一次硬件回读", use_markup=False)
        self.add(self.row)
        self.buttons = []
        for action, label in (("read", "读取"), ("apply", "应用方案"), ("restore", "恢复为零")):
            button = Gtk.Button(label=label, valign=Gtk.Align.CENTER)
            button.connect("clicked", self.activate, action)
            self.row.add_suffix(button)
            self.buttons.append(button)
        self.boot_row = Adw.ActionRow(title="开机后自动应用", use_markup=False)
        self.boot_switch = Gtk.Switch(valign=Gtk.Align.CENTER)
        self.boot_switch.set_name("co-apply-at-boot")
        self.boot_switch.connect("state-set", self.set_startup)
        self.boot_row.add_suffix(self.boot_switch)
        self.boot_row.set_activatable_widget(self.boot_switch)
        self.add(self.boot_row)
        connect_visible(self, model, lambda _summary: self.refresh())
        self.refresh()

    def refresh(self):
        available = helper_available(HELPER)
        mismatch = not (self.model.payload.get("machine") or {}).get("co_profile_match", False)
        machine_ok = (self.model.payload.get("machine") or {}).get("exact_match", False)
        if mismatch:
            detail = self.message if self.message != "尚未读取" else "逐核控制需要匹配苍龙 X6xR55xY / MRO57。"
        elif not available:
            detail = "需要安装同版日用控制组件和 polkit。"
        else:
            detail = self.message
        self.row.set_subtitle(detail)
        for index, button in enumerate(self.buttons):
            supported = machine_ok if index == 0 else not mismatch
            button.set_sensitive(available and supported and not self.busy)
        try:
            enabled = startup_enabled()
        except (OSError, ValueError):
            enabled = None
        installed = Path("/usr/lib/systemd/system/mechrevo-control-center-co-boot.service").is_file()
        self.syncing_switch = True
        try:
            self.boot_switch.set_state(enabled is True)
            self.boot_switch.set_active(enabled is True)
        finally:
            self.syncing_switch = False
        self.boot_switch.set_sensitive(available and installed and enabled is not None
                                       and (enabled or not mismatch) and not self.busy)
        detail = "从下次开机生效。要立即撤销降压，请点「恢复为零」。"
        if not installed:
            detail = "需要安装支持开机应用的日用控制组件。"
        elif enabled is None:
            detail = "开机配置无法读取。"
        self.boot_row.set_subtitle(self.startup_message or detail)

    def set_startup(self, switch, enabled):
        if self.syncing_switch:
            return False
        self.activate(switch, "enable-startup" if enabled else "disable-startup")
        return True

    def activate(self, button, action):
        if self.busy or not button.get_sensitive():
            return
        self.busy = True
        self.show_message(action, "等待认证或处理…")
        try:
            start_helper(HELPER, [action], self.finished, action)
        except GLib.Error as exc:
            self.busy = False
            self.show_message(action, f"无法启动授权助手：{exc.message}")

    def finished(self, proc, result, action):
        self.busy = False
        try:
            message = operation_message(action, *read_reply(proc, result))
        except HelperInterrupted as exc:
            message = str(exc)
        except (GLib.Error, OSError, ValueError, IndexError):
            message = "无法确认结果，请重新读取。"
        self.show_message(action, message)

    def show_message(self, action, message):
        if action in STARTUP_RECEIPTS:
            self.startup_message = message
        else:
            self.message = message
        self.refresh()
