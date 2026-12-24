"""GTK4/libadwaita control center with a Chinese user interface."""

from __future__ import annotations

from collections.abc import Mapping
import threading

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango

from .dbus_adapter import DbusReadonlyAdapter
from .keyboard_light import MAX_BRIGHTNESS, KeyboardLightClient, KeyboardLightError, keyboard_ready, valid_brightness
from .input_sync import InputStateSync
from .touchpad import TouchpadControl, MODES as TOUCHPAD_MODES
from .session_controls import SessionRadios
from .session_page import SessionControlsGroup
from .hotkey_lifecycle import ManagedHotkeys
from .hotkey_page import NativeHotkeysGroup
from mechrevo_cc.firmware import WELCOME_SPEEDS
from mechrevo_cc.ui_preferences import MODE_STYLES, UiPreferences
from .preview_client import PreviewClient
from .daily_client import DailyClient
from .preview_page import PreviewPage
from .daily_page import add_daily_control
from .diagnostics_page import DiagnosticsPage
from .mux_page import MuxGroup
from .curve_optimizer_page import CurveOptimizerGroup
from .model import (
    connect_visible,
    AsyncCommandLifecycle,
    CompositeStatusAdapter,
    PollingModel,
    ReadonlyStatusAdapter,
    StatusProvider,
    capability_view,
    collect_default_status,
    input_capability_rows,
)
from .ui_text import (
    FIRMWARE_COLORS,
    FIRMWARE_DIRECTIONS,
    FIRMWARE_EFFECTS,
    INPUT_GROUPS,
    RIPPLE_PALETTE,
    capability_subtitle_zh,
    capability_detail_zh,
    feature_title,
    reason_text,
    status_text,
    telemetry_source_text,
    value_text,
)


APP_ID = "org.mechrevo.ControlCenter"

NAVIGATION = (
    ("控制中心", (("overview", "概览", "computer-symbolic"),)),
    ("设备", (
        ("performance", "性能调校", "applications-system-symbolic"),
        ("graphics", "显卡与显示", "video-display-symbolic"),
        ("lighting", "灯光", "display-brightness-symbolic"),
        ("input", "设备与快捷键", "input-keyboard-symbolic"),
        ("power", "电池与电源", "battery-symbolic"),
    )),
    ("工具", (("diagnostics", "诊断与测试", "utilities-terminal-symbolic"),)),
)

KEYBOARD_STATUS_ROWS = (
    ("service", "键盘灯服务"),
    ("device", "键盘设备"),
    ("mode", "当前控制模式"),
    ("effect", "当前灯效"),
    ("brightness", "亮度回读"),
    ("backlight", "系统键盘背光"),
    ("firmware", "固件版本"),
    ("authority", "状态来源"),
    ("idle", "灯光休眠"),
)


def _mapping(value: object) -> Mapping[str, object]:
    return value if isinstance(value, Mapping) else {}


def _label(
    text: str,
    *,
    css: str | None = None,
    width: int = 42,
) -> Gtk.Label:
    label = Gtk.Label(label=text)
    label.set_xalign(0)
    label.set_wrap(True)
    label.set_max_width_chars(width)
    label.set_selectable(False)
    if css:
        label.add_css_class(css)
    return label


def _value_label(text: str = "暂无数据") -> Gtk.Label:
    label = _label(text, css="dim-label", width=32)
    label.set_xalign(1)
    label.set_wrap(False)
    label.set_width_chars(10)
    label.set_ellipsize(Pango.EllipsizeMode.END)
    label.set_tooltip_text(text)
    return label


def _icon_button(icon: str, tooltip: str) -> Gtk.Button:
    button = Gtk.Button.new_from_icon_name(icon)
    button.set_tooltip_text(tooltip)
    button.set_valign(Gtk.Align.CENTER)
    return button


def _command_button(label: str, icon: str) -> Gtk.Button:
    button = Gtk.Button()
    content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    content.append(Gtk.Image.new_from_icon_name(icon))
    text = _label(label, width=18)
    text.set_wrap(False)
    content.append(text)
    button.set_child(content)
    button.set_valign(Gtk.Align.CENTER)
    return button


def _dropdown(options: tuple[tuple[str, str], ...], selected: int = 0) -> Gtk.DropDown:
    control = Gtk.DropDown.new(
        Gtk.StringList.new([label for label, _value in options]), None
    )
    control.set_selected(selected)
    control.set_size_request(190, -1)
    return control


def _scale(lower: float, upper: float, step: float, value: float) -> Gtk.Scale:
    control = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, lower, upper, step)
    control.set_value(value)
    control.set_draw_value(True)
    control.set_value_pos(Gtk.PositionType.RIGHT)
    control.set_size_request(230, -1)
    return control


def _set_color(control: Gtk.ColorButton, rgb: tuple[int, int, int]) -> None:
    color = Gdk.RGBA()
    color.red = rgb[0] / 255
    color.green = rgb[1] / 255
    color.blue = rgb[2] / 255
    color.alpha = 1
    control.set_rgba(color)


def _color_button(rgb: tuple[int, int, int], tooltip: str) -> Gtk.ColorButton:
    control = Gtk.ColorButton()
    _set_color(control, rgb)
    control.set_tooltip_text(tooltip)
    control.set_size_request(36, 32)
    return control


def _set_dropdown_value(
    control: Gtk.DropDown,
    options: tuple[tuple[str, str], ...],
    value: object,
) -> None:
    target = str(value or "").casefold()
    for index, (_label_text, internal) in enumerate(options):
        if internal.casefold() == target:
            control.set_selected(index)
            return


def _dropdown_value(
    control: Gtk.DropDown,
    options: tuple[tuple[str, str], ...],
) -> str:
    selected = control.get_selected()
    if 0 <= selected < len(options):
        return options[selected][1]
    return options[0][1]


