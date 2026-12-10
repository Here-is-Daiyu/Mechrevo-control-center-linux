"""Named committed controls for accepted local hardware protocols."""
from __future__ import annotations

import errno
import json
import time
from pathlib import Path
from contextlib import nullcontext
from .backend import (Backend, snapshot_dict, SUPPORT_WEBCAM, SUPPORT_DAILY_CONTROLS, SUPPORT_LID_LOGO,
                      SUPPORT_DAILY_PERFORMANCE, SUPPORT_DAILY_POWER, SUPPORT_USB_CHARGER_READ,
                      SUPPORT_AC_RECOVERY_READ, DAILY_POWER_USB_CHARGER, DAILY_POWER_AC_RECOVERY,
                      INPUT_WIN_KEY_LOCKED, INPUT_FN_KEY_ENABLED)
from .logo_preview import LogoPreviewRequest
from .task_validation import TaskError, require_not_cancelled
from .preview_requests import PreviewRequest, OPERATIONS as PREVIEW_OPERATIONS, parse_argument_object
from .preview_native import lease_state
from .profile import LOGO_EFFECT_VALUES, LOGO_BREATHING_COLORS, logo_color_raw
from .profile_sync_policy import CUSTOM_PROFILES
from .status import machine_status

OPERATIONS = {name: PREVIEW_OPERATIONS[name] for name in ("win-lock", "fn-mode", "logo", "fixed-mode", "fan-boost")}
OPERATIONS.update({"shutdown-usb": "关机 USB 供电", "ac-recovery": "来电自动开机"})
OPERATIONS["logo-on-lock"] = "锁屏关闭 Logo"
PROFILE_OPERATIONS = {"profile-follow": "跟随硬件性能档", "custom-profile-map": "自定义档的 Linux 电源方案"}
OPERATIONS.update(PROFILE_OPERATIONS)
OPERATIONS["webcam"] = "内置摄像头"
POLICY_ACTIONS = {name: "org.mechrevo.controlcenter.set-" + name for name in OPERATIONS}
POWER_OPERATIONS = {
    "shutdown-usb": (DAILY_POWER_USB_CHARGER, "usb_charger_enabled", SUPPORT_USB_CHARGER_READ),
    "ac-recovery": (DAILY_POWER_AC_RECOVERY, "ac_recovery_enabled", SUPPORT_AC_RECOVERY_READ),
}
BOOLEAN_FIELDS = {"webcam": "webcam_enabled", "win-lock": "win_key_locked", "fn-mode": "fn_key_enabled", "fan-boost": "fan_boost",
                  "logo-on-lock": "logo_off_on_lock",
                  "profile-follow": "follow_hardware",
                  **{op: field for op, (_selector, field, _support) in POWER_OPERATIONS.items()}}


class DailyRequest(PreviewRequest):
    @classmethod
    def parse(cls, operation, raw):
        if operation not in OPERATIONS:
            raise TaskError("unsupported-operation", "此功能没有日常设置入口")
        if operation == "custom-profile-map":
            args = parse_argument_object(raw)
            if set(args) != {"custom_profile"} or args["custom_profile"] not in CUSTOM_PROFILES:
                raise TaskError("invalid-argument", "请选择有效的 Linux 电源方案")
            return cls(operation, json.dumps(args, sort_keys=True, separators=(",", ":")))
        if operation in POWER_OPERATIONS or operation in ("logo-on-lock", "profile-follow", "webcam"):
            args = parse_argument_object(raw)
            if set(args) != {"enabled"} or type(args["enabled"]) is not bool:
                raise TaskError("invalid-argument", "expected exactly one boolean: enabled")
            return cls(operation, json.dumps(args, sort_keys=True, separators=(",", ":")))
        return super().parse(operation, raw)

    @property
    def policy_action(self):
        return POLICY_ACTIONS[self.operation]


class DailyError(TaskError):
    def __init__(self, code, message, *, attempted=False, uncertain=False):
        super().__init__(code, message)
        self.attempted = attempted
        self.uncertain = uncertain


