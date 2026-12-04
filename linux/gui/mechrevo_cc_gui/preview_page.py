"""Finite short previews with asynchronous admission, polling and cancellation."""
import json
import threading
import uuid
from gi.repository import Adw, Gdk, GLib, Gtk
from mechrevo_cc.preview_requests import OPERATIONS, PreviewRequest
from mechrevo_cc.daily_controls import DailyRequest, OPERATIONS as DAILY_OPERATIONS, BOOLEAN_FIELDS
from mechrevo_cc.logo_preview import PreviewError
from mechrevo_cc.validation_profiles import validation_variant_names
from mechrevo_cc.profile_sync_policy import CUSTOM_PROFILES
from .daily_page import CUSTOM_PROFILE_LABELS
from .preview_protocol import PreviewCallError

PHASES = {"authorizing": "等待授权", "preflight": "正在检查条件", "executing": "正在准备事务", "applying": "正在应用",
          "active": "五秒预览中", "restoring": "正在确认恢复", "finished": "已结束"}
COLORS = (("白色", "white", [255, 255, 255]), ("红色", "red", [255, 0, 0]),
          ("绿色", "green", [0, 255, 0]), ("蓝色", "blue", [0, 0, 255]),
          ("黄色", "yellow", [255, 255, 0]), ("青色", "cyan", [0, 255, 255]),
          ("紫色", "purple", [255, 0, 255]))