class OverviewPage(Adw.PreferencesPage):
    def __init__(self, model: PollingModel) -> None:
        super().__init__(title="概览", icon_name="computer-symbolic")
        self._rendered = {}
        self._model = model
        self._rows: dict[str, Adw.ActionRow] = {}
        self._values: dict[str, Gtk.Label] = {}

        service_group = Adw.PreferencesGroup(
            title="连接状态"
        )
        self._add_row(service_group, "dbus", "只读 D-Bus")
        self._add_row(service_group, "cache", "状态刷新")
        self._add_row(service_group, "backend", "OEM 控制模块")

        machine_group = Adw.PreferencesGroup(title="当前机器")
        self._add_row(machine_group, "machine", "机器匹配")
        self._add_row(machine_group, "profile", "Linux 性能配置")
        self._add_row(machine_group, "mux", "显卡输出模式")
        self._add_row(machine_group, "keyboard", "键盘灯")

        telemetry_group = Adw.PreferencesGroup(title="温度与风扇")
        self._add_row(telemetry_group, "cpu", "处理器温度")
        self._add_row(telemetry_group, "gpu", "显卡温度")
        self._add_row(telemetry_group, "fan_cpu", "处理器风扇")
        self._add_row(telemetry_group, "fan_gpu", "显卡风扇")

        self.add(service_group)
        self.add(machine_group)
        self.add(telemetry_group)
        connect_visible(self, model, self._update)
        self._update(model.summary)

    def _add_row(self, group: Adw.PreferencesGroup, key: str, title: str) -> None:
        row = Adw.ActionRow(title=title, activatable=False)
        value = _value_label()
        row.add_suffix(value)
        group.add(row)
        self._rows[key] = row
        self._values[key] = value

    def _set(
        self,
        key: str,
        value: str,
        subtitle: str | None = None,
        style: str | None = None,
    ) -> None:
        rendered = (value, subtitle, style)
        if self._rendered.get(key) == rendered:
            return
        self._rendered[key] = rendered
        label = self._values[key]
        label.set_label(value)
        label.set_tooltip_text(value)
        for css in ("success", "warning", "error"):
            label.remove_css_class(css)
        if style:
            label.add_css_class(style)
        self._rows[key].set_subtitle((subtitle or "") if key == "cache" else "")
        self._rows[key].set_tooltip_text(subtitle or value)

    def _update(self, summary: object) -> None:
        data = summary
        payload = self._model.payload
        self._set(
            "dbus",
            "在线" if data.dbus_available else "离线恢复",
            "Status / Plan / Preflight，仅提供只读状态"
            if data.dbus_available else reason_text(data.dbus_reason),
            "success" if data.dbus_available else "warning",
        )
        if data.cache_enabled:
            cache_state = (
                "数据已过期" if data.cache_stale
                else "正在刷新" if data.cache_refreshing else "正常"
            )
            cache_detail = f"第 {data.cache_generation} 代 · {data.cache_age} 前更新"
        else:
            cache_state = "本地恢复"
            cache_detail = "在界面线程外直接读取只读状态"
        if data.status_error != "None":
            cache_detail += f" · 上次错误：{reason_text(data.status_error)}"
        self._set(
            "cache",
            cache_state,
            cache_detail,
            "warning" if data.cache_stale or data.status_error != "None" else None,
        )
        self._set(
            "backend",
            "已加载" if data.backend_available else "未加载",
            "OEM 只读回读可用"
            if data.backend_available else "标准 Linux 状态仍可查看；OEM 控制项保持禁用",
            "success" if data.backend_available else "warning",
        )
        self._set(
            "machine",
            "已确认" if data.machine_ok else "不匹配",
            "DMI 与 BIOS 匹配支持读取的机型"
            if data.machine_ok else "机器型号或 BIOS 未通过精确匹配",
            "success" if data.machine_ok else "error",
        )

        standard = _mapping(payload.get("standard_linux"))
        profile = _mapping(standard.get("power_profile"))
        profile_name = str(profile.get("stdout") or "").strip()
        profile_names = {
            "balanced": "平衡", "performance": "性能", "power-saver": "节能"
        }
        sync = _mapping(payload.get("physical_key_profile_sync"))
        sync_error = _mapping(sync.get("last_error"))
        if sync.get("follow_hardware") is False:
            sync_detail = "已关闭硬件档位跟随；系统电源方案可手动选择"
            sync_style = None
        elif sync_error:
            sync_detail = "实体键同步错误：" + str(
                sync_error.get("message") or "未知错误"
            )
            sync_style = "warning"
        elif sync.get("running") and not sync.get("baseline_established"):
            sync_detail = "正在读取初始档位；此阶段不会切换 GNOME 模式"
            sync_style = None
        elif sync.get("pending_transition"):
            sync_detail = (
                f"候选模式 {sync.get('candidate_oem_mode') or '未知'}："
                f"{sync.get('candidate_samples') or 0}/"
                f"{sync.get('required_stable_samples') or 0} 个连续样本；尚未切换"
            )
            sync_style = None
        elif sync.get("running") and sync.get("baseline_established"):
            sync_detail = "检测到实体档位变化时同步；当前档位不变时保留手动选择"
            sync_style = "success"
        else:
            sync_detail = "性能键同步未运行"
            sync_style = "warning"
        self._set(
            "profile",
            profile_names.get(profile_name, "暂无数据"),
            sync_detail,
            sync_style,
        )
        firmware = _mapping(payload.get("oem_firmware"))
        mux = _mapping(firmware.get("mux"))
        mux_names = {"dgpu": "独显直连", "hybrid": "混合输出"}
        mux_mode = str(mux.get("mode") or "")
        self._set(
            "mux",
            mux_names.get(mux_mode, "暂无数据"),
            "来自 UEFI 固件变量；实际输出路线在重启后确认",
        )
        keyboard = _mapping(payload.get("keyboard_light"))
        if keyboard.get("connected"):
            keyboard_value = "已连接"
            keyboard_detail = (
                "按键涟漪" if keyboard.get("mode") == "custom"
                else value_text(keyboard.get("effect"))
            )
            keyboard_style = "success"
        elif keyboard.get("available"):
            keyboard_value = "设备不可用"
            keyboard_detail = reason_text(keyboard.get("reason"))
            keyboard_style = "warning"
        else:
            keyboard_value = "服务未连接"
            keyboard_detail = reason_text(keyboard.get("reason"))
            keyboard_style = "warning"
        self._set("keyboard", keyboard_value, keyboard_detail, keyboard_style)

        self._set(
            "cpu",
            f"{data.temperature_cpu} °C"
            if data.temperature_cpu != "Unavailable" else "暂无数据",
            telemetry_source_text(data.temperature_cpu_source),
        )
        self._set(
            "gpu",
            f"{data.temperature_gpu} °C"
            if data.temperature_gpu != "Unavailable" else "暂无数据",
            telemetry_source_text(data.temperature_gpu_source),
        )
        self._set(
            "fan_cpu",
            f"{data.fan_cpu} RPM"
            if data.fan_cpu != "Unavailable" else "暂无数据",
            telemetry_source_text(data.fan_cpu_source),
        )
        self._set(
            "fan_gpu",
            f"{data.fan_gpu} RPM"
            if data.fan_gpu != "Unavailable" else "暂无数据",
            telemetry_source_text(data.fan_gpu_source),
        )


class CapabilityPage(Adw.PreferencesPage):
    """Show categorized read-only capabilities without write actions."""

    def __init__(
        self,
        model: PollingModel,
        title: str,
        icon_name: str,
    ) -> None:
        super().__init__(title=title, icon_name=icon_name)
        self._rendered = {}
        self._model = model
        self._rows: dict[str, Adw.ActionRow] = {}
        self._values: dict[str, Gtk.Label] = {}
        connect_visible(self, model, lambda _summary: self._update())

    def add_section(self, title, features, *, description=None):
        group = Adw.PreferencesGroup(title=title)
        if description:
            group.set_description(description)
        for key in features:
            row = Adw.ActionRow(title=feature_title(key), use_markup=False)
            value = _value_label("等待状态")
            row.add_suffix(value)
            group.add(row)
            self._rows[key] = row
            self._values[key] = value
        self.add(group)
        self._update()

    def _update(self) -> None:
        for feature_key, row in self._rows.items():
            view = capability_view(self._model.payload, feature_key, row.get_title())
            if self._rendered.get(feature_key) == view:
                continue
            self._rendered[feature_key] = view
            state = status_text(view.status)
            self._values[feature_key].set_label(state)
            self._values[feature_key].set_tooltip_text(state)
            row.set_subtitle(capability_subtitle_zh(view))
            row.set_tooltip_text(capability_detail_zh(view))


class PerformanceTelemetryGroup(Adw.PreferencesGroup):
    def __init__(self, model: PollingModel) -> None:
        super().__init__(title="当前硬件读数")
        self._model = model
        self._cpu = Adw.ActionRow(title="处理器", use_markup=False)
        self._gpu = Adw.ActionRow(title="显卡", use_markup=False)
        self.add(self._cpu)
        self.add(self._gpu)
        connect_visible(self, model, self._update)
        self._update(model.summary)

    def _update(self, summary) -> None:
        standard = _mapping(self._model.payload.get("standard_linux"))
        gpu = _mapping(_mapping(standard.get("thermal")).get("gpu"))
        power = gpu.get("power_draw_w") if gpu.get("source") == "nvidia-smi" else None
        passive = _mapping(standard.get("nvidia")).get("skipped")
        self.set_description("上次读数 · 当前数据已过期" if summary.cache_stale else
                             "按需用独显时，后台不主动查询其功耗。" if passive else
                             "随状态刷新；显卡功耗来自 NVIDIA 驱动。")

        def readings(temperature, fan):
            return [f"{temperature} °C" if temperature != "Unavailable" else "温度暂无数据",
                    f"{fan} RPM" if fan != "Unavailable" else "风扇暂无数据"]

        cpu_readings = readings(summary.temperature_cpu, summary.fan_cpu)
        package_power = standard.get("cpu_package_power_w")
        if type(package_power) in (int, float) and 0 <= package_power < float("inf"):
            cpu_readings.append(f"封装平均功耗 {package_power:g} W")
        else:
            cpu_readings.append("封装功耗暂无数据")
        self._cpu.set_subtitle(" · ".join(cpu_readings))
        gpu_readings = readings(summary.temperature_gpu, summary.fan_gpu)
        if type(power) in (float, int) and 0 <= power < float("inf"):
            gpu_readings.append(f"{power:g} W")
        else:
            gpu_readings.append("功耗暂无数据")
        self._gpu.set_subtitle(" · ".join(gpu_readings))


