"""Live service state, scoped verification notes and opt-in hardware previews."""

import json
from collections.abc import Mapping

from gi.repository import Adw, Gio, GLib, GObject, Gtk

from .power_settings import AUDIO, apply_setting
from . import authorized_helper
from .model import capability_view, connect_visible, feature_rows
from .ui_text import capability_subtitle_zh, feature_title, reason_text, status_text


# These are evidence summaries for this model, not live availability flags.
LOCAL_RESULTS = (
    ("混合输出 ↔ 独显直连", "双向重启后已确认显示路线；不包含运行时独显断电。"),
    ("Fn 快捷键与键盘涟漪", "Fn+F3 打开 GNOME 显示器设置，Fn+F5 切换触摸板；Fn 调光后，非零亮度下涟漪实测正常。"),
    ("旋转键与未知信号", "短时旋转链已验证；与原厂性能键共存的常驻方案待验证。0xAB / 0xC7 仅记录。"),
    ("高能狂暴／静音狂暴", "已确认原厂子模式和独立 OC 开关；本机 Linux 尚未验证子模式切换。"),
    ("NVIDIA 频率偏移", "核心写入和恢复成功，但多个性能档回读同一值。显存尚未试写。"),
    ("CPU 逐核降压", "LaoYing 已确认 2026-12-16 方案。该方案的 Linux 开机回读、手动恢复和负载稳定性待验证。"),
    ("电池充电上限", "MRO57 已确认在 89% 停充，解除上限后恢复充电。"),
    ("A 面 Logo 拔电失光", "配置保持原值时也可能失光；实测手动调亮度可重新点亮，自动恢复待验证。"),
)


