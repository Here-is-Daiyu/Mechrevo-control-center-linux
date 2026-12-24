"""Inline feature editors sharing one serialized daily-settings controller."""
from gi.repository import Adw, Gdk, GLib, Gtk
from mechrevo_cc.daily_controls import BOOLEAN_FIELDS
from mechrevo_cc.profile import LOGO_BREATHING_COLORS, logo_color_raw
from mechrevo_cc.profile_sync_policy import CUSTOM_PROFILES

COLORS = tuple((label, name, list(LOGO_BREATHING_COLORS[name][1])) for label, name in (
    ("白色", "white"), ("红色", "red"), ("绿色", "green"), ("蓝色", "blue"),
    ("黄色", "yellow"), ("青色", "cyan"), ("紫色", "purple")))

SWITCH_LABELS = {
    "webcam": "内置摄像头（RGB / IR）",
    "win-lock": "Win 键锁定",
    "fan-boost": "强冷",
    "shutdown-usb": "关机 USB 供电",
    "ac-recovery": "来电开机",
    "logo-on-lock": "锁屏关闭 Logo",
    "profile-follow": "跟随硬件性能档",
}
FN_CHOICES = ("F 键优先（Fn 触发多媒体）", "多媒体优先（Fn 触发 F 键，待实测）")
PRESET_MODES = ("office", "balanced", "turbo")
CUSTOM_PROFILE_LABELS = ("保持当前方案", "节能", "平衡", "性能")


def add_daily_control(controller, group, operation):
    control = InlineDailySwitch if operation in SWITCH_LABELS else InlineDailyControl
    return control(controller, group, operation)


class InlineDailySwitch:
    """The switch follows confirmed state; a gesture submits one existing request."""
    def __init__(self, controller, group, operation):
        self.controller, self.operation = controller, operation
        self.value = None
        self.updating = False
        self.row = Adw.ActionRow(title=SWITCH_LABELS[operation], use_markup=False)
        self.toggle = Gtk.Switch(valign=Gtk.Align.CENTER)
        self.toggle.set_name("daily-switch-" + operation)
        self.toggle.connect("state-set", self._set_state)
        self.row.add_suffix(self.toggle)
        self.row.set_activatable_widget(self.toggle)
        group.add(self.row)
        controller.inline_controls.append(self)
        self.update()

    def _set_state(self, toggle, target):
        if self.updating:
            return False
        if toggle.get_sensitive() and type(self.value) is bool and target != self.value:
            self.controller.start_request(self.operation, {"enabled": target})
        self.update()
        return True  # Only the next read/receipt moves the confirmed switch.

    def update(self):
        c, op = self.controller, self.operation
        value = c.current_state.get(BOOLEAN_FIELDS[op])
        known = type(value) is bool
        if known:
            self.value = value
        ready = c.available and op in c.available_operations
        pending = c.request_id is not None
        uncertain = bool(c.record and c.record.get("recovery_unconfirmed"))
        self.updating = True
        try:
            if self.value is not None:
                self.toggle.set_state(self.value)
                self.toggle.set_active(self.value)
        finally:
            self.updating = False
        self.toggle.set_sensitive(known and ready and not pending and not c.closed and not uncertain)
        text = "开启" if value is True else "关闭" if value is False else "状态暂不可读"
        if op == "shutdown-usb" and known:
            text = f"设置已{text} · 关机后实际供电还取决于固件条件"
        detail = c.operation_results.get(op)
        if pending and c.submitted_operation == op:
            text += " · 正在处理"
        elif detail and c.submitted_operation == op:
            if uncertain:
                text += " · 结果未知，请核对设备"
            elif not c.record:
                text += " · 提交失败"
            elif not c.record.get("committed"):
                text += (" · 已取消授权" if c.record.get("error_code") in ("not-authorized", "cancelled")
                         else " · 未提交")
            elif not c.record.get("target_confirmed"):
                text += " · 等待确认"
        elif not ready:
            text += " · 暂不可用"
        tip = "锁屏关闭，解锁恢复；关闭窗口后仍生效。" if op == "logo-on-lock" else None
        if op == "webcam":
            tip = "同时控制彩色和红外摄像头。反向切换需等待 15 秒。"
        if op == "profile-follow":
            tip = "只控制 Linux 电源方案。关闭时仍可切换硬件性能档。"
        self.row.set_subtitle(text)
        self.row.set_tooltip_text("\n".join(filter(None, (
            detail, tip, c.lock_policy_status.get("error") if op == "logo-on-lock" else None,
            None if ready else c.hardware_blocker or c.service.get_subtitle()))))