class BatteryStatusGroup(Adw.PreferencesGroup):
    def __init__(self, model):
        super().__init__(title="电池")
        self._model = model
        self._supply = Adw.ActionRow(title="当前供电", use_markup=False)
        self.add(self._supply)
        self._row = Adw.ActionRow(title="当前电量", use_markup=False)
        self.add(self._row)
        self._health = Adw.ActionRow(title="满充容量与循环", use_markup=False)
        self.add(self._health)
        self._threshold = Adw.ActionRow(title="系统充电阈值", use_markup=False)
        self._threshold.set_tooltip_text("只读显示 Linux 报告的阈值；读到数值不等于已验证停充。")
        self.add(self._threshold)
        connect_visible(self, model, lambda _summary: self._update())
        self._update()

    def _update(self):
        standard = _mapping(self._model.payload.get("standard_linux"))
        battery = _mapping(standard.get("battery"))
        batteries = battery.get("batteries") or []
        supplies = [_mapping(source).get("online") for source in battery.get("power_sources") or []]
        if "1" in supplies:
            supply = "已接外部电源"
        elif supplies and all(state == "0" for state in supplies):
            supply = "未接外部电源"
        else:
            supply = "未读到供电状态"
        names = {"Charging": "正在充电", "Discharging": "正在放电", "Full": "已充满",
                 "Not charging": "未充电", "Unknown": "状态未知"}
        text = []
        health = []
        thresholds = []

        def number(value):
            value = str(value)
            return int(value) if len(value) <= 18 and value.isascii() and value.isdecimal() else None

        for item in batteries:
            if not isinstance(item, Mapping) or item.get("present") == "0":
                continue
            level = number(item.get("capacity_percent"))
            state = str(item.get("status") or "Unknown")
            text.append(f"{level}% · {names.get(state, state)}" if level is not None and level <= 100
                        else names.get(state, state))
            details = []
            for unit in ("energy", "charge"):
                full = number(item.get(f"{unit}_full"))
                design = number(item.get(f"{unit}_full_design"))
                if full and design:
                    details.append(f"设计容量的 {100 * full / design:.0f}%")
                    break
            cycles = number(item.get("cycle_count"))
            if cycles is not None:
                details.append(f"{cycles} 次循环")
            if details:
                health.append(f"{item.get('name') or '电池'}：" + " · ".join(details))
            values = []
            for side, label in (("start", "开始"), ("end", "停止")):
                value = number(item.get(f"charge_control_{side}_threshold"))
                if value is not None and value <= 100:
                    values.append(f"{label} {value}%")
            if values:
                thresholds.append(f"{item.get('name') or '电池'}：" + " · ".join(values))
        self._supply.set_subtitle(supply)
        self._row.set_subtitle("；".join(text) or "未读取")
        self._health.set_subtitle("；".join(health) or "电池未提供满充容量或循环数据")
        self._threshold.set_subtitle("；".join(thresholds) or "未读到系统阈值")


class PerformancePage(CapabilityPage):
    def __init__(self, model, daily):
        super().__init__(model, "性能调校", "applications-system-symbolic")
        controls = Adw.PreferencesGroup(title="运行与散热")
        for operation in ("fixed-mode", "fan-boost"):
            add_daily_control(daily, controls, operation)
        self.add(controls)
        mapping = Adw.PreferencesGroup(title="硬件档位跟随",
            description="从下次切档起同步 Linux 电源方案。")
        for operation in ("profile-follow", "custom-profile-map"):
            add_daily_control(daily, mapping, operation)
        self.add(mapping)
        self.add(PerformanceTelemetryGroup(model))
        self.add(CurveOptimizerGroup(model))
        from .custom_editor import CustomEditor
        self.add(CustomEditor())

        self.add_section("系统电源策略", ("software_performance_profile",))
        self.add_section("自定义模式参数", ("custom_cpu_power", "custom_gpu_ctgp_dynamic_boost", "custom_fan_curve"),
            description="固件接收功耗命令后可能清零。实际读数见上方。")



def _desktop_panel(panel, title, subtitle):
    program = GLib.find_program_in_path("gnome-control-center")
    group = Adw.PreferencesGroup(title="桌面设置")
    row = Adw.ActionRow(title=title, subtitle=subtitle if program else "未安装 GNOME 设置", use_markup=False)
    button = Gtk.Button(label="打开", valign=Gtk.Align.CENTER, sensitive=bool(program))

    def finished(process, result):
        try:
            process.wait_check_finish(result)
        except GLib.Error:
            row.set_subtitle("无法打开 GNOME 设置，请从桌面菜单打开。")

    def launch(_button):
        if not program:
            return
        try:
            Gio.Subprocess.new([program, panel], Gio.SubprocessFlags.NONE).wait_check_async(None, finished)
            row.set_subtitle(subtitle)
        except GLib.Error:
            row.set_subtitle("无法打开 GNOME 设置，请从桌面菜单打开。")

    button.connect("clicked", launch)
    row.add_suffix(button)
    group.add(row)
    return group


class GraphicsPage(CapabilityPage):
    def __init__(self, model, window):
        super().__init__(model, "显卡与显示", "video-display-symbolic")
        self.add(MuxGroup(model, window))
        self.add(_desktop_panel("display", "显示器设置", "刷新率、缩放与显示器排列由 GNOME 管理。"))
        self.add_section("屏幕色彩", ("display_color_calibration",))
        self.add_section("显卡节能", ("nvidia_runtime_pm", "igpu_eco"))
        self.add_section("显卡调校", ("nvidia_clock_offsets", "turbo_gpu_oc"))


class PowerPage(CapabilityPage):
    def __init__(self, model, daily):
        super().__init__(model, "电池与电源", "battery-symbolic")
        from .power_settings import ChargeGroup
        self.add(BatteryStatusGroup(model))
        self.add(ChargeGroup())
        from .supply_page import SupplyGroup
        self.add(SupplyGroup())
        self.add_section("电池养护", ("battery_three_modes",))
        controls = Adw.PreferencesGroup(title="关机与来电")
        for operation in ("shutdown-usb", "ac-recovery"):
            add_daily_control(daily, controls, operation)
        self.add(controls)
        self.add(_desktop_panel("power", "系统电源设置", "屏幕节能与空闲策略由 GNOME 管理。"))
        self.add_section("睡眠兼容性", ("deep_sleep",))