def target_matches(request, state):
    if request.operation == "custom-profile-map":
        return state.get("custom_profile") == request.arguments["custom_profile"]
    if request.operation == "fixed-mode":
        return state.get("mode_name") == request.arguments["mode"] and state.get("fan_boost") is False
    if request.operation in BOOLEAN_FIELDS:
        field = BOOLEAN_FIELDS[request.operation]
        return type(state.get(field)) is bool and state[field] == request.arguments["enabled"]
    logo = LogoPreviewRequest.from_json(request.canonical_json)
    if logo.state == "off":
        return state.get("logo_brightness") == 0
    if state.get("logo_effect_name") != logo.effect or state.get("logo_brightness") != logo.brightness:
        return False
    if logo.effect == "single":
        return [state.get("logo_" + color + "_raw") for color in ("red", "green", "blue")] == [
            logo_color_raw(value) for value in logo.rgb]
    if logo.effect == "breathing":
        return state.get("logo_breathing_color") == LOGO_BREATHING_COLORS[logo.color][0]
    return True


def webcam_interfaces_match(enabled):
    names = set()
    for node in Path("/sys/class/video4linux").glob("video*"):
        try:
            for parent in node.resolve().parents:
                if (parent / "idVendor").is_file() and (parent / "idVendor").read_text().strip() == "04f2":
                    if (parent / "idProduct").read_text().strip() == "b7dc":
                        names.add((node / "name").read_text().strip())
                    break
        except FileNotFoundError:
            continue
    return names == ({"FHD Webcam: FHD Webcam", "FHD Webcam: IR Camera"} if enabled else set())