class PreviewPage(Adw.PreferencesPage):
    def __init__(self, client=None, *, persistent=False, on_back=None):
        self.persistent = persistent
        super().__init__(title="日常设置" if persistent else "短时预览", icon_name="preferences-system-symbolic" if persistent else "media-playback-start-symbolic")
        self.widget_prefix = "daily-controls-" if persistent else "hardware-preview-"
        self.client = client
        self.closed = False
        self.busy = False
        self.rpc_method = None
        self._queued_call = None
        self.available = False
        self.available_operations = set()
        self.request_id = None
        self.operation_id = None
        self.record = None
        self.entries = []
        self.inline_controls = []
        self.current_state = {}
        self.hardware_blocker = None
        self.lock_policy_status = {}
        self.operation_results = {}
        self.submitted_operation = None
        self.request_type = DailyRequest if persistent else PreviewRequest
        self.operation_labels = DAILY_OPERATIONS if persistent else OPERATIONS
        self.operations = list(self.operation_labels)
        self.variants = validation_variant_names()
        if on_back is not None:
            navigation = Adw.PreferencesGroup()
            row = Adw.ActionRow(title="诊断与测试")
            back = Gtk.Button(label="返回诊断", valign=Gtk.Align.CENTER)
            back.set_name("return-to-diagnostics")
            back.connect("clicked", lambda _button: on_back())
            row.add_suffix(back)
            navigation.add(row)
            self.add(navigation)
        group = Adw.PreferencesGroup(title="应用后保持到下一次修改" if persistent else "预览五秒后恢复原状态",
            description="退出窗口不会撤销。重启服务只读取现状；重启电脑后以固件状态为准。" if persistent else "用于核对本机控制效果；持续设置在各功能页直接应用。")
        self.group = group
        self.service = Adw.ActionRow(title="日常控制服务" if persistent else "预览服务", subtitle="尚未启用", activatable=False)
        self.reconnect = Gtk.Button(label="重新连接", valign=Gtk.Align.CENTER, sensitive=False)
        self.reconnect.set_name(self.widget_prefix + "reconnect")
        self.reconnect.connect("clicked", lambda *_: self._reconnect())
        self.service.add_suffix(self.reconnect)
        group.add(self.service)
        self.current = Adw.ActionRow(title="当前硬件状态", subtitle="等待读取", activatable=False)
        self.current.set_visible(persistent)
        group.add(self.current)
        self.operation = self._choice(group, "功能", list(self.operation_labels.values()))
        self.target = self._choice(group, "目标开关", ["开启", "关闭"])
        self.mode = self._choice(group, "目标性能模式", ["办公", "均衡", "狂暴"])
        self.custom_map = self._choice(group, "自定义档的 Linux 电源方案", CUSTOM_PROFILE_LABELS)
        self.effect = self._choice(group, "Logo 灯效", ["单色", "呼吸", "混色", "关闭"])
        self.color = self._choice(group, "Logo 颜色", [row[0] for row in COLORS])
        self.rgb_row = Adw.ActionRow(title="Logo 单色 RGB", subtitle="选择颜色；关闭灯光请使用“关闭”效果")
        self.rgb = Gtk.ColorButton(use_alpha=False, valign=Gtk.Align.CENTER)
        white = Gdk.RGBA()
        white.parse("#ffffff")
        self.rgb.set_rgba(white)
        self.rgb.connect("notify::rgba", lambda *_: self._controls())
        self.rgb_row.add_suffix(self.rgb)
        group.add(self.rgb_row)
        self.brightness = self._choice(group, "Logo 亮度", ["1", "2", "3", "4"])
        self.brightness.set_selected(3)
        self.variant = self._choice(group, "冻结 Custom 变体", list(self.variants))
        self.operation.connect("notify::selected", lambda *_: self._controls())
        self.effect.connect("notify::selected", lambda *_: self._controls())
        self.brightness.connect("notify::selected", lambda *_: self._controls())
        actions = Adw.ActionRow(title="应用设置" if persistent else "执行与恢复", activatable=False)
        self.start = Gtk.Button(label="应用并保持" if persistent else "预览五秒", valign=Gtk.Align.CENTER, sensitive=False)
        self.start.set_name(self.widget_prefix + "start")
        self.cancel = Gtk.Button(label="取消待处理" if persistent else "取消并恢复", valign=Gtk.Align.CENTER, sensitive=False)
        self.cancel.set_name(self.widget_prefix + "cancel")
        self.start.connect("clicked", lambda *_: self._start())
        self.cancel.connect("clicked", lambda *_: self._cancel())
        actions.add_suffix(self.start)
        actions.add_suffix(self.cancel)
        group.add(actions)
        self.actions = actions
        self.outcome = Adw.ActionRow(title="任务结果", subtitle="尚未提交", activatable=False)
        self.outcome.set_name(self.widget_prefix + "outcome")
        self.copy = Gtk.Button(label="复制结果", valign=Gtk.Align.CENTER, sensitive=False)
        self.copy.set_name(self.widget_prefix + "copy-result")
        self.copy.connect("clicked", self._copy_result)
        self.outcome.add_suffix(self.copy)
        group.add(self.outcome)
        self.add(group)
        self._controls()
        self.timer = GLib.timeout_add(500, self._tick) if client else None
        if client:
            self._tick()

    @staticmethod
    def _choice(group, title, values):
        row = Adw.ComboRow(title=title, model=Gtk.StringList.new(values))
        group.add(row)
        return row

    def arguments(self):
        op = self.operations[self.operation.get_selected()]
        if op in BOOLEAN_FIELDS:
            return op, {"enabled": self.target.get_selected() == 0}
        if op == "fixed-mode":
            return op, {"mode": ("office", "balanced", "turbo")[self.mode.get_selected()]}
        if op == "custom-profile-map":
            return op, {"custom_profile": CUSTOM_PROFILES[self.custom_map.get_selected()]}
        if op == "custom-variant":
            return op, {"variant": self.variants[self.variant.get_selected()]}
        if op == "default-fan":
            return op, {}
        effect = ("single", "breathing", "mix", "off")[self.effect.get_selected()]
        if effect == "off":
            return op, {"state": "off"}
        args = {"state": "on", "effect": effect, "brightness": self.brightness.get_selected() + 1}
        _, color, rgb = COLORS[self.color.get_selected()]
        if effect == "single":
            rgba = self.rgb.get_rgba()
            args["rgb"] = [round(value * 255) for value in (rgba.red, rgba.green, rgba.blue)]
        elif effect == "breathing":
            args["color"] = color
        return op, args

    def _controls(self):
        op = self.operations[self.operation.get_selected()]
        self.target.set_visible(op in BOOLEAN_FIELDS)
        self.mode.set_visible(op == "fixed-mode")
        self.custom_map.set_visible(op == "custom-profile-map")
        self.variant.set_visible(op == "custom-variant")
        self.effect.set_visible(op == "logo")
        self.color.set_visible(op == "logo" and self.effect.get_selected() == 1)
        self.rgb_row.set_visible(op == "logo" and self.effect.get_selected() == 0)
        self.brightness.set_visible(op == "logo" and self.effect.get_selected() < 3)
        pending = self.request_id is not None
        for row in (self.operation, self.target, self.mode, self.custom_map, self.variant, self.effect, self.color, self.rgb_row, self.brightness):
            row.set_sensitive(not self.closed)
        validation_error = None
        try:
            operation, arguments = self.arguments()
            self.request_type.parse(operation, json.dumps(arguments))
        except PreviewError:
            validation_error = "当前颜色量化后为全黑，请选择更亮的颜色，或使用“关闭”效果"
        guidance = ("选择模式会退出强冷；开启跟随后同步系统电源方案" if op == "fixed-mode" else
                    "保存后在下次进入自定义档时生效" if op == "custom-profile-map" else
                    "强冷保持到下一次修改；实体变化以硬件回读为准" if op == "fan-boost" else
                    "设置关机后的 USB 供电；点击应用不会关闭电脑" if op == "shutdown-usb" else
                    "设置恢复外部供电后的自动开机；使用本机 EC 控制" if op == "ac-recovery" else
                    "应用后保持；取消仅在提交前生效")
        self.actions.set_subtitle(validation_error or (guidance if self.persistent else "提交后预览五秒并恢复原状态"))
        recovery_unknown = bool(self.record and self.record.get("recovery_unconfirmed"))
        self.start.set_sensitive(self.available and op in self.available_operations
                                 and not pending and not recovery_unknown and not self.closed and not validation_error)
        self.cancel.set_sensitive(pending and self.operation_id is not None and not self.closed
                                  and self._queued_call is None)
        self.reconnect.set_sensitive(self.client is not None and not pending and not recovery_unknown
                                     and not self.busy and not self.closed)
        self.copy.set_sensitive(self.record is not None and not self.closed)
        for operation, row, button in self.entries:
            text = self.service.get_subtitle()
            if self.available and operation not in self.available_operations:
                text = "服务未提供此功能"
            if operation in self.operation_results:
                text += "；最近任务：" + self.operation_results[operation]
            if pending and operation != self.submitted_operation:
                text += "；请先结束当前任务"
            row.set_subtitle(text)
            button.set_sensitive(not self.closed and (not pending or operation == self.submitted_operation))
        for control in self.inline_controls:
            control.update()

    def add_entry(self, group, operation, navigate):
        """Feature pages share this task controller; navigation never submits."""
        if operation not in self.operations:
            raise ValueError(operation)
        row = Adw.ActionRow(title=self.operation_labels[operation] + (" · 日常设置" if self.persistent else " · 五秒预览"), activatable=False)
        button = Gtk.Button(label="配置设置" if self.persistent else "配置预览", valign=Gtk.Align.CENTER)
        button.set_name(("daily-entry-" if self.persistent else "preview-entry-") + operation)
        def clicked(*_):
            if self.closed or (self.request_id and operation != self.submitted_operation):
                return
            self.operation.set_selected(self.operations.index(operation))
            navigate()
        button.connect("clicked", clicked)
        row.add_suffix(button)
        group.add(row)
        self.entries.append((operation, row, button))
        self._controls()
        return row, button

    def _outcome(self, text):
        self.outcome.set_subtitle(text)
        if self.submitted_operation:
            self.operation_results[self.submitted_operation] = text

    def _run(self, method, arguments, callback):
        if self.closed:
            return
        if self.busy:
            if method in ("Start", "Cancel") and self._queued_call is None:
                # Preserve a deliberate click during a background read. It is
                # dispatched once on the same connection, never replayed.
                self._queued_call = (method, arguments, callback)
                self._controls()
            return
        self.busy = True
        self.rpc_method = method
        self._controls()
        def finish(payload, error):
            if not self.closed:
                self.busy = False
                self.rpc_method = None
                try:
                    callback(payload, error)
                finally:
                    queued, self._queued_call = self._queued_call, None
                    if queued is not None:
                        self._run(*queued)
                    self._controls()
            return GLib.SOURCE_REMOVE
        def worker():
            try:
                if method == "Reconnect":
                    self.client.reconnect()
                    result = {"ok": True}
                else:
                    result = self.client.call(method, *arguments)
                GLib.idle_add(finish, result, None)
            except Exception as error:
                GLib.idle_add(finish, None, error)
        try:
            threading.Thread(target=worker, name="preview-client", daemon=True).start()
        except Exception as error:
            finish(None, PreviewCallError(str(error), outcome_unknown=False))

    def _start(self):
        if not self.start.get_sensitive():
            return
        operation, arguments = self.arguments()
        self.start_request(operation, arguments)

    def start_request(self, operation, arguments):
        if (self.closed or (self.busy and self.rpc_method != "Status") or self.request_id or not self.available
                or operation not in self.available_operations
                or (self.record and self.record.get("recovery_unconfirmed"))):
            return
        self.request_type.parse(operation, json.dumps(arguments))
        self.submitted_operation = operation
        self.request_id = uuid.uuid4().hex
        self.operation_id = None
        self.record = None
        self._outcome("正在提交；退出窗口不会撤销已提交设置" if self.persistent else "正在提交；关闭窗口会请求取消并恢复")
        def accepted(payload, error):
            if error:
                if getattr(error, "outcome_unknown", True):
                    self._outcome("提交结果未知，正在查询；不会重复提交：" + str(error))
                else:
                    self.request_id = None
                    self.available = False
                    self._outcome("请求未提交：" + str(error))
            elif not payload["ok"]:
                self._result(payload, None)
            else:
                self._record(payload["result"])
        self._run("Start", (self.request_id, operation, json.dumps(arguments)), accepted)
        return True

    def _record(self, record):
        self.record = record
        self.operation_id = record["operation_id"]
        text = PHASES.get(record["phase"], record["phase"])
        if record["phase"] == "finished":
            self.available = False  # Recheck broker readiness before another request.
            if record.get("recovery_unconfirmed"):
                text = "设置结果未知；已阻止后续设置，请保留结果并核对设备" if self.persistent else "恢复未确认；服务已阻止后续预览"
            elif self.persistent:
                text = ("已提交并保持；" + ("目标回读一致" if record.get("target_confirmed") else "当前状态回读未确认，请刷新核对")) if record.get("committed") else (
                    "已取消授权，未更改设置" if record.get("error_code") in ("not-authorized", "cancelled") else "设置未提交")
                if record.get("committed") and record.get("ppd_sync"):
                    sync = record["ppd_sync"]
                    text += "；" + ({"confirmed": "系统电源方案已同步", "mode-changed": "模式随后变化，以当前硬件为准",
                                     "disabled": "跟随已关闭，系统电源方案保持原状"}.get(
                        sync["state"], "系统电源方案同步失败：" + str(sync.get("error"))))
                if record.get("current"):
                    self._current(record["current"])
            elif record.get("rollback_confirmed"):
                text = "已恢复原状态；" + ("目标回读已确认" if record.get("target_confirmed") else "目标未确认")
                if record.get("termination") == "cancelled":
                    text += "；已取消"
            else:
                text = "预览未执行"
            self.request_id = None
        if record.get("error"):
            text += "；" + record["error"]
        self._outcome(text)

    def _cancel(self):
        if self.cancel.get_sensitive():
            self._run("Cancel", (self.operation_id,), self._result)

    def _result(self, payload, error):
        if payload and payload.get("request_not_accepted") is True:
            self.request_id = None
            self.operation_id = None
            self.available = False
            self._outcome("已确认请求未接纳，未执行操作：" + payload["error"]["message"])
            return
        if error or not payload["ok"]:
            message = str(error) if error else payload["error"]["message"]
            self._outcome("任务结果暂不可确认，保留请求并继续查询：" + message)
        else:
            self._record(payload["result"])

    def _reconnect(self):
        if not self.reconnect.get_sensitive():
            return
        self.available = False
        def connected(_payload, error):
            self.service.set_subtitle("重新连接失败：" + str(error) if error else "已重新连接，正在读取可用状态")
        self._run("Reconnect", (), connected)

    def result_json(self):
        return json.dumps(self.record, ensure_ascii=False, indent=2, sort_keys=True) if self.record else ""

    def _copy_result(self, _button):
        display = Gdk.Display.get_default()
        if display is not None and self.record is not None:
            display.get_clipboard().set(self.result_json())

    def _tick(self):
        if self.closed:
            return GLib.SOURCE_REMOVE
        if self.busy:
            return GLib.SOURCE_CONTINUE
        if self.request_id:
            self._run("Get" if self.operation_id else "Find",
                      (self.operation_id or self.request_id,), self._result)
        else:
            def status(payload, error):
                result = payload.get("result", {}) if payload and payload.get("ok") else {}
                self.available = result.get("enabled") is True and not result.get("busy")
                self.available_operations = set(result.get("operations", []))
                self.hardware_blocker = result.get("hardware_blocker")
                self.lock_policy_status = result.get("lock_policy", {})
                message = "已连接；各功能执行前仍需授权和条件检查" if self.available else (
                    result.get("blocker") or ("历史记录已满，需核对并归档" if result.get("history_full") else
                    "其他任务正在进行" if result.get("busy") else "控制未启用或服务不可用"))
                self.service.set_subtitle(message)
                if self.persistent:
                    if isinstance(result.get("current"), dict):
                        self._current(result["current"])
                    else:
                        self.current_state = {}
                        self.current.set_subtitle("当前状态暂不可读；" + message)
            self._run("Status", (), status)
        return GLib.SOURCE_CONTINUE

    def _current(self, state):
        self.current_state = state
        win = "锁定" if state.get("win_key_locked") is True else "可用" if state.get("win_key_locked") is False else "未知"
        fn = "多媒体优先（待实测）" if state.get("fn_key_enabled") is True else "F 键优先（Fn 触发多媒体）" if state.get("fn_key_enabled") is False else "未知"
        effect = {"single": "单色", "breathing": "呼吸", "mix": "混色"}.get(state.get("logo_effect_name"), "未知")
        brightness = state.get("logo_brightness")
        logo = "关闭" if brightness == 0 else f"{effect} / 亮度 {brightness}"
        mode = {"office": "办公", "balanced": "均衡", "turbo": "狂暴", "custom": "自定义"}.get(state.get("mode_name"), "未知")
        boost = "开启" if state.get("fan_boost") is True else "关闭" if state.get("fan_boost") is False else "未知"
        def power(field):
            return "开启" if state.get(field) is True else "关闭" if state.get(field) is False else "未知"
        self.current.set_subtitle(f"模式：{mode}；强冷：{boost}；Win：{win}；Fn：{fn}；Logo：{logo}；"
                                 f"关机 USB：{power('usb_charger_enabled')}；来电开机：{power('ac_recovery_enabled')}。下方为待应用选择。")

    def close_background_work(self):
        if self.closed:
            return
        self.closed = True
        self._queued_call = None
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = None
        if self.client:
            self.client.close()
        self._controls()