class LightingPage(Adw.PreferencesPage):
    """Keyboard lighting settings and status."""

    def __init__(
        self,
        model: PollingModel,
        keyboard_control: KeyboardLightClient | None = None,
        preferences=None,
    ) -> None:
        super().__init__(title="灯光", icon_name="lightbulb-symbolic")
        self._model = model
        self._keyboard_control = keyboard_control
        self._preferences = preferences
        self._command_lifecycle = AsyncCommandLifecycle()
        self._firmware_initialized = False
        self._ripple_initialized = False
        self._observed_brightness: dict[str, int] = {}
        self._saved_step: int | None = None

        self._status_group = Adw.PreferencesGroup(title="键盘灯状态")
        self._status_values: dict[str, Gtk.Label] = {}
        for key, title in KEYBOARD_STATUS_ROWS:
            row = Adw.ActionRow(title=title, activatable=False)
            value = _value_label()
            row.add_suffix(value)
            self._status_group.add(row)
            self._status_values[key] = value
        self._command_row = Adw.ActionRow(
            title="最近一次键盘灯操作",
            subtitle="本次会话尚未操作",
            activatable=False,
        )
        self._status_group.add(self._command_row)

        self._firmware_group = Adw.PreferencesGroup(title="日常灯效")
        self._effect = _dropdown(FIRMWARE_EFFECTS, selected=1)
        self._effect.set_name("firmware-effect-dropdown")
        self._color = _dropdown(FIRMWARE_COLORS, selected=5)
        self._direction = _dropdown(FIRMWARE_DIRECTIONS, selected=2)
        self._firmware_speed = _scale(0, 10, 1, 4)
        self._firmware_brightness = _scale(0, MAX_BRIGHTNESS, 1, 25)
        self._reactive = Gtk.Switch(valign=Gtk.Align.CENTER)
        self._firmware_apply = _command_button("应用固件灯效", "object-select-symbolic")
        self._firmware_apply.set_name("firmware-effect-button")
        self._add_control_row(self._firmware_group, "灯效", self._effect)
        self._firmware_options = Adw.ExpanderRow(title="更多灯效选项")
        self._firmware_group.add(self._firmware_options)
        self._add_control_row(self._firmware_options, "颜色", self._color)
        self._add_control_row(self._firmware_options, "方向", self._direction)
        self._add_control_row(self._firmware_options, "速度", self._firmware_speed)
        self._add_control_row(self._firmware_group, "亮度", self._firmware_brightness)
        self._add_control_row(self._firmware_options, "按键响应", self._reactive)
        self._add_control_row(self._firmware_group, "固件设置", self._firmware_apply)
        self._firmware_apply.connect("clicked", self._on_firmware_apply)

        self._step_row = Adw.ActionRow(title="Fn 亮度步进", use_markup=False)
        self._step_row.set_tooltip_text("在「设备与快捷键」启用「接管 EC 快捷键消息」后，步进对固件灯效和按键涟漪都有效。")
        self._brightness_step = Gtk.SpinButton.new_with_range(1, MAX_BRIGHTNESS, 1)
        self._brightness_step.set_valign(Gtk.Align.CENTER)
        self._brightness_step.set_value(20)
        self._brightness_step.set_numeric(True)
        self._save_step = _command_button("保存步进", "object-select-symbolic")
        self._save_step.connect("clicked", self._on_step_apply)
        self._step_row.add_suffix(self._brightness_step)
        self._step_row.add_suffix(self._save_step)
        self._firmware_group.add(self._step_row)

        self._mode_effect_switch = Gtk.Switch(valign=Gtk.Align.CENTER,
            active=bool(preferences and preferences.values.get("mode_effects")),
            sensitive=preferences is not None and preferences.error is None)
        self._mode_effect_switch.set_name("mode-effect-switch")
        self._mode_effect_row = Adw.ActionRow(title="性能键切换灯效", subtitle="办公绿 · 均衡蓝 · 狂暴红")
        self._mode_effect_row.set_tooltip_text("登录桌面后，按性能键切换模式即可播放，关闭控制中心后也有效。播放后恢复原灯效，关灯时保持熄灭。")
        self._mode_effect_row.add_suffix(self._mode_effect_switch)
        self._mode_effect_switch.connect("state-set", self._set_mode_effects)
        self._firmware_group.add(self._mode_effect_row)
        style = preferences.values.get("mode_style", "diamond") if preferences else "diamond"
        self._mode_style = Adw.ComboRow(
            title="切换动画", model=Gtk.StringList.new(list(MODE_STYLES.values())),
            selected=list(MODE_STYLES).index(style),
            sensitive=self._mode_effect_switch.get_sensitive())
        self._mode_style.connect("notify::selected", self._set_mode_style)
        self._firmware_group.add(self._mode_style)

        self._ripple_group = Adw.PreferencesGroup(title="按键涟漪")
        self._ripple_state = Adw.ActionRow(title="涟漪状态", activatable=False)
        self._ripple_state_value = _value_label("未启用")
        self._ripple_state.add_suffix(self._ripple_state_value)
        self._ripple_group.add(self._ripple_state)
        self._ripple_speed = _scale(50, 80, 1, 50)
        self._ripple_brightness = _scale(0, MAX_BRIGHTNESS, 1, 25)
        self._add_control_row(self._ripple_group, "亮度", self._ripple_brightness)
        ripple_options = Adw.ExpanderRow(title="涟漪配色与速度")
        self._ripple_group.add(ripple_options)
        self._add_control_row(ripple_options, "帧间隔", self._ripple_speed, "50–80 毫秒")
        palette_row = Adw.ActionRow(
            title="九色轮换色板", subtitle="颜色按每次按键依次轮换", activatable=False
        )
        palette_box = Gtk.Box(spacing=5, valign=Gtk.Align.CENTER)
        self._ripple_colors: list[Gtk.ColorButton] = []
        for index, rgb in enumerate(RIPPLE_PALETTE, start=1):
            color = _color_button(rgb, f"涟漪颜色 {index}")
            palette_box.append(color)
            self._ripple_colors.append(color)
        palette_row.add_suffix(palette_box)
        ripple_options.add_row(palette_row)
        self._ripple_apply = _command_button("启用按键涟漪", "media-playback-start-symbolic")
        self._ripple_apply.set_name("custom-ripple-button")
        self._add_control_row(self._ripple_group, "涟漪设置", self._ripple_apply)
        self._ripple_apply.connect("clicked", self._on_ripple_apply)

        self._logo_group = Adw.PreferencesGroup(
            title="A 面 Logo 灯",
            description="显示配置亮度，无法检测实际发光。拔电后变暗或熄灭时，可直接再次应用当前设置。",
        )

        self.add(self._firmware_group)
        self.add(self._ripple_group)
        self.add(self._welcome_group())
        self.add(self._logo_group)
        details = Adw.PreferencesGroup()
        details_row = Adw.ExpanderRow(title="键盘灯状态")
        details_row.add_row(self._status_group)
        details.add(details_row)
        self.add(details)
        connect_visible(self, model, lambda _summary: self._update())
        self._update()

    @staticmethod
    def _add_control_row(
        group: Adw.PreferencesGroup,
        title: str,
        control: Gtk.Widget,
        subtitle: str | None = None,
    ) -> None:
        row = Adw.ActionRow(title=title, subtitle=subtitle or "", activatable=False)
        row.add_suffix(control)
        if isinstance(group, Adw.ExpanderRow):
            group.add_row(row)
        else:
            group.add(row)

    def _welcome_group(self) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(
            title="开机欢迎灯效",
            description="试播沿用日常色槽，3 秒后恢复。HID 试写直接发送给键盘，不改 EFI。断电保存需冷启动确认。",
        )
        self._welcome_efi = Adw.ActionRow(title="原厂 EFI 记录")
        self._load_efi = _command_button("载入参数", "document-open-symbolic")
        self._load_efi.connect("clicked", self._load_welcome)
        self._welcome_efi.add_suffix(self._load_efi)
        group.add(self._welcome_efi)
        self._welcome_effects = (("单色", "single"),) + FIRMWARE_EFFECTS
        self._welcome_effect = _dropdown(self._welcome_effects, selected=2)
        self._add_control_row(group, "开机动画", self._welcome_effect)
        options = Adw.ExpanderRow(title="动画与配色")
        group.add(options)
        self._welcome_speed = _dropdown(tuple((str(n), str(n)) for n in range(1, 6)), selected=2)
        self._welcome_brightness = _scale(0, MAX_BRIGHTNESS, 1, 36)
        self._welcome_direction = _dropdown(FIRMWARE_DIRECTIONS, selected=1)
        self._add_control_row(options, "速度档位", self._welcome_speed)
        self._add_control_row(options, "亮度", self._welcome_brightness)
        self._add_control_row(options, "方向", self._welcome_direction)
        slots = (("沿用现有配色", "0"),) + tuple((f"写入前 {n} 色", str(n)) for n in range(1, 8))
        self._welcome_slots = _dropdown(slots)
        self._add_control_row(options, "固件色槽", self._welcome_slots, "写入的槽位可能同时影响日常灯色。")
        colors = Gtk.Box(spacing=4)
        self._welcome_colors = []
        for index, rgb in enumerate(RIPPLE_PALETTE[:7], start=1):
            button = _color_button(rgb, f"欢迎色槽 {index}")
            colors.append(button)
            self._welcome_colors.append(button)
        self._add_control_row(options, "从首槽依次写入", colors)

        def show_slots(*_args):
            count = self._welcome_slots.get_selected()
            for index, button in enumerate(self._welcome_colors):
                button.set_sensitive(index < count)
        self._welcome_slots.connect("notify::selected", show_slots)
        show_slots()
        self._welcome_history = Adw.ActionRow(title="上次发送的方案")
        load_last = _command_button("载入", "document-open-symbolic")
        load_last.connect("clicked", self._load_welcome)
        self._welcome_history.add_suffix(load_last)
        group.add(self._welcome_history)
        self._show_welcome_history()
        self._welcome_preview = _command_button("试播 3 秒", "media-playback-start-symbolic")
        self._welcome_preview.connect("clicked", self._on_welcome_preview)
        apply = _command_button("HID 试写", "document-save-symbolic")
        apply.connect("clicked", self._on_welcome_apply)
        self._welcome_row = Adw.ActionRow(title="欢迎灯效操作")
        self._welcome_row.add_suffix(self._welcome_preview)
        self._welcome_row.add_suffix(apply)
        group.add(self._welcome_row)
        self._welcome_controls = group
        return group

    def _welcome_description(self, plan) -> str:
        names = {value: label for label, value in self._welcome_effects}
        directions = {value: label for label, value in FIRMWARE_DIRECTIONS}
        if (not plan or plan.get("name") not in names or plan.get("direction") not in directions
                or plan.get("speed") not in WELCOME_SPEEDS or not valid_brightness(plan.get("brightness"))):
            return ""
        return (f'{names[plan["name"]]} · 速度 {WELCOME_SPEEDS.index(plan["speed"]) + 1} 档 · '
                f'亮度 {plan["brightness"]} · {directions[plan["direction"]]}')

    def _show_welcome_efi(self) -> None:
        firmware = _mapping(self._model.payload.get("oem_firmware"))
        plan = _mapping(firmware.get("keyboard_welcome"))
        state = plan.get("state")
        description = self._welcome_description(plan) if state == "recorded" else ""
        self._efi_plan = plan if description else None
        self._load_efi.set_visible(bool(description))
        if description:
            power = "已启用" if plan.get("enabled") else "已关闭"
            text = f'{power} · {description} · 电池亮度 {plan.get("battery_brightness")}'
            if plan.get("uses_oem_brightness_steps") is False:
                text += " · 含原厂预设以外的亮度值"
        else:
            text = {
                "empty": "效果记录为空",
                "unsupported": "当前机型的记录格式未确认",
                "unknown": "记录格式或参数未知，无法载入",
            }.get(state, "未取得原厂记录")
        self._welcome_efi.set_subtitle(text)
        self._welcome_efi.set_tooltip_text(
            "EFI 仅记录参数，可能与键盘开机时实际播放的效果不同。载入不含配色、开关和电池亮度。"
        )

    def _show_welcome_history(self) -> None:
        plan = self._preferences.values.get("last_welcome") if self._preferences else None
        description = self._welcome_description(plan)
        self._welcome_history.set_visible(bool(description))
        if description:
            slots = len(plan["colors"])
            palette = f"前 {slots} 色" if slots else "沿用配色"
            self._welcome_history.set_subtitle(f"{description} · {palette}")

    def _load_welcome(self, _button: Gtk.Button) -> None:
        from_efi = _button is self._load_efi
        plan = self._efi_plan if from_efi else self._preferences.values["last_welcome"]
        if not plan:
            return
        _set_dropdown_value(self._welcome_effect, self._welcome_effects, plan["name"])
        _set_dropdown_value(self._welcome_direction, FIRMWARE_DIRECTIONS, plan["direction"])
        self._welcome_speed.set_selected(WELCOME_SPEEDS.index(plan["speed"]))
        self._welcome_brightness.set_value(plan["brightness"])
        colors = plan.get("colors", [])
        self._welcome_slots.set_selected(len(colors))
        for button, color in zip(self._welcome_colors, colors, strict=False):
            _set_color(button, tuple(bytes.fromhex(color)))
        self._welcome_row.set_subtitle(
            "已载入 EFI 参数，配色沿用键盘现值，尚未发送。" if from_efi else "已载入本地记录，尚未发送。"
        )

    def _welcome_params(self) -> dict[str, object]:
        return {
            "name": _dropdown_value(self._welcome_effect, self._welcome_effects),
            "speed": WELCOME_SPEEDS[self._welcome_speed.get_selected()],
            "brightness": int(round(self._welcome_brightness.get_value())),
            "direction": _dropdown_value(self._welcome_direction, FIRMWARE_DIRECTIONS),
        }

    def _on_welcome_preview(self, _button: Gtk.Button) -> None:
        self._submit("welcome-preview", self._welcome_params())

    def _on_welcome_apply(self, _button: Gtk.Button) -> None:
        colors = []
        for button in self._welcome_colors[:self._welcome_slots.get_selected()]:
            rgba = button.get_rgba()
            colors.append("".join(f"{round(value * 255):02x}" for value in (rgba.red, rgba.green, rgba.blue)))
        self._submit("welcome", {**self._welcome_params(), "colors": colors})

    def _keyboard_status(self) -> Mapping[str, object]:
        return _mapping(self._model.payload.get("keyboard_light"))

    def _keyboard_ready(
        self, status: Mapping[str, object] | None = None
    ) -> bool:
        return self._keyboard_control is not None and keyboard_ready(status or self._keyboard_status())

    def _update(
        self,
        status_override: Mapping[str, object] | None = None,
        *,
        force_controls: bool = False,
    ) -> None:
        status = status_override or self._keyboard_status()
        available = bool(status.get("available"))
        connected = bool(status.get("connected"))
        mode = str(status.get("mode") or "")
        idle = _mapping(status.get("idle_timer"))
        builtin_input = idle.get("input_scope") == "builtin-keyboard"
        sleeping = bool(idle.get("sleeping"))
        self._status_values["service"].set_label("在线" if available else "未连接")
        self._status_values["device"].set_label("已连接" if connected else "不可用")
        backlight = "mechrevo::kbd_backlight" if status.get("system_backlight") else "未接入"
        self._status_values["backlight"].set_label(backlight)
        self._status_values["backlight"].set_tooltip_text(backlight)
        step = status.get("brightness_step")
        if step != self._saved_step or not step:
            self._saved_step = step
            if step:
                self._brightness_step.set_value(step)
            self._step_row.set_subtitle(
                f"Fn+F6 减亮，Fn+F7 加亮 · 当前步进 {step}"
                if step else "等待支持步进设置的键盘服务"
            )
        self._step_row.set_sensitive(bool(
            step and available and self._keyboard_control and self._command_lifecycle.can_begin
        ))
        self._status_values["mode"].set_label(
            ("休眠（等待内置键盘唤醒）" if builtin_input else "休眠（输入来源待更新）")
            if sleeping
            else "按键涟漪"
            if mode == "custom"
            else "涟漪已暂停"
            if mode == "custom-paused"
            else "固件灯效"
            if mode == "firmware"
            else "暂无数据"
        )
        effect_names = {value: label for label, value in FIRMWARE_EFFECTS}
        effect = str(status.get("effect") or "")
        self._status_values["effect"].set_label(
            "已熄灭"
            if sleeping
            else "软件逐键涟漪"
            if mode == "custom"
            else effect_names.get(effect, value_text(effect))
        )
        self._status_values["firmware"].set_label(value_text(status.get("fw_version")))
        authority_names = {
            "hid-get-effect-0x88": "固件 HID 0x88 回读",
            "software-ripple+hid-user-mode-0x88": "软件涟漪 + HID 用户模式回读",
            "hid-get-effect-0x88-off-marker": "HID 0x88 休眠标记回读",
            "unavailable": "不可用",
        }
        authority = str(status.get("state_authority") or "unavailable")
        self._status_values["authority"].set_label(authority_names.get(authority, authority))
        reason = reason_text(status.get("reason"))
        self._status_group.set_description(
            reason if reason != "无"
            else ""
        )

        seconds = idle.get("configured_seconds")
        monitoring = bool(idle.get("input_monitoring")) and builtin_input
        if seconds == 0:
            idle_label = "已关闭"
        elif isinstance(seconds, int) and monitoring:
            idle_label = f"{seconds} 秒 · {'已熄灭' if sleeping else '计时中'}"
        elif isinstance(seconds, int):
            idle_label = f"{seconds} 秒 · 输入监视不可用"
        else:
            idle_label = "暂无数据"
        self._status_values["idle"].set_label(idle_label)
        transient = bool(_mapping(status.get("mode_effect")).get("active"))
        if not transient and mode == "firmware" and (
            force_controls or not self._firmware_initialized
        ):
            _set_dropdown_value(self._effect, FIRMWARE_EFFECTS, status.get("effect"))
            _set_dropdown_value(self._color, FIRMWARE_COLORS, status.get("color"))
            _set_dropdown_value(self._direction, FIRMWARE_DIRECTIONS, status.get("direction"))
            if isinstance(status.get("speed"), int):
                self._firmware_speed.set_value(int(status["speed"]))
            if valid_brightness(status.get("brightness")):
                self._firmware_brightness.set_value(status["brightness"])
            self._reactive.set_active(bool(status.get("reactive")))
            self._firmware_initialized = True

        custom = _mapping(status.get("custom_ripple"))
        if not transient and mode == "custom" and custom and (
            force_controls or not self._ripple_initialized
        ):
            speed = custom.get("speed")
            if isinstance(speed, (int, float)) and not isinstance(speed, bool):
                self._ripple_speed.set_value(max(50, min(80, float(speed) * 1000)))
            brightness = custom.get("brightness")
            if valid_brightness(brightness):
                self._ripple_brightness.set_value(brightness)
            colors = custom.get("colors")
            if isinstance(colors, list) and colors:
                for control, rgb in zip(self._ripple_colors, colors, strict=False):
                    if isinstance(rgb, list) and len(rgb) == 3 and all(isinstance(channel, int) for channel in rgb):
                        _set_color(control, (rgb[0], rgb[1], rgb[2]))
            self._ripple_initialized = True

        current_brightness = status.get("brightness")
        if not transient and mode in ("firmware", "custom") and valid_brightness(current_brightness):
            # Follow Fn and system changes without discarding unsaved slider edits.
            slider = self._ripple_brightness if mode == "custom" else self._firmware_brightness
            if slider.get_value() == self._observed_brightness.get(mode):
                slider.set_value(current_brightness)
            self._observed_brightness[mode] = current_brightness
        self._status_values["brightness"].set_label(
            "已熄灭" if sleeping else f"{current_brightness}/{MAX_BRIGHTNESS}"
            if valid_brightness(current_brightness) else "暂无数据"
        )
        ripple_state = "未启用"
        if mode == "custom" and connected:
            ripple_state = f"运行中 · {current_brightness}" if isinstance(current_brightness, int) else "运行中"
        self._ripple_state_value.set_label(ripple_state)
        self._ripple_state_value.set_tooltip_text(ripple_state)
        ripple_content = self._ripple_apply.get_child()
        if isinstance(ripple_content, Gtk.Box):
            ripple_label = ripple_content.get_last_child()
            if isinstance(ripple_label, Gtk.Label):
                ripple_label.set_label("更新按键涟漪" if mode == "custom" else "启用按键涟漪")
        ready = self._keyboard_ready(status) and self._command_lifecycle.can_begin
        self._show_welcome_efi()
        self._welcome_controls.set_sensitive(ready and status.get("welcome_supported") is True)
        self._welcome_row.set_sensitive(mode in ("firmware", "custom"))
        self._welcome_preview.set_sensitive(status.get("welcome_preview_supported") is True)
        terminal_error = self._command_lifecycle.terminal_error
        if terminal_error:
            self._command_row.set_subtitle(f"失败：{reason_text(terminal_error)}")
        elif _mapping(status.get("mode_effect")).get("last_error"):
            self._command_row.set_subtitle("临时灯效恢复失败：" + reason_text(status["mode_effect"]["last_error"]))
        for control in (
            self._effect, self._color, self._direction,
            self._firmware_speed, self._firmware_brightness, self._reactive,
            self._firmware_apply, self._ripple_speed, self._ripple_brightness,
            self._ripple_apply,
            *self._ripple_colors,
        ):
            control.set_sensitive(ready)

    def _on_step_apply(self, _button: Gtk.Button) -> None:
        self._brightness_step.update()
        self._submit("brightness-step", {"step": self._brightness_step.get_value_as_int()})

    def _on_firmware_apply(self, _button: Gtk.Button) -> None:
        self._submit("firmware", {
            "name": _dropdown_value(self._effect, FIRMWARE_EFFECTS),
            "speed": int(round(self._firmware_speed.get_value())),
            "brightness": int(round(self._firmware_brightness.get_value())),
            "color": _dropdown_value(self._color, FIRMWARE_COLORS),
            "direction": _dropdown_value(self._direction, FIRMWARE_DIRECTIONS),
            "reactive": self._reactive.get_active(),
        })

    def _set_mode_style(self, row, _param):
        if self._preferences is None:
            return
        styles = list(MODE_STYLES)
        previous = self._preferences.values["mode_style"]
        selected = styles[row.get_selected()]
        if selected == previous:
            return
        try:
            self._preferences.set("mode_style", selected)
            row.set_subtitle("")
        except Exception as error:
            row.set_selected(styles.index(previous))
            row.set_subtitle("保存失败：" + str(error))

    def _set_mode_effects(self, control, enabled):
        if self._preferences is None:
            return True
        try:
            self._preferences.set("mode_effects", bool(enabled))
        except Exception as error:
            self._mode_effect_row.set_subtitle("保存失败：" + str(error))
            return True
        return False

    def _on_ripple_apply(self, _button: Gtk.Button) -> None:
        colors: list[list[int]] = []
        for control in self._ripple_colors:
            color = control.get_rgba()
            colors.append([
                int(round(color.red * 255)), int(round(color.green * 255)), int(round(color.blue * 255))
            ])
        self._submit("ripple", {
            "speed": self._ripple_speed.get_value() / 1000,
            "brightness": int(round(self._ripple_brightness.get_value())),
            "color": colors[0], "colors": colors,
        })

    def _submit(self, operation: str, argument: Mapping[str, object]) -> None:
        step_only = operation == "brightness-step"
        if not step_only and not self._keyboard_ready():
            return
        client = self._keyboard_control
        if client is None:
            return
        command_token = self._command_lifecycle.begin()
        if command_token is None:
            return
        if operation == "welcome":
            self._welcome_row.set_subtitle("正在发送欢迎指令并恢复日常灯效…")
        elif operation == "welcome-preview":
            self._welcome_row.set_subtitle("准备试播，保留当前色槽…")
        self._command_row.set_subtitle("正在保存步进…" if step_only else "正在执行并等待 HID 回读")
        self._update()

        def worker() -> None:
            if not self._command_lifecycle.begin_execution(command_token):
                return
            error: str | None = None
            outcome_unknown = False
            status: Mapping[str, object] | None = None
            try:
                if step_only:
                    status = client.set_brightness_step(argument["step"])
                elif operation == "firmware":
                    status = client.set_firmware_effect(  # type: ignore[arg-type]
                        **argument
                    )
                elif operation == "welcome":
                    status = client.set_welcome_effect(**argument)
                elif operation == "welcome-preview":
                    status = client.preview_welcome_effect(**argument)
                else:
                    status = client.set_custom_ripple(  # type: ignore[arg-type]
                        **argument
                    )
            except Exception as command_error:
                error = str(command_error)
                outcome_unknown = (
                    command_error.outcome_unknown
                    if isinstance(command_error, KeyboardLightError)
                    else True
                )
            try:
                source = GLib.idle_add(
                    finish, error, status, outcome_unknown
                )
            except Exception:
                self._command_lifecycle.fail_closed(
                    command_token,
                    "命令可能已执行，但界面终态投递失败；"
                    "为避免重复写入，本次会话已停用键盘灯命令",
                )
            else:
                if source == 0:
                    self._command_lifecycle.fail_closed(
                        command_token,
                        "命令可能已执行，但界面拒绝终态回调；"
                        "为避免重复写入，本次会话已停用键盘灯命令",
                    )

        def finish(
            error: str | None,
            status: Mapping[str, object] | None,
            outcome_unknown: bool,
        ) -> bool:
            if error and outcome_unknown and not step_only:
                terminal_reason = (
                    f"命令终态无法确认：{error}；"
                    "为避免重复写入，本次会话已停用键盘灯命令"
                )
                if not self._command_lifecycle.fail_closed(
                    command_token, terminal_reason
                ):
                    return False
                terminal_text = f"失败：{reason_text(terminal_reason)}"
            elif not self._command_lifecycle.complete(command_token):
                return False
            elif error:
                terminal_text = f"失败：{reason_text(error)}"
            else:
                command_warning = str(_mapping(status).get("reason") or "").strip()
                terminal_text = (
                    "部分完成：已写入并通过 HID 回读；"
                    f"{reason_text(command_warning)}"
                    if command_warning
                    else "已写入，并通过 HID 回读确认"
                )
            if step_only:
                if not error:
                    terminal_text = f"Fn 亮度步进已保存为 {argument['step']}"
                    self._saved_step = None
                else:
                    self._step_row.set_subtitle(terminal_text)
            elif operation == "welcome" and not error:
                terminal_text = "欢迎指令已发送，日常参数已回读。开机效果待冷启动确认。"
                if argument["colors"]:
                    terminal_text += "请核对日常配色。"
                if self._preferences is not None:
                    try:
                        self._preferences.set("last_welcome", dict(argument))
                        self._show_welcome_history()
                    except (OSError, RuntimeError, ValueError) as save_error:
                        terminal_text += "本地记录保存失败：" + str(save_error)
            elif operation == "welcome-preview" and not error:
                terminal_text = "已启动 3 秒试播，未写入色槽和开机方案。"
            if operation in ("welcome", "welcome-preview"):
                self._welcome_row.set_subtitle(terminal_text)
            self._command_row.set_subtitle(terminal_text)
            if not error:
                reset_effect = operation in ("firmware", "ripple")
                if reset_effect:
                    self._firmware_initialized = False
                    self._ripple_initialized = False
                if status is not None:
                    # The command response is the daemon's normalized HID
                    # read-back. Publish it into the model so an older global
                    # Status collection cannot overwrite the successful click.
                    self._model.publish_keyboard_status(status)
                    self._update(status, force_controls=reset_effect)
            else:
                self._update()
            self._model.refresh_async(GLib.idle_add, queue_if_busy=True)
            return False

        try:
            thread = threading.Thread(
                target=worker, name="mechrevo-keyboard-command", daemon=True
            )
            thread.start()
        except Exception as start_error:
            if self._command_lifecycle.complete(command_token):
                self._command_row.set_subtitle(
                    f"失败：无法启动后台命令：{reason_text(str(start_error))}"
                )
                self._update()

    def close_background_work(self) -> None:
        """Make every outstanding command completion a terminal no-op."""

        self._command_lifecycle.close()