class InlineDailyControl:
    def __init__(self, controller, group, operation):
        self.controller, self.operation = controller, operation
        self.dirty = False
        self.updating = True
        self.initialized = False
        self.submitted_request = None
        self.revision = 0
        self.submitted_revision = None
        self.rows = []
        self.render_source = None
        if operation == "fixed-mode":
            self.choice = self._choice(group, "运行模式", ("办公", "均衡", "狂暴", "选择预设"))
            self.choice.set_selected(len(PRESET_MODES))
        elif operation == "logo":
            self.choice = self._choice(group, "Logo 灯效", ("关闭", "单色", "呼吸", "混色"))
            self.preset = self._choice(group, "默认颜色", tuple(row[0] for row in COLORS) + ("自定义",))
            self.preset.connect("notify::selected", self._preset_changed)
            self.rgb_row = Adw.ActionRow(title="自定义颜色")
            self.rgb = Gtk.ColorButton(use_alpha=False, valign=Gtk.Align.CENTER)
            color = Gdk.RGBA(); color.parse("#ffffff"); self.rgb.set_rgba(color)
            self.rgb.connect("notify::rgba", self._changed)
            self.rgb_row.add_suffix(self.rgb); group.add(self.rgb_row)
            self.rows.append(self.rgb_row)
            self.color = self._choice(group, "呼吸颜色", tuple(row[0] for row in COLORS))
            self.brightness = self._choice(group, "亮度", ("1", "2", "3", "4"))
            self.brightness.set_selected(3)
        elif operation == "fn-mode":
            self.choice = self._choice(group, "Fn 优先模式", FN_CHOICES)
        elif operation == "custom-profile-map":
            self.choice = self._choice(group, "自定义档对应的 Linux 方案", CUSTOM_PROFILE_LABELS)
        else:
            raise ValueError(operation)
        self.button = Gtk.Button(label="保存" if operation == "custom-profile-map" else "应用", valign=Gtk.Align.CENTER)
        self.button.add_css_class("suggested-action")
        self.button.set_name("daily-apply-" + operation)
        self.button.connect("clicked", self._apply)
        self.choice.add_suffix(self.button)
        self.reset = Gtk.Button(label="还原", valign=Gtk.Align.CENTER)
        self.reset.set_name("daily-reset-" + operation)
        self.reset.connect("clicked", self._reset)
        self.choice.add_suffix(self.reset)
        if operation == "fixed-mode":
            self.choice.set_tooltip_text("切换运行模式会退出强冷；开启跟随时同步系统电源方案。")
        controller.inline_controls.append(self)
        self.updating = False
        self.update()

    def _choice(self, group, title, choices):
        row = Adw.ComboRow(title=title, model=Gtk.StringList.new(choices))
        row.connect("notify::selected", self._changed)
        group.add(row); self.rows.append(row)
        return row

    def _changed(self, *_args):
        if self.updating:
            return
        self.dirty = True
        self.revision += 1
        if hasattr(self, "button"):
            # ComboRow is still closing its popover inside notify::selected.
            # Defer rendering, and never disable editors for background reads.
            if self.render_source is None:
                self.render_source = GLib.idle_add(self._render_changed)

    def _render_changed(self):
        self.render_source = None
        if not self.controller.closed:
            self.update()
        return GLib.SOURCE_REMOVE

    def _preset_changed(self, *_args):
        if self.updating:
            return
        index = self.preset.get_selected()
        if index < len(COLORS):
            self.updating = True
            rgba = Gdk.RGBA(); rgba.red, rgba.green, rgba.blue = (v/255 for v in COLORS[index][2]); rgba.alpha = 1
            self.rgb.set_rgba(rgba)
            self.updating = False
        self._changed()

    def _reset(self, *_args):
        self.revision += 1
        self.dirty = False
        self.update()

    def arguments(self):
        selected = self.choice.get_selected()
        if self.operation == "fn-mode":
            return {"enabled": selected == 1}
        if self.operation == "fixed-mode":
            if selected >= len(PRESET_MODES):
                raise ValueError("请选择要切换的预设模式")
            return {"mode": PRESET_MODES[selected]}
        if self.operation == "custom-profile-map":
            if selected >= len(CUSTOM_PROFILES):
                raise ValueError("请选择 Linux 电源方案")
            return {"custom_profile": CUSTOM_PROFILES[selected]}
        if selected == 0:
            return {"state": "off"}
        effect = ("off", "single", "breathing", "mix")[selected]
        result = {"state": "on", "effect": effect, "brightness": self.brightness.get_selected()+1}
        if effect == "single":
            if self.preset.get_selected() < len(COLORS):
                result["rgb"] = COLORS[self.preset.get_selected()][2]
            else:
                rgba = self.rgb.get_rgba()
                result["rgb"] = [round(v*255) for v in (rgba.red, rgba.green, rgba.blue)]
        elif effect == "breathing":
            result["color"] = COLORS[self.color.get_selected()][1]
        return result

    def _apply(self, *_args):
        if self.button.get_sensitive():
            if self.controller.start_request(self.operation, self.arguments()):
                self.submitted_request = self.controller.request_id
                self.submitted_revision = self.revision

    def update(self):
        c, op = self.controller, self.operation
        if (self.submitted_request and c.record and c.record.get("request_id") == self.submitted_request
                and c.record.get("phase") == "finished"):
            if c.record.get("committed") and self.revision == self.submitted_revision:
                self.dirty = False
            self.submitted_request = None
        state = c.current_state
        current = "未读取"
        selected = None
        if op == "fn-mode":
            value = state.get(BOOLEAN_FIELDS[op])
            if type(value) is bool:
                selected = int(value)
                current = FN_CHOICES[selected]
        elif op == "fixed-mode":
            mode = state.get("mode_name")
            current = {"office": "办公", "balanced": "均衡", "turbo": "狂暴", "custom": "自定义"}.get(mode, "未读取")
            selected = PRESET_MODES.index(mode) if mode in PRESET_MODES else len(PRESET_MODES)
        elif op == "custom-profile-map":
            mapping = state.get("custom_profile")
            if mapping in CUSTOM_PROFILES:
                selected = CUSTOM_PROFILES.index(mapping)
                current = CUSTOM_PROFILE_LABELS[selected]
        else:
            brightness = state.get("logo_brightness")
            effect = state.get("logo_effect_name")
            if brightness == 0:
                selected, current = 0, "关闭"
            elif brightness in (1, 2, 3, 4) and effect in ("single", "breathing", "mix"):
                selected = ("off", "single", "breathing", "mix").index(effect)
                current = ("关闭", "单色", "呼吸", "混色")[selected] + f" · 亮度 {brightness}"
        if not self.dirty and selected is not None:
            self.updating = True
            if self.choice.get_selected() != selected:
                self.choice.set_selected(selected)
            if op == "logo" and selected:
                self.brightness.set_selected(state["logo_brightness"]-1)
                if effect == "single":
                    rgb = state.get("logo_rgb_raw") or [state.get("logo_"+c+"_raw") for c in ("red", "green", "blue")]
                    if isinstance(rgb, list) and len(rgb) == 3:
                        if all(type(v) is int and 0 <= v <= 50 for v in rgb):
                            color = Gdk.RGBA()
                            color.red, color.green, color.blue, color.alpha = *((v*51+9)//10/255 for v in rgb), 1
                            self.rgb.set_rgba(color)
                            self.preset.set_selected(next((i for i, row in enumerate(COLORS)
                                if [logo_color_raw(v) for v in row[2]] == rgb), len(COLORS)))
                elif effect == "breathing":
                    self.color.set_selected(next((i for i, row in enumerate(COLORS)
                        if LOGO_BREATHING_COLORS[row[1]][0] == state.get("logo_breathing_color")), 0))
            self.updating = False
        valid, error = True, None
        try:
            import json
            c.request_type.parse(op, json.dumps(self.arguments()))
        except Exception as exc:
            valid, error = False, str(exc)
        pending = c.request_id is not None
        ready = c.available and op in c.available_operations
        for row in self.rows:
            row.set_sensitive(not c.closed)
        self.button.set_sensitive(ready and not pending and not c.closed and valid
                                  and not (c.record and c.record.get("recovery_unconfirmed")))
        self.reset.set_visible(self.dirty)
        self.reset.set_sensitive(not c.closed and not pending)
        if op == "logo":
            effect = self.choice.get_selected()
            self.button.set_label("重新应用" if not self.dirty and selected in (1, 2, 3) else "应用")
            self.preset.set_visible(effect == 1)
            self.rgb_row.set_visible(effect == 1 and self.preset.get_selected() == len(COLORS))
            self.color.set_visible(effect == 2)
            self.brightness.set_visible(effect > 0)
        text = "当前：" + current
        detail = c.operation_results.get(op)
        if pending and c.submitted_operation == op:
            text += " · 正在处理"
        elif detail:
            if c.record and c.record.get("operation") == op:
                text += " · " + ("结果未知" if c.record.get("recovery_unconfirmed") else
                                  "已应用" if c.record.get("committed") else
                                  "未授权，未更改" if c.record.get("error_code") in ("not-authorized", "cancelled") else "未更改")
            else:
                text += " · 上次结果见提示"
        elif not ready:
            text += " · 暂不可用"
        if error:
            text += " · 请选择预设" if op == "fixed-mode" else " · 设置不可用"
        if self.dirty and not pending:
            text += " · 待应用"
        self.choice.set_subtitle(text)
        tips = [detail, error, None if ready else (c.hardware_blocker or c.service.get_subtitle())]
        if op == "custom-profile-map":
            tips.append("开启跟随后，下次进入硬件自定义档时使用。保存不会立即切换。")
        if self.dirty:
            tips.append("选择项尚未应用")
        self.choice.set_tooltip_text("\n".join(t for t in tips if t))