class DiagnosticsPage(Adw.PreferencesPage):
    def __init__(self, model, on_copy, daily, previews, open_previews):
        super().__init__(title="诊断与测试", icon_name="utilities-terminal-symbolic")
        self._model = model
        live = Adw.PreferencesGroup(title="当前连接")
        self._source = Adw.ActionRow(title="状态来源", use_markup=False)
        self._cache = Adw.ActionRow(title="状态刷新", use_markup=False)
        self._backend = Adw.ActionRow(title="本机与 OEM 模块", use_markup=False)
        self._keyboard = Adw.ActionRow(title="键盘灯服务", use_markup=False)
        self._error = Adw.ActionRow(title="最近一次读取错误", use_markup=False)
        for row in (self._source, self._cache, self._backend, self._keyboard, self._error):
            live.add(row)
        self.add(live)

        settings = Adw.PreferencesGroup(title="日常控制")
        for row in (daily.service, daily.outcome):
            daily.group.remove(row)
            settings.add(row)
        daily.actions.remove(daily.cancel)
        daily.service.add_suffix(daily.cancel)
        self._suspend_helper = "/usr/libexec/mechrevo-control-center-suspend-fix"
        self._suspend_row = Adw.ActionRow(title="独显根端口挂起修复", use_markup=False)
        self._suspend_buttons = []
        for label, action in (("刷新", "status"), ("安装／重装", "install"), ("卸载", "remove")):
            button = Gtk.Button(label=label, valign=Gtk.Align.CENTER)
            button.connect("clicked", lambda _, op=action: self._suspend_action(op))
            self._suspend_row.add_suffix(button)
            self._suspend_buttons.append(button)
        settings.add(self._suspend_row)
        self._suspend_action("status")
        self._audio_row = Adw.ActionRow(title="合盖唤醒后恢复扬声器", use_markup=False)
        refresh_audio = Gtk.Button(label="读取本次启动", valign=Gtk.Align.CENTER)
        refresh_audio.connect("clicked", self._audio_boot_status)
        self._audio_row.set_subtitle("查看 CPMACPV4 表覆盖及 AMD HDA 超时记录")
        self._audio_row.add_suffix(refresh_audio)
        audio_group = Adw.PreferencesGroup(title="音频唤醒修复",
            description="适用于本机 ALC274。安装或回滚会重建 CachyOS 主内核启动镜像，下次正常启动生效。")
        audio_group.add(self._audio_row)
        self._audio_manage = Adw.ActionRow(title="启动镜像配置", use_markup=False)
        self._audio_manage.set_subtitle("已配置" if AUDIO.exists() else "未配置")
        for label, operation in (("安装／重装", "audio-install"), ("卸载并回滚", "audio-remove")):
            button = Gtk.Button(label=label, valign=Gtk.Align.CENTER)
            button.connect("clicked", lambda _, op=operation: self._manage_audio(op))
            self._audio_manage.add_suffix(button)
        audio_group.add(self._audio_manage)
        self.add(settings)
        self.add(audio_group)
        self._audio_boot_status(refresh_audio)

        tools = Adw.PreferencesGroup(title="硬件测试", description="短时预览需独立组件，执行后会尝试恢复原设置。")
        test = Adw.ActionRow(title="五秒硬件预览", use_markup=False)
        previews.service.bind_property("subtitle", test, "subtitle", GObject.BindingFlags.SYNC_CREATE)
        button = Gtk.Button(label="打开", valign=Gtk.Align.CENTER)
        button.set_name("open-hardware-tests")
        button.connect("clicked", lambda _button: open_previews())
        test.add_suffix(button)
        tools.add(test)
        self.add(tools)

        details = Adw.PreferencesGroup(title="验证记录与诊断数据")
        records = Adw.ExpanderRow(title="本机验证记录")
        for title, subtitle in LOCAL_RESULTS:
            records.add_row(Adw.ActionRow(title=title, subtitle=subtitle, use_markup=False))
        details.add(records)
        self._raw = Adw.ExpanderRow(title="运行时能力明细", use_markup=False)
        self._raw_rows = {}
        self._raw.connect("notify::expanded", lambda *_: self._update(self._model.summary))
        details.add(self._raw)
        copy_row = Adw.ActionRow(title="诊断快照", subtitle="复制当前状态、能力和错误的原始 JSON。")
        copy_button = Gtk.Button(label="复制诊断信息", valign=Gtk.Align.CENTER)
        copy_button.set_name("copy-diagnostics-button")
        copy_button.connect("clicked", lambda _button: on_copy(json.dumps(
            self._model.payload, ensure_ascii=False, indent=2, sort_keys=True)))
        copy_row.add_suffix(copy_button)
        details.add(copy_row)
        self.add(details)
        connect_visible(self, model, self._update)
        self._update(model.summary)

    def _manage_audio(self, operation):
        self._audio_manage.set_sensitive(False)
        self._audio_manage.set_subtitle("正在等待授权并准备启动镜像…")
        def done(error):
            self._audio_manage.set_sensitive(True)
            self._audio_manage.set_subtitle(error or (
                "已配置 · 下次正常启动生效" if AUDIO.exists() else "已卸载 · 下次正常启动恢复"))
        apply_setting([operation], done)

    def _audio_boot_status(self, button):
        button.set_sensitive(False)
        try:
            process = Gio.Subprocess.new(
                ["/usr/bin/journalctl", "-b", "-k", "--no-pager", "-o", "cat",
                 "-g", r"CPMACPV4|05:00\.6: CORB reset timeout"],
                Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_PIPE)
            process.communicate_utf8_async(None, None, self._audio_boot_done, button)
        except GLib.Error as error:
            self._audio_row.set_subtitle(str(error))
            button.set_sensitive(True)

    def _audio_boot_done(self, process, result, button):
        button.set_sensitive(True)
        try:
            _, log, err = process.communicate_utf8_finish(result)
            lines = (log or "").splitlines()
            tables = [line for line in lines if "ACPI: SSDT " in line and "CPMACPV4" in line]
            if not process.get_successful() or not tables:
                self._audio_row.set_subtitle(err.strip() if err and err.strip() else "未取得本次启动的音频表记录")
                return
            revision = tables[-1].split("CPMACPV4", 1)[1].split()[0]
            override = any("Table Upgrade: override" in line and "CPMACPV4" in line for line in lines)
            errors = sum("05:00.6: CORB reset timeout" in line for line in lines)
            self._audio_row.set_subtitle(
                f"CPMACPV4 修订 {revision} · {'已覆盖' if override else '未见覆盖记录'} · "
                f"本次启动 CORB 超时 {errors} 次")
        except GLib.Error as error:
            self._audio_row.set_subtitle(str(error))

    def _suspend_action(self, action):
        for button in self._suspend_buttons:
            button.set_sensitive(False)
        try:
            if action == "status":
                process = Gio.Subprocess.new(
                    [self._suspend_helper, action],
                    Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_PIPE)
                process.communicate_utf8_async(None, None, self._suspend_done, action)
            else:
                authorized_helper.start_helper(self._suspend_helper, [action], self._suspend_done, action)
        except GLib.Error as error:
            self._suspend_row.set_subtitle(str(error))
            self._suspend_buttons[0].set_sensitive(True)

    def _suspend_done(self, process, result, action):
        for button in self._suspend_buttons:
            button.set_sensitive(True)
        try:
            code, out, err = authorized_helper.read_reply(process, result)
            if code:
                self._suspend_row.set_subtitle(err or "操作未完成，请刷新查看状态")
            elif action == "status":
                self._suspend_row.set_subtitle(out)
            else:
                self._suspend_action("status")
        except (GLib.Error, authorized_helper.HelperInterrupted) as error:
            self._suspend_row.set_subtitle(str(error))

    def _update(self, summary):
        payload = self._model.payload
        self._source.set_subtitle("系统状态服务已连接" if summary.dbus_available else
                                  "系统状态服务未连接 · " + reason_text(summary.dbus_reason))
        if not summary.cache_enabled:
            cache = "当前未使用系统缓存；本地只读读取可用状态。"
        elif summary.cache_generation < 1:
            cache = "等待首次成功读取"
        else:
            state = "已过期，显示上次读数" if summary.cache_stale else "有效"
            refreshing = " · 正在刷新" if summary.cache_refreshing else ""
            cache = f"{state} · 第 {summary.cache_generation} 次更新 · {summary.cache_age} 前{refreshing}"
        self._cache.set_subtitle(cache)
        self._backend.set_subtitle(
            ("本机型号与 BIOS 匹配" if summary.machine_ok else "尚未确认本机型号与 BIOS") + " · " +
            ("模块可读取" if summary.backend_available else reason_text(summary.backend_reason)))
        keyboard = payload.get("keyboard_light")
        keyboard = keyboard if isinstance(keyboard, Mapping) else {}
        if keyboard.get("available") and keyboard.get("connected"):
            keyboard_text = ("已连接 · 固件回读可用" if keyboard.get("hid_effect_readback") else
                             "已连接 · 固件回读不可用")
        elif keyboard.get("available"):
            keyboard_text = "服务在线，键盘设备不可用"
        else:
            keyboard_text = "未连接"
        self._keyboard.set_subtitle(keyboard_text)
        self._error.set_visible(summary.status_error != "None")
        self._error.set_subtitle(reason_text(summary.status_error))

        features = payload.get("features")
        count = len(features) if isinstance(features, Mapping) else 0
        self._raw.set_subtitle(f"{count} 项 · 展开查看原始状态" if count else "等待状态数据")
        if not self._raw.get_expanded():
            return
        snapshot = feature_rows(payload)
        for key in self._raw_rows.keys() - {key for key, _state in snapshot}:
            self._raw.remove(self._raw_rows.pop(key))
        for key, raw_state in snapshot:
            row = self._raw_rows.get(key)
            if row is None:
                row = Adw.ActionRow(title=feature_title(key), use_markup=False)
                self._raw.add_row(row)
                self._raw_rows[key] = row
                row.set_tooltip_text(key)
            view = capability_view(payload, key)
            subtitle = f"{status_text(raw_state)} · {capability_subtitle_zh(view)}\n{raw_state}"
            if row.get_subtitle() != subtitle:
                row.set_subtitle(subtitle)