class InputNotifications:
    def __init__(self, model, preferences, notify, desktop_notify):
        self.closed = False
        self.sync = InputStateSync()
        self.preferences = preferences
        self.notify = notify
        self.desktop_notify = desktop_notify
        model.connect(lambda _summary: self.observe(model.payload))
        self.observe(model.payload)

    def observe(self, payload):
        if self.closed:
            return
        cache = _mapping(payload.get("status_cache"))
        watched = {"input_windows_key_lock", "input_fn_key_lock"}
        values = {key: capability_view(payload, key, feature_title(key)).active for key in watched}
        cached = cache.get("enabled") is True
        changes = self.sync.observe(values, source=payload.get("status_source"),
            generation=cache.get("generation") if cached else id(payload),
            fresh=not cache.get("stale", False) and not cache.get("last_error") and not payload.get("status_error"))
        for key, enabled in changes:
            text = feature_title(key) + ("：已开启" if enabled else "：已关闭")
            if self.preferences is None or self.preferences.values["state_notifications"]:
                self.notify(text)
            if self.preferences is not None and self.preferences.values["desktop_notifications"]:
                self.desktop_notify(text)


class InputPage(Adw.PreferencesPage):
    def __init__(self, model: PollingModel, *, notify=None, touchpad=None, radios=None,
                 preferences=None, desktop_notify=None, daily_controller=None,
                 hotkeys=None, notifications=None) -> None:
        super().__init__(title="设备与快捷键", icon_name="input-keyboard-symbolic")
        self._model = model
        if daily_controller is not None:
            group = Adw.PreferencesGroup(title="键盘控制")
            for operation in ("win-lock", "fn-mode"):
                add_daily_control(daily_controller, group, operation)
            self.add(group)
            camera = Adw.PreferencesGroup(title="摄像头隐私")
            add_daily_control(daily_controller, camera, "webcam")
            self.add(camera)
        self._notify = notify or (lambda text: None)
        self._native_hotkeys = NativeHotkeysGroup(hotkeys, self._notify) if hotkeys is not None else None
        if self._native_hotkeys is not None:
            self.add(self._native_hotkeys)
        self._preferences = preferences
        self._preferences_updating = False
        self._desktop_notify = desktop_notify or (lambda text: None)
        self._notifications = notifications or InputNotifications(
            model, preferences, self._notify, self._desktop_notify)
        self._session_radios = SessionControlsGroup(radios) if radios is not None else None
        self._touchpad = touchpad
        self._touchpad_current = None
        self._touchpad_dirty = False
        self._touchpad_conflict = False
        self._touchpad_error = None
        self._touchpad_updating = False
        self._touchpad_unsubscribe = None
        self._closed = False
        self._rows: dict[str, Adw.ActionRow] = {}
        self._rendered = {}
        self._state_labels: dict[str, Gtk.Label] = {}
        if self._session_radios is not None:
            self.add(self._session_radios)
        if preferences is not None:
            group = Adw.PreferencesGroup(title="Fn / Win 状态提示",
                description="应用运行期间")
            self._notification_switches = {}
            for key, title in (("state_notifications", "窗口内提示"), ("desktop_notifications", "桌面通知")):
                row = Adw.ActionRow(title=title, subtitle=preferences.error or "")
                control = Gtk.Switch(active=preferences.values[key], sensitive=preferences.error is None,
                                     valign=Gtk.Align.CENTER)
                control.set_name("session-preference-" + key)
                control.connect("state-set", self._set_notification_preference, key, row)
                row.add_suffix(control)
                self._notification_switches[key] = control
                group.add(row)
            self.add(group)
        if touchpad is not None:
            group = Adw.PreferencesGroup(title="当前会话触控板",
                description="GNOME 输入策略")
            self._touchpad_choice = Adw.ComboRow(title="待应用策略", model=Gtk.StringList.new(
                ["启用", "禁用", "连接外接鼠标时禁用"]))
            group.add(self._touchpad_choice)
            self._touchpad_status = Adw.ActionRow(title="会话策略状态", activatable=False)
            self._touchpad_apply = Gtk.Button(label="应用策略", valign=Gtk.Align.CENTER)
            self._touchpad_apply.connect("clicked", self._apply_touchpad)
            self._touchpad_status.add_suffix(self._touchpad_apply)
            self._touchpad_reset = Gtk.Button(label="使用当前策略", valign=Gtk.Align.CENTER)
            self._touchpad_reset.connect("clicked", self._reset_touchpad)
            self._touchpad_status.add_suffix(self._touchpad_reset)
            group.add(self._touchpad_status)
            self.add(group)
            self._touchpad_choice.connect("notify::selected", self._select_touchpad)
            self._touchpad_unsubscribe = touchpad.subscribe(self._refresh_touchpad)
        for group_title, feature_keys in INPUT_GROUPS:
            group = Adw.PreferencesGroup(title=group_title)
            for key in feature_keys:
                if radios is not None and key in ("system_wifi_radio", "system_bluetooth_radio"):
                    continue
                row = Adw.ActionRow(title=feature_title(key), use_markup=False)
                if key == "input_screen_rotation_hotkey":
                    state = _label("正在读取…", css="dim-label", width=24)
                    state.set_xalign(1)
                    state.set_name("screen-rotation-production-state")
                else:
                    state = _value_label()
                row.add_suffix(state)
                group.add(row)
                self._rows[key] = row
                self._state_labels[key] = state
            self.add(group)
        connect_visible(self, model, lambda _summary: self._update())
        self._update()

    def _update(self) -> None:
        if self._closed:
            return
        payload = self._model.payload
        views = input_capability_rows(payload)
        for capability, view in views:
            feature_key = capability.feature_key
            if feature_key not in self._rows or self._rendered.get(feature_key) == view:
                continue
            self._rendered[feature_key] = view
            row = self._rows[feature_key]
            row.set_subtitle(capability_subtitle_zh(view))
            row.set_tooltip_text(capability_detail_zh(view))
            text = value_text(view.value) if feature_key == "input_screen_rotation_hotkey" else status_text(view.status)
            self._state_labels[feature_key].set_label(text)
            self._state_labels[feature_key].set_tooltip_text(text)
        if self._touchpad is not None:
            self._refresh_touchpad(self._touchpad.status())

    def _refresh_touchpad(self, state):
        if self._closed:
            return
        previous = self._touchpad_current
        changed = previous is not None and state != previous
        if changed:
            self._touchpad_error = None
        mode = state.get("mode")
        if mode in TOUCHPAD_MODES:
            if not self._touchpad_dirty:
                self._touchpad_updating = True
                self._touchpad_choice.set_selected(TOUCHPAD_MODES.index(mode))
                self._touchpad_updating = False
            self._touchpad_dirty = TOUCHPAD_MODES[self._touchpad_choice.get_selected()] != mode
            if changed and previous.get("mode") != mode and self._touchpad_dirty:
                self._touchpad_conflict = True
            if not self._touchpad_dirty:
                self._touchpad_conflict = False
        self._touchpad_current = dict(state)
        self._render_touchpad()

    def _render_touchpad(self):
        state = self._touchpad_current or {}
        labels = dict(zip(TOUCHPAD_MODES, ("启用", "禁用", "连接外接鼠标时禁用")))
        writable = bool(state.get("writable")) and not self._closed
        self._touchpad_choice.set_sensitive(writable)
        self._touchpad_apply.set_sensitive(writable and self._touchpad_dirty)
        self._touchpad_reset.set_sensitive(bool(state.get("available")) and self._touchpad_dirty and not self._closed)
        text = ("当前策略：" + labels[state["mode"]] + "；实际输入效果待观察"
                if state.get("available") else state.get("reason") or "无法读取策略")
        if state.get("available") and not state.get("writable"):
            text += "；当前会话不允许修改"
        if self._touchpad_conflict:
            text += "；系统策略已被外部修改，保留你的待应用选择"
        elif self._touchpad_dirty:
            text += "；选择尚未应用"
        if self._touchpad_error:
            text += "；应用失败：" + self._touchpad_error
        self._touchpad_status.set_subtitle(text)

    def _select_touchpad(self, *_args):
        if self._touchpad_updating or self._closed:
            return
        self._touchpad_dirty = (TOUCHPAD_MODES[self._touchpad_choice.get_selected()]
                                != (self._touchpad_current or {}).get("mode"))
        self._touchpad_error = None
        if not self._touchpad_dirty:
            self._touchpad_conflict = False
        self._render_touchpad()

    def _reset_touchpad(self, _button):
        if self._closed:
            return
        self._touchpad_dirty = self._touchpad_conflict = False
        self._touchpad_error = None
        self._refresh_touchpad(self._touchpad.status())

    def _apply_touchpad(self, _button):
        if not self._touchpad_apply.get_sensitive() or self._closed:
            return
        self._touchpad_error = None
        try:
            self._touchpad.apply(TOUCHPAD_MODES[self._touchpad_choice.get_selected()])
            self._notify("触控板会话策略已更新")
        except Exception as error:
            self._refresh_touchpad(self._touchpad.status())
            self._touchpad_error = str(error)
        self._refresh_touchpad(self._touchpad.status())

    def close_background_work(self):
        self._closed = True
        self._notifications.closed = True
        if self._native_hotkeys is not None:
            self._native_hotkeys.close()
        if self._session_radios is not None:
            self._session_radios.close()
        if self._touchpad_unsubscribe is not None:
            self._touchpad_unsubscribe()
            self._touchpad_unsubscribe = None
        if self._touchpad is not None:
            self._render_touchpad()

    def _set_notification_preference(self, control, enabled, key, row):
        if self._closed or self._preferences_updating:
            return True
        try:
            self._preferences.set(key, enabled)
        except Exception as error:
            row.set_subtitle("保存失败：" + str(error))
        else:
            row.set_subtitle("已保存；应用重新启动后继续使用")
        self._preferences_updating = True
        confirmed = self._preferences.values[key]
        control.set_state(confirmed)
        control.set_active(confirmed)
        self._preferences_updating = False
        return True