class NativeDailyControls:
    def __init__(self, *, backend_factory=None, snapshot_reader=None,
                 machine_reader=machine_status, lease_reader=lease_state, profile_sync=None, lock_policy=None):
        self.backend_factory = backend_factory or (lambda writable: Backend(writable=writable))
        self.snapshot_reader = snapshot_reader or (lambda backend: snapshot_dict(backend.snapshot()))
        self.machine_reader = machine_reader
        self.lease_reader = lease_reader
        self.profile_sync = profile_sync
        self.lock_policy = lock_policy

    def _check(self, snapshot, operation=None):
        if self.machine_reader().get("exact_match") is not True or snapshot.get("project_id") != 0x1A:
            raise DailyError("machine-mismatch", "本机型号、BIOS或Project ID不匹配")
        if not int(snapshot.get("supported", 0)) & SUPPORT_DAILY_CONTROLS:
            raise DailyError("kernel-gate-closed", "日常控制未启用，或内核已因恢复未知而阻塞；请核对日常控制包和模块版本")
        if self.lease_reader() != "idle":
            raise DailyError("busy", "硬件预览或恢复尚未结束")
        if operation == "webcam" and (not snapshot["supported"] & SUPPORT_WEBCAM or
                                      type(snapshot.get("webcam_enabled")) is not bool):
            raise DailyError("webcam-unavailable", "当前模块或 EC 摄像头状态不可用")
        if operation == "logo" and not int(snapshot["supported"]) & SUPPORT_LID_LOGO:
            raise DailyError("unsupported-logo", "本机没有报告EC Logo支持")
        if operation in POWER_OPERATIONS:
            _selector, field, read_support = POWER_OPERATIONS[operation]
            if not int(snapshot["supported"]) & SUPPORT_DAILY_POWER or not int(snapshot["supported"]) & read_support:
                raise DailyError("unsupported-power", "电源日常控制需要同版新模块的bit21及对应状态读取支持")
            if type(snapshot.get(field)) is not bool:
                raise DailyError("unknown-power-state", "当前硬件电源设置无法确认")
        if operation in ("fixed-mode", "fan-boost"):
            if not int(snapshot["supported"]) & SUPPORT_DAILY_PERFORMANCE:
                raise DailyError("unsupported-performance", "模式日常控制需要同版新模块的bit20支持")
            if snapshot.get("mode") not in (0, 1, 2, 3) or type(snapshot.get("fan_boost")) is not bool:
                raise DailyError("unknown-mode", "当前模式或强冷状态无法确认")
        if operation == "fixed-mode" and (not self.profile_sync or not self.profile_sync.mode_control_ready()):
            raise DailyError("mode-observer-unavailable", "模式观察器尚未建立基线或已停止")

    def _profile_policy_available(self):
        return bool(getattr(self.profile_sync, "policy_configurable", False))

    def status(self):
        policy_operations = list(PROFILE_OPERATIONS) if self._profile_policy_available() else []
        policy = self.profile_sync.policy_status() if policy_operations else {}
        try:
            with self.backend_factory(False) as backend:
                snapshot = self.snapshot_reader(backend)
            self._check(snapshot)
        except Exception as error:
            if self.lock_policy is None and not policy_operations:
                raise
            result = {"current": policy, "operations": policy_operations, "hardware_blocker": str(error)}
            if self.lock_policy is not None:
                result["current"]["logo_off_on_lock"] = self.lock_policy.enabled
                result["operations"].append("logo-on-lock")
                result["lock_policy"] = self.lock_policy.status()
            return result
        operations = list(OPERATIONS)
        if not policy_operations:
            operations = [op for op in operations if op not in PROFILE_OPERATIONS]
        if not snapshot["supported"] & SUPPORT_WEBCAM or type(snapshot.get("webcam_enabled")) is not bool:
            operations.remove("webcam")
        snapshot.update(policy)
        if self.lock_policy is None:
            operations.remove("logo-on-lock")
        else:
            snapshot["logo_off_on_lock"] = self.lock_policy.enabled
        for op, (_selector, field, read_support) in POWER_OPERATIONS.items():
            if (not int(snapshot["supported"]) & SUPPORT_DAILY_POWER or
                    not int(snapshot["supported"]) & read_support or type(snapshot.get(field)) is not bool):
                operations.remove(op)
        if not int(snapshot["supported"]) & SUPPORT_LID_LOGO:
            operations.remove("logo")
        if not int(snapshot["supported"]) & SUPPORT_DAILY_PERFORMANCE:
            operations.remove("fixed-mode")
            operations.remove("fan-boost")
        elif not self.profile_sync or not self.profile_sync.mode_control_ready():
            operations.remove("fixed-mode")
        result = {"current": snapshot, "operations": operations}
        if self.lock_policy is not None:
            result["lock_policy"] = self.lock_policy.status()
        return result

    def execute(self, request, cancel, before_commit):
        context = (self.profile_sync.mode_transaction() if request.operation == "fixed-mode" and self.profile_sync
                   else nullcontext())
        with context:
            result = self._execute(request, cancel, before_commit)
            if request.operation == "fixed-mode":
                # This runs after the irrevocable verified hardware commit.
                # Every PPD error is reported without replay or EC rollback.
                try:
                    result["ppd_sync"] = self.profile_sync.synchronize_committed_mode(request.arguments["mode"])
                except Exception as error:
                    target = {"office": "power-saver", "balanced": "balanced", "turbo": "performance"}
                    result["ppd_sync"] = dict(state="failed", target_profile=target[request.arguments["mode"]],
                                               active_profile=None, error=str(error))
            return result

    def _execute(self, request, cancel, before_commit):
        require_not_cancelled(cancel)
        if request.operation in PROFILE_OPERATIONS:
            if not self._profile_policy_available():
                raise DailyError("unavailable", "性能档同步设置不可用")

            def before_save(previous):
                require_not_cancelled(cancel)
                before_commit(previous)
                require_not_cancelled(cancel)

            try:
                result = self.profile_sync.configure_policy(**request.arguments, before_save=before_save)
            except OSError as error:
                raise DailyError("policy-save-failed", str(error)) from error
            return dict(committed=True, apply_attempted=True, target_confirmed=target_matches(request, result),
                        commit_kind="policy", current=result)
        if request.operation == "logo-on-lock":
            if self.lock_policy is None:
                raise DailyError("unavailable", "锁屏关灯服务不可用")
            enabled = request.arguments["enabled"]
            if enabled:
                with self.backend_factory(False) as backend:
                    self._check(self.snapshot_reader(backend), "logo")
            before_commit({"logo_off_on_lock": self.lock_policy.enabled})
            require_not_cancelled(cancel)
            self.lock_policy.configure(enabled)
            return dict(committed=True, apply_attempted=True, target_confirmed=True, commit_kind="policy",
                        current={"logo_off_on_lock": self.lock_policy.enabled})
        with self.backend_factory(True) as backend:
            before = self.snapshot_reader(backend)
            self._check(before, request.operation)
            require_not_cancelled(cancel)
            # Authorization is rechecked here. Persist intent before entering
            # the kernel. The expected state then closes the preflight race.
            before_commit(before)
            require_not_cancelled(cancel)
            try:
                if request.operation in ("win-lock", "fn-mode"):
                    selector, field = ((INPUT_WIN_KEY_LOCKED, "win_key_locked") if request.operation == "win-lock"
                                       else (INPUT_FN_KEY_ENABLED, "fn_key_enabled"))
                    backend.set_daily_input(selector, before[field], request.arguments["enabled"])
                elif request.operation == "webcam":
                    backend.set_webcam(before["webcam_enabled"], request.arguments["enabled"])
                elif request.operation in POWER_OPERATIONS:
                    selector, field, _support = POWER_OPERATIONS[request.operation]
                    backend.set_daily_power(selector, before[field], request.arguments["enabled"])
                elif request.operation in ("fixed-mode", "fan-boost"):
                    is_mode = request.operation == "fixed-mode"
                    value = (("office", "balanced", "turbo").index(request.arguments["mode"]) if is_mode
                             else int(request.arguments["enabled"]))
                    backend.set_daily_performance(0 if is_mode else 1, value, before)
                else:
                    logo = LogoPreviewRequest.from_json(request.canonical_json)
                    enabled = logo.state == "on"
                    effect = logo.effect or "single"
                    backend.set_daily_logo(
                        before, enabled=enabled, effect=LOGO_EFFECT_VALUES[effect] if enabled else 0,
                        brightness=logo.brightness if enabled else 0,
                        breathing_color=LOGO_BREATHING_COLORS[logo.color][0] if enabled and effect == "breathing" else 0,
                        rgb=logo.rgb if enabled and effect == "single" else (0, 0, 0))
            except OSError as error:
                unknown = error.errno == errno.EUCLEAN
                code = ("state-changed" if error.errno == errno.EAGAIN else "busy" if error.errno == errno.EBUSY
                        else "recovery-unknown" if unknown else "commit-failed")
                message = ("硬件控制正忙，可能有其他任务或Win键触发尚未完成；本次未提交，请稍后手动重试"
                           if error.errno == errno.EBUSY else str(error))
                if request.operation == "webcam" and error.errno == errno.EBUSY:
                    message = "摄像头切换正忙，请在上次切换确认 15 秒后重试"
                raise DailyError(code, message, attempted=True, uncertain=unknown) from error
            # ioctl success is the kernel's verified commit receipt. A later
            # read failure or physical key change must never undo that commit.
            result = {"committed": True, "apply_attempted": True, "current": None,
                      "target_confirmed": False, "readback_error": None}
            try:
                if request.operation == "webcam":
                    deadline = time.monotonic() + 5
                    while not webcam_interfaces_match(request.arguments["enabled"]):
                        if time.monotonic() >= deadline:
                            raise TimeoutError("EC 已确认，RGB/IR 设备枚举未达到目标")
                        time.sleep(0.2)
                result["current"] = self.snapshot_reader(backend)
                result["target_confirmed"] = target_matches(request, result["current"])
            except Exception as error:
                result["readback_error"] = str(error)
            return result