class MainWindow(Adw.ApplicationWindow):
    def __init__(
        self,
        application: Adw.Application,
        model: PollingModel,
        keyboard_control: KeyboardLightClient | None = None,
        preview_client=None,
        touchpad_control=None,
        session_radios=None,
        preferences=None,
        daily_client=None,
        native_hotkeys=None,
    ) -> None:
        super().__init__(application=application, title="机械革命控制中心")
        self.set_default_size(1080, 760)
        self.set_size_request(760, 560)
        self._model = model
        self._toast_overlay = Adw.ToastOverlay()
        self._stack = Gtk.Stack(vexpand=True, hexpand=True)
        self._stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self._window_title = Adw.WindowTitle.new("概览", "机械革命控制中心")

        self._background_pages = []
        self._daily_controller = None
        def daily():
            if self._daily_controller is None:
                self._daily_controller = PreviewPage(daily_client, persistent=True)
                self._background_pages.append(self._daily_controller)
            return self._daily_controller

        notify = lambda text: self._toast_overlay.add_toast(Adw.Toast.new(text))
        self._notifications = InputNotifications(model, preferences, notify,
            application.notify_input_state if application is not None else lambda text: None)

        def lighting():
            page = LightingPage(model, keyboard_control, preferences)
            for operation in ("logo", "logo-on-lock"):
                add_daily_control(daily(), page._logo_group, operation)
            return page

        self._page_factories = {
            "overview": lambda: OverviewPage(model),
            "performance": lambda: PerformancePage(model, daily()),
            "graphics": lambda: GraphicsPage(model, self),
            "lighting": lighting,
            "input": lambda: InputPage(model, notify=notify, touchpad=touchpad_control,
                radios=session_radios, preferences=preferences, notifications=self._notifications,
                daily_controller=daily(), hotkeys=native_hotkeys),
            "power": lambda: PowerPage(model, daily()),
            "previews": lambda: PreviewPage(preview_client, on_back=self._return_to_diagnostics),
            "diagnostics": lambda: DiagnosticsPage(model, self._copy_diagnostics, daily(),
                self._ensure_page("previews"), self._open_previews),
        }

        self._sidebar = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        self._sidebar.set_size_request(210, -1)
        self._sidebar.add_css_class("navigation-sidebar")
        self._navigation_rows: list[Gtk.ListBoxRow] = []
        for section, entries in NAVIGATION:
            heading = Gtk.ListBoxRow(selectable=False, activatable=False)
            heading_label = _label(section, css="heading", width=18)
            heading_label.set_margin_top(14)
            heading_label.set_margin_bottom(6)
            heading_label.set_margin_start(14)
            heading.set_child(heading_label)
            self._sidebar.append(heading)
            for name, title, icon in entries:
                row = Gtk.ListBoxRow()
                content = Gtk.Box(spacing=10)
                content.set_margin_top(8)
                content.set_margin_bottom(8)
                content.set_margin_start(12)
                content.set_margin_end(12)
                content.append(Gtk.Image.new_from_icon_name(icon))
                content.append(_label(title, width=18))
                row.set_child(content)
                row.set_name(name)
                self._sidebar.append(row)
                self._navigation_rows.append(row)
        self._sidebar.connect("row-selected", self._on_row_selected)
        self._sidebar.select_row(self._navigation_rows[0])
        sidebar_scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        sidebar_scroll.set_child(self._sidebar)

        split = Adw.NavigationSplitView()
        split.set_sidebar(Adw.NavigationPage(child=sidebar_scroll, title="功能分类"))
        split.set_content(Adw.NavigationPage(child=self._stack, title="控制中心"))

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_show_end_title_buttons(False)
        header.set_title_widget(self._window_title)
        refresh = _icon_button("view-refresh-symbolic", "立即刷新状态")
        refresh.set_name("refresh-button")
        refresh.connect("clicked", self._on_refresh)
        header.pack_start(refresh)
        close = _icon_button("window-close-symbolic", "关闭")
        close.set_name("close-button")
        close.connect("clicked", lambda _button: self.close())
        header.pack_end(close)
        toolbar.add_top_bar(header)
        toolbar.set_content(split)
        self._toast_overlay.set_child(toolbar)
        self.set_content(self._toast_overlay)

    def _ensure_page(self, name):
        page = self._stack.get_child_by_name(name)
        if page is None:
            page = self._page_factories[name]()
            del self._page_factories[name]
            self._stack.add_named(page, name)
            if hasattr(page, "close_background_work"):
                self._background_pages.append(page)
        return page

    def close_background_work(self) -> None:
        self._notifications.closed = True
        for page in self._background_pages:
            page.close_background_work()

    def _on_refresh(self, _button: Gtk.Button) -> None:
        self._model.refresh_async(GLib.idle_add)

    def _open_previews(self) -> None:
        self._stack.set_visible_child_name("previews")
        self._window_title.set_title("短时硬件预览")

    def _return_to_diagnostics(self) -> None:
        row = next(row for row in self._navigation_rows if row.get_name() == "diagnostics")
        if self._sidebar.get_selected_row() is row:
            self._on_row_selected(self._sidebar, row)
        else:
            self._sidebar.select_row(row)

    def _on_row_selected(
        self, _sidebar: Gtk.ListBox, row: Gtk.ListBoxRow | None
    ) -> None:
        if row is None or not row.get_selectable():
            return
        name = row.get_name()
        self._ensure_page(name)
        self._stack.set_visible_child_name(name)
        for _section, entries in NAVIGATION:
            for entry_name, title, _icon in entries:
                if entry_name == name:
                    self._window_title.set_title(title)
                    return

    def _copy_diagnostics(self, body: str) -> None:
        display = Gdk.Display.get_default()
        if display is None:
            self._toast_overlay.add_toast(Adw.Toast.new("无法访问剪贴板"))
            return
        display.get_clipboard().set(body)
        self._toast_overlay.add_toast(Adw.Toast.new("诊断信息已复制"))


class MechrevoApplication(Adw.Application):
    def __init__(self, provider: StatusProvider | None = None) -> None:
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        self._keyboard_control: KeyboardLightClient | None = None
        self._preview_client = PreviewClient() if provider is None else None
        self._daily_client = DailyClient() if provider is None else None
        self._touchpad_control = TouchpadControl() if provider is None else None
        self._session_radios = SessionRadios() if provider is None else None
        self._native_hotkeys = ManagedHotkeys() if provider is None else None
        self._preferences = UiPreferences() if provider is None else None
        if provider is None:
            direct_status = ReadonlyStatusAdapter(collect_default_status)
            self._keyboard_control = KeyboardLightClient()
            adapter = DbusReadonlyAdapter(direct_status)
            adapter.on_mode_change = self._refresh_mode
            provider = CompositeStatusAdapter(adapter, self._keyboard_control)
        self._model = PollingModel(provider)
        self._window: MainWindow | None = None
        self._poll_source: int | None = None

    def do_activate(self) -> None:
        if self._window is None:
            self._window = MainWindow(self, self._model, self._keyboard_control,
                                      self._preview_client, self._touchpad_control,
                                      self._session_radios, self._preferences, self._daily_client,
                                      self._native_hotkeys)
            self._window.connect("close-request", self._on_window_close_request)
            self._poll_source = GLib.timeout_add_seconds(1, self._refresh)
        self._window.present()
        self._refresh()

    def do_shutdown(self) -> None:
        self._stop_background_work()
        Gio.Application.do_shutdown(self)

    def _on_window_close_request(self, _window: MainWindow) -> bool:
        self._stop_background_work()
        return False

    def _stop_background_work(self) -> None:
        if self._poll_source is not None:
            GLib.source_remove(self._poll_source)
            self._poll_source = None
        if self._window is not None:
            self._window.close_background_work()
        self._model.close()

    def _refresh_mode(self):
        self._model.refresh_async(GLib.idle_add, queue_if_busy=True)

    def _refresh(self) -> bool:
        self._model.refresh_async(GLib.idle_add)
        return True

    def notify_input_state(self, text):
        notification = Gio.Notification.new("输入状态变化")
        notification.set_body(text)
        notification.set_priority(Gio.NotificationPriority.LOW)
        self.send_notification("input-state", notification)


def run() -> int:
    return MechrevoApplication().run(None)
