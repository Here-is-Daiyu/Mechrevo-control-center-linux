"""Read-only status model used by the GTK frontend.

The first GUI milestone deliberately has no write methods.  Keeping this model
free of GTK types makes it testable on CI and prevents the view layer from
accidentally acquiring direct access to the kernel device.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
import logging
import threading
from typing import Any, Protocol

from mechrevo_cc.capabilities import capability_metadata
from mechrevo_cc.keyboard_light import MAX_BRIGHTNESS, valid_brightness


LOGGER = logging.getLogger(__name__)


class StatusProvider(Protocol):
    def get_status(self) -> Mapping[str, Any]:
        """Return the normalized status payload."""


class ReadonlyStatusAdapter:
    """Adapt the existing userspace status collector for a GUI process."""

    def __init__(self, collector: Callable[[], Mapping[str, Any]]) -> None:
        self._collector = collector

    def get_status(self) -> Mapping[str, Any]:
        try:
            payload = self._collector()
        except Exception as error:  # pragma: no cover - defensive boundary
            return {
                "backend": {
                    "available": False,
                    "reason": f"status collection failed: {error}",
                },
                "features": {},
                "machine": {"exact_match": False},
            }
        if not isinstance(payload, Mapping):
            return {
                "backend": {
                    "available": False,
                    "reason": "status collector returned a non-mapping payload",
                },
                "features": {},
                "machine": {"exact_match": False},
            }
        return payload


def merge_keyboard_status(
    payload: Mapping[str, Any], keyboard: Mapping[str, Any]
) -> Mapping[str, Any]:
    """Merge one authoritative keyboard reply into a global Status payload."""

    result = dict(payload)
    result["keyboard_light"] = dict(keyboard)
    features = result.get("features")
    features = dict(features) if isinstance(features, Mapping) else {}
    authoritative = bool(
        keyboard.get("available") and keyboard.get("connected")
        and keyboard.get("writable") and keyboard.get("hid_effect_readback")
        and keyboard.get("state_authority") in (
            "hid-get-effect-0x88",
            "software-ripple+hid-user-mode-0x88",
            "hid-get-effect-0x88-off-marker",
        )
    )
    if authoritative:
        keyboard_state = "available"
    elif keyboard.get("available"):
        keyboard_state = "blocked-user-keyboard-hid-readback-unavailable"
    else:
        keyboard_state = "unavailable-user-keyboard-service"
    features["keyboard_light"] = keyboard_state
    for name in (
        "keyboard_light_effect",
        "keyboard_light_brightness",
        "keyboard_light_speed",
    ):
        features[name] = keyboard_state
    idle = keyboard.get("idle_timer")
    idle = idle if isinstance(idle, Mapping) else {}
    if (
        keyboard.get("available")
        and idle.get("implementation_state") == "implemented-unvalidated"
    ):
        features["lighting_idle_timer"] = (
            "implemented-user-daemon-keyboard-only-10-second-validation-pending"
        )
    elif keyboard.get("available"):
        features["lighting_idle_timer"] = (
            "blocked-user-idle-timer-status-unavailable"
        )
    else:
        features["lighting_idle_timer"] = "unavailable-user-keyboard-service"
    result["features"] = features
    return result


class CompositeStatusAdapter:
    """Combine machine status with the current user's keyboard owner status."""

    def __init__(self, primary: StatusProvider, keyboard_light: StatusProvider) -> None:
        self._primary = primary
        self._keyboard_light = keyboard_light

    def get_status(self) -> Mapping[str, Any]:
        try:
            payload = self._primary.get_status()
            if not isinstance(payload, Mapping):
                raise TypeError("primary status provider returned a non-mapping payload")
            result = dict(payload)
        except Exception as error:
            message = f"primary status provider failed: {error}"
            result = {
                "backend": {
                    "available": False,
                    "reason": message,
                },
                "features": {},
                "machine": {"exact_match": False},
                "read_only": True,
                "status_error": {
                    "code": "gui-primary-status-failed",
                    "message": message,
                },
            }
        try:
            keyboard = self._keyboard_light.get_status()
            if not isinstance(keyboard, Mapping):
                raise TypeError(
                    "keyboard status provider returned a non-mapping payload"
                )
            keyboard = dict(keyboard)
        except Exception as error:
            keyboard = {
                "available": False,
                "connected": False,
                "writable": False,
                "reason": f"keyboard status provider failed: {error}",
            }
        return merge_keyboard_status(result, keyboard)


def collect_default_status() -> Mapping[str, Any]:
    """Collect status without importing GTK or opening a write-capable device."""

    from mechrevo_cc.status import collect_status

    return collect_status()


@dataclass(frozen=True)
class StatusSummary:
    machine_ok: bool
    backend_available: bool
    backend_reason: str
    mode: str
    lease_state: str
    temperature_cpu: str
    temperature_cpu_source: str
    temperature_gpu: str
    temperature_gpu_source: str
    fan_cpu: str
    fan_cpu_source: str
    fan_gpu: str
    fan_gpu_source: str
    dbus_available: bool
    dbus_reason: str
    read_only: bool
    cache_enabled: bool
    cache_cached: bool
    cache_generation: int
    cache_refreshing: bool
    cache_stale: bool
    cache_age: str
    status_error: str


@dataclass(frozen=True)
class CapabilityView:
    """One truthful read-only capability presentation for every GTK page."""

    feature_key: str
    title: str
    status: str
    value: str
    blockers: tuple[str, ...]
    active: bool | None = None
    maturity: str = "unknown"
    control_surface: str = "unknown"
    backend: str = "unknown"
    evidence_scope: str = "not cataloged"
    next_step: str = "catalog this feature before exposing a control"
    lower_level_candidates: tuple[Mapping[str, Any], ...] = ()


@dataclass(frozen=True)
class InputCapability:
    feature_key: str
    title: str
    oem_actions: tuple[str, ...]


INPUT_CAPABILITIES = (
    InputCapability(
        "system_wifi_radio",
        "Wi-Fi",
        ("WIFI_ON", "WIFI_OFF"),
    ),
    InputCapability(
        "system_bluetooth_radio",
        "Bluetooth",
        ("BT_ON", "BT_OFF"),
    ),
    InputCapability(
        "input_touchpad",
        "Touchpad",
        ("TOUCHPAD_ON", "TOUCHPAD_OFF"),
    ),
    InputCapability(
        "system_webcam",
        "Camera",
        ("WEBCAM_ON", "WEBCAM_OFF"),
    ),
    InputCapability(
        "input_windows_key_lock",
        "Windows key lock",
        ("WINKEY_UNLOCK", "WINKEY_LOCK"),
    ),
    InputCapability(
        "system_function_key_osd",
        "Function-key OSD",
        ("OSD_HIDDEN_OFF", "OSD_HIDDEN_ON"),
    ),
    InputCapability(
        "input_fn_key_lock",
        "Fn priority mode",
        ("FNKEY_UNLOCK", "FNKEY_LOCK"),
    ),
    InputCapability(
        "input_copilot_key_lock",
        "Copilot key (temporary software feature)",
        ("COPILOTKEY_UNLOCK", "COPILOTKEY_LOCK"),
    ),
    InputCapability(
        "input_touchpad_hotkey",
        "Touchpad function-key toggle",
        ("TOUCHPAD_TOGGLE_ON", "TOUCHPAD_TOGGLE_OFF"),
    ),
    InputCapability(
        "input_screen_rotation_hotkey",
        "Screen rotation hotkey",
        ("WMI_NOTIFY_D2_PAYLOAD_D0",),
    ),
    InputCapability(
        "input_keyboard_remapping",
        "Keyboard remapping",
        ("KEYBOARDINGMAPPING_ENABLE", "KEYBOARDINGMAPPING_DISABLE"),
    ),
)


@dataclass(frozen=True)
class LightingCapability:
    feature_key: str
    title: str
    control_kind: str


LIGHTING_IDLE_TIMER_OPTIONS = (
    "10 seconds", "15 seconds", "20 seconds", "30 seconds", "45 seconds",
    "1 minute", "2 minutes", "5 minutes", "10 minutes", "20 minutes",
    "30 minutes", "1 hour", "2 hours", "3 hours", "Off",
)

KEYBOARD_EFFECT_OPTIONS = (
    "Breathing", "Wave", "Random", "Rainbow", "Ripple", "Marquee",
    "Raindrop", "Aurora", "Fireworks",
)

LOGO_EFFECT_OPTIONS = ("Off", "Single", "Breathing", "Mix")

LIGHTING_CAPABILITIES = (
    LightingCapability("lighting_idle_timer", "Shared idle timer", "timer"),
    LightingCapability("keyboard_light_effect", "Keyboard effect", "effect"),
    LightingCapability("keyboard_light_brightness", "Keyboard brightness", "brightness"),
    LightingCapability("keyboard_light_speed", "Keyboard speed", "speed"),
    LightingCapability("keyboard_gaming_palette", "Gaming colors", "palette"),
    LightingCapability("lid_logo_effect", "Logo effect", "effect"),
    LightingCapability("lid_logo_brightness", "Logo brightness", "brightness"),
)

BACKEND_DEPENDENT_FEATURES = frozenset({
    "fixed_oem_modes_ec", "custom_cpu_power",
    "custom_gpu_ctgp_dynamic_boost", "fan_boost",
    "restore_default_fan", "custom_fan_curve", "igpu_eco",
    "battery_three_modes", "shutdown_usb", "ac_recovery",
    "lid_logo", "lid_logo_effect", "lid_logo_brightness",
    "lid_logo_speed", "input_windows_key_lock", "input_fn_key_lock",
    "input_copilot_key_lock", "input_touchpad_hotkey",
    "input_screen_rotation_hotkey",
})
MACHINE_SCOPED_FEATURES = BACKEND_DEPENDENT_FEATURES | frozenset({
    "mux", "deep_sleep", "lighting_idle_timer", "nvidia_clock_offsets",
    "turbo_gpu_oc", "fixed_oem_modes_nvidia_tail",
})


def _text(value: Any, fallback: str = "Unavailable") -> str:
    if value is None or value == "":
        return fallback
    return str(value)


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _bool_text(value: Any, true_text: str = "On", false_text: str = "Off") -> str:
    if isinstance(value, bool) or (
        isinstance(value, int) and not isinstance(value, bool) and value in (0, 1)
    ):
        return true_text if bool(value) else false_text
    return "Unavailable"


def _compact(values: list[str], fallback: str = "Unavailable") -> str:
    return "; ".join(value for value in values if value) or fallback


def _device_names(group: Mapping[str, Any], collection: str) -> str:
    items = group.get(collection)
    if not isinstance(items, list) or not items:
        return "Not detected"
    labels = []
    for item in items:
        if not isinstance(item, Mapping):
            continue
        name = _text(item.get("name") or item.get("event"), "Unknown")
        state = item.get("operstate")
        labels.append(f"{name} ({state})" if state else name)
    return ", ".join(labels) or "Not detected"


def _radio_value(payload: Mapping[str, Any], radio_type: str) -> tuple[str, bool | None]:
    standard = _mapping(payload.get("standard_linux"))
    devices = _mapping(standard.get("devices"))
    group = _mapping(devices.get(radio_type))
    collection = "interfaces" if radio_type == "wifi" else "controllers"
    detected = bool(group.get("available"))
    names = _device_names(group, collection)
    rfkill = devices.get("rfkill")
    blocked: bool | None = None
    if isinstance(rfkill, list):
        accepted_types = ("wifi", "wlan") if radio_type == "wifi" else (radio_type,)
        matches = [
            item for item in rfkill
            if isinstance(item, Mapping) and item.get("type") in accepted_types
        ]
        if matches:
            blocked = any(
                bool(item.get("soft_blocked") or item.get("hard_blocked"))
                for item in matches
            )
    if blocked is None and radio_type == "wifi":
        interfaces = group.get("interfaces")
        if isinstance(interfaces, list):
            active = any(
                isinstance(item, Mapping) and item.get("operstate") == "up"
                for item in interfaces
            )
        else:
            active = None
    elif blocked is None:
        active = detected if detected else None
    else:
        active = detected and not blocked
    state = "blocked" if blocked else "unblocked" if blocked is False else "rfkill unknown"
    return f"{names}; {state}", active


def _runtime_pm_text(standard: Mapping[str, Any]) -> str:
    runtime = _mapping(standard.get("nvidia_runtime_pm"))
    gpus = runtime.get("gpus")
    if not isinstance(gpus, list) or len(gpus) != 1:
        return "尚无单张 NVIDIA 独显的 PCI 状态"
    gpu = _mapping(gpus[0])
    state = gpu.get("state")
    parts = [{"d3cold": "独显已休眠（D3cold）", "active": "独显已唤醒（D0）"}.get(
        state, "独显电源状态待确认")]
    address = gpu.get("pci_address")
    cards = _mapping(standard.get("drm_topology")).get("cards")
    if state != "d3cold" and address and isinstance(cards, list):
        for card in cards:
            if _mapping(card).get("pci_address") != address or not isinstance(card.get("connectors"), list):
                continue
            for connector in card["connectors"]:
                if _mapping(connector).get("status") == "connected":
                    name = _text(connector.get("name"))
                    parts.append("内屏连接在独显上" if "-eDP-" in name else f"独显已连接 {name}")
    functions = gpu.get("functions")
    for item in functions if isinstance(functions, list) else ():
        fn = _mapping(item)
        primary = fn.get("pci_address") == address
        label = "独显" if primary else ("同槽音频" if str(fn.get("class")).startswith("0x0403")
                                       else _text(fn.get("pci_address"), "同槽设备"))
        if fn.get("runtime_control") == "on":
            parts.append(f"{label}禁用了自动休眠")
        elif not primary and fn.get("runtime_status") == "active":
            parts.append(f"{label}仍活跃")
        elapsed = str(fn.get("runtime_suspended_ms"))
        if primary and elapsed.isdecimal():
            parts.append(f"独显累计休眠 {int(elapsed) // 1000} 秒")
    table = {"legacy-override": "已加载旧版 DSDT 覆盖",
             "mro57-c5": "MRO57 保留三条独显 C5 通知",
             "mro57-filtered": "MRO57 已过滤三条独显 C5 通知"}.get(runtime.get("dsdt"))
    if table:
        parts.append(table)
    return " · ".join(parts)


def _current_value(payload: Mapping[str, Any], feature_key: str) -> tuple[str, bool | None]:
    backend = _mapping(payload.get("backend"))
    snapshot = _mapping(backend.get("snapshot"))
    firmware = _mapping(payload.get("oem_firmware"))
    standard = _mapping(payload.get("standard_linux"))
    devices = _mapping(standard.get("devices"))
    keyboard_light = _mapping(payload.get("keyboard_light"))

    if feature_key == "software_performance_profile":
        profile = _mapping(standard.get("power_profile"))
        profile_name = _text(profile.get("stdout"), "unavailable")
        current = {
            "balanced": "平衡",
            "performance": "性能",
            "power-saver": "节能",
            "unavailable": "暂无数据",
        }.get(profile_name, profile_name)
        epp = _mapping(standard.get("cpu_epp")).get("values")
        epp_text = ", ".join(map(str, epp)) if isinstance(epp, list) else "暂无数据"
        sync = _mapping(payload.get("physical_key_profile_sync"))
        error = _mapping(sync.get("last_error"))
        if sync.get("follow_hardware") is False:
            sync_text = "硬件档位跟随已关闭"
        elif error:
            sync_text = f"实体键同步错误：{_text(error.get('message'), '未知错误')}"
        elif sync.get("running") and not sync.get("baseline_established"):
            sync_text = (
                "实体键同步正在读取初始档位（只读，不切换 GNOME 模式）"
            )
        elif sync.get("pending_transition"):
            sync_text = (
                "实体键同步候选 "
                f"{_text(sync.get('candidate_oem_mode'))} "
                f"{_text(sync.get('candidate_samples'))}/"
                f"{_text(sync.get('required_stable_samples'))}（尚未切换）"
            )
        elif sync.get("running") and sync.get("baseline_established"):
            sync_text = (
                "检测到实体档位变化时同步；静态值不会覆盖手动选择"
            )
        else:
            sync_text = "实体键同步未运行"
        return f"GNOME 模式 {current}；CPU EPP {epp_text}；{sync_text}", None
    if feature_key == "fixed_oem_modes_ec":
        return _text(snapshot.get("mode_name")), None
    if feature_key == "custom_cpu_power":
        commands = [snapshot.get(key) for key in ("cpu_spl_w", "cpu_sppt_w", "cpu_fppt_w")]
        cpu = (["SPL / sPPT / fPPT 当前无待执行命令"] if commands == [0, 0, 0] else
               [f"{label} {_text(value)} W" for label, value in zip(("SPL", "sPPT", "fPPT"), commands)])
        return _compact([
            *cpu,
            f"TCC {_bool_text(snapshot.get('cpu_tcc_enabled'), 'enabled', 'disabled')} / {_text(snapshot.get('cpu_tcc_c'))} C",
        ]), None
    if feature_key == "custom_gpu_ctgp_dynamic_boost":
        ctgp = _bool_text(snapshot.get("gpu_ctgp_control_enabled"),
                          f"目标 {_text(snapshot.get('gpu_ctgp_target_w'), '未知')} W", "未接管")
        boost = _bool_text(snapshot.get("gpu_dynamic_boost_enabled"),
                           f"开启，最大增量 {_text(snapshot.get('gpu_dynamic_boost_w'), '未知')} W", "关闭")
        db = _bool_text(snapshot.get("gpu_dynamic_boost_control_enabled"), boost, "未接管")
        return f"cTGP {ctgp} · Dynamic Boost {db}", None
    if feature_key == "fan_boost":
        active = snapshot.get("fan_boost")
        active = bool(active) if isinstance(active, (bool, int)) else None
        return _bool_text(active, "On", "Off"), active
    if feature_key in ("restore_default_fan", "custom_fan_curve"):
        return _compact([
            f"mode {_text(snapshot.get('mode_name'))}",
            f"CPU {_text(snapshot.get('candidate_fan1_rpm'))} RPM",
            f"GPU {_text(snapshot.get('candidate_fan2_rpm'))} RPM",
            f"curve switch {_bool_text(snapshot.get('fan_switch_enabled'), 'on', 'off')} / {_text(snapshot.get('fan_switch_ms'))} ms",
            f"independent outputs {_bool_text(snapshot.get('fan_respective'), 'on', 'off')}",
        ]), None
    if feature_key == "nvidia_clock_offsets":
        return "核心偏移在多个性能档同步回读；显存尚未试写", None
    if feature_key == "turbo_gpu_oc":
        return "原厂 OC 只调核心；本机 Linux 暂未开放", None
    if feature_key == "mux":
        mux = _mapping(firmware.get("mux"))
        cards = _mapping(standard.get("drm_topology")).get("cards")
        boot = []
        if isinstance(cards, list):
            boot = [
                _text(card.get("name"))
                for card in cards if isinstance(card, Mapping) and card.get("boot_vga") == "1"
            ]
        return f"firmware {_text(mux.get('mode'))}; boot VGA {', '.join(boot) or 'Unavailable'}", None
    if feature_key == "nvidia_runtime_pm":
        return _runtime_pm_text(standard), None
    if feature_key == "igpu_eco":
        eco = _mapping(backend.get("igpu_eco"))
        flag = {"on": "开", "off": "关"}.get(eco.get("dgpu_power_state"), "未知")
        return f"固件标记：独显{flag}（实际休眠见上方）", None
    if feature_key == "fixed_oem_modes_nvidia_tail":
        support = _mapping(standard.get("nvidia_target_temperature_support"))
        if support.get("skipped"):
            return "后台未主动查询，以免唤醒独显", None
        return _text(support.get("stdout") or support.get("stderr"), "Target-temperature endpoint unavailable"), None
    if feature_key == "display_color_calibration":
        color = _mapping(standard.get("display_color"))
        color_backend = _mapping(color.get("backend"))
        device = _mapping(color.get("device"))
        active = _mapping(color.get("active_profile"))
        metadata = _mapping(device.get("metadata"))
        if color_backend.get("available") is not True:
            return (
                "colord unavailable: "
                + _text(color_backend.get("reason"), "read-only query failed"),
                None,
            )
        active_name = color.get("active_oem_profile") or active.get("title")
        connector = metadata.get("XRANDR_name")
        return _compact([
            f"{_text(device.get('vendor'))} {_text(device.get('model'))}",
            f"connector {_text(connector)}",
            f"current profile {_text(active_name)}",
            f"colord {_text(color_backend.get('daemon_version'))}",
        ]), None
    if feature_key == "battery_three_modes":
        battery = _mapping(standard.get("battery"))
        batteries = battery.get("batteries")
        live = []
        if isinstance(batteries, list):
            for item in batteries:
                if isinstance(item, Mapping):
                    live.append(
                        f"{_text(item.get('name'))} {_text(item.get('capacity_percent'))}% "
                        f"({_text(item.get('status'))})"
                    )
        mode = {"performance": "性能", "balanced": "平衡", "healthy": "健康"}.get(
            snapshot.get("battery_health_mode_name"), "未知")
        return " · ".join([f"原厂养护档 {mode}", *live]), None
    if feature_key == "deep_sleep":
        return "No authoritative read-back endpoint", None
    if feature_key == "shutdown_usb":
        value = snapshot.get("usb_charger_enabled")
        active = value if isinstance(value, bool) else None
        return _bool_text(active), active
    if feature_key == "ac_recovery":
        value = snapshot.get("ac_recovery_enabled")
        active = value if isinstance(value, bool) else None
        efi = _mapping(firmware.get("ac_recovery"))
        return f"EC {_bool_text(active)}; OEM BIOS backend NotSupport; UEFI support {_text(efi.get('support_raw'))}, state {_text(efi.get('status_raw'))}", active
    if feature_key.startswith("keyboard_light_") or feature_key == "keyboard_gaming_palette":
        connected = bool(keyboard_light.get("connected"))
        if feature_key == "keyboard_light_effect":
            return f"HID 0x88 {_text(keyboard_light.get('effect'))}", connected
        if feature_key == "keyboard_light_brightness":
            brightness = keyboard_light.get("brightness")
            value = f"{brightness}/{MAX_BRIGHTNESS}" if valid_brightness(brightness) else "Unavailable"
            return f"HID 0x88 {value}", connected
        if feature_key == "keyboard_light_speed":
            speed = keyboard_light.get("speed")
            value = f"{speed}/10" if isinstance(speed, (int, float)) else "Unavailable"
            return f"HID 0x88 {value}", connected
        return "Gaming palette read-back unavailable", connected
    if feature_key == "lighting_idle_timer":
        idle = _mapping(keyboard_light.get("idle_timer"))
        seconds = idle.get("configured_seconds")
        configured = "Off" if seconds == 0 else f"{_text(seconds)} seconds"
        sleeping = idle.get("sleeping")
        active = sleeping if isinstance(sleeping, bool) else None
        return _compact([
            configured,
            "sleeping" if sleeping else "awake",
            f"input monitor {_bool_text(idle.get('input_monitoring'), 'active', 'unavailable')}",
            f"devices {_text(idle.get('input_device_count'), '0')}",
            f"authority {_text(idle.get('state_authority'))}",
            f"error {_text(idle.get('last_error'), 'none')}",
        ]), active
    if feature_key.startswith("lid_logo_") or feature_key == "lid_logo":
        enabled = snapshot.get("logo_configured_on", snapshot.get("logo_effectively_on"))
        active = enabled if isinstance(enabled, bool) else None
        if feature_key == "lid_logo_brightness":
            return f"配置亮度 {_text(snapshot.get('logo_brightness'))}/4", active
        if feature_key == "lid_logo_speed":
            return "Firmware-paced; speed is not adjustable", None
        return _compact([
            f"{_text(snapshot.get('logo_effect_name'))}",
            f"配置亮度 {_text(snapshot.get('logo_brightness'))}/4",
            f"RGB {_text(snapshot.get('logo_rgb_raw'))}",
        ]), active
    if feature_key == "system_wifi_radio":
        return _radio_value(payload, "wifi")
    if feature_key == "system_bluetooth_radio":
        return _radio_value(payload, "bluetooth")
    if feature_key == "input_touchpad":
        group = _mapping(devices.get("touchpad"))
        return _device_names(group, "devices"), None
    if feature_key == "system_webcam":
        group = _mapping(devices.get("camera"))
        return _device_names(group, "devices"), None
    if feature_key == "input_windows_key_lock":
        value = snapshot.get("win_key_locked")
        active = value if isinstance(value, bool) else None
        return _bool_text(active, "Locked", "Unlocked"), active
    if feature_key == "input_fn_key_lock":
        value = snapshot.get("fn_key_enabled")
        active = value if isinstance(value, bool) else None
        return _bool_text(active, "Multimedia first (pending verification)", "F keys first (Fn for multimedia)"), active
    if feature_key == "input_copilot_key_lock":
        value = snapshot.get("copilot_key_locked")
        active = value if isinstance(value, bool) else None
        return _bool_text(active, "Firmware lock set", "Firmware lock clear"), active
    if feature_key == "input_screen_rotation_hotkey":
        value = backend.get("screen_flip_hotkey")
        active = value == "active" if isinstance(value, str) else None
        if value == "daily-f19":
            return "F19", True
        if value == "daily-f13":
            return "F13", True
        if value == "active":
            return "unsafe-shared-wmi-owner-active", True
        if value == "disabled":
            return "disabled-shared-wmi-owner-conflict", False
        return "unavailable-screen-rotation-handler-state", None
    if feature_key == "input_keyboard_remapping":
        keyboard = _mapping(devices.get("keyboard"))
        return f"{_device_names(keyboard, 'devices')}; uinput {_bool_text(_mapping(devices.get('uinput')).get('available'), 'available', 'unavailable')}", None
    if feature_key in ("input_touchpad_hotkey", "system_function_key_osd"):
        return "No authoritative read-back endpoint", None
    return "No authoritative read-back exposed", None


def capability_view(
    payload: Mapping[str, Any], feature_key: str, title: str | None = None
) -> CapabilityView:
    """Derive a current value and explicit blockers from one Status payload."""

    features = _mapping(payload.get("features"))
    status = _text(features.get(feature_key), "unavailable")
    value, active = _current_value(payload, feature_key)
    catalog = _mapping(payload.get("capability_catalog"))
    catalog_features = _mapping(catalog.get("features"))
    metadata = _mapping(catalog_features.get(feature_key))
    if not metadata:
        metadata = capability_metadata(feature_key)
    raw_candidates = metadata.get("lower_level_candidates")
    candidates = tuple(
        item for item in raw_candidates
        if isinstance(item, Mapping)
    ) if isinstance(raw_candidates, (list, tuple)) else ()
    blockers: list[str] = []
    dbus = _mapping(payload.get("dbus"))
    if dbus and dbus.get("available") is False:
        blockers.append(
            "D-Bus service unavailable; showing local read-only recovery status: "
            + _text(dbus.get("reason"), "unknown error")
        )
    machine = _mapping(payload.get("machine"))
    if (
        machine and not machine.get("exact_match")
        and feature_key in MACHINE_SCOPED_FEATURES
    ):
        blockers.append("Exact machine DMI/BIOS match is not confirmed")
    backend = _mapping(payload.get("backend"))
    if not backend.get("available") and feature_key in BACKEND_DEPENDENT_FEATURES:
        blockers.append(
            "Kernel read backend unavailable: "
            + _text(backend.get("reason"), "not loaded")
        )
    if status != "available":
        blockers.append(f"Capability state: {status}")
    if feature_key == "display_color_calibration":
        color = _mapping(_mapping(payload.get("standard_linux")).get("display_color"))
        color_blockers = color.get("blockers")
        if isinstance(color_blockers, list):
            blockers.extend(str(item) for item in color_blockers if item)
    if feature_key == "input_screen_rotation_hotkey":
        if backend.get("screen_flip_hotkey") == "active":
            blockers.append(
                "Shared WMI/AP ownership is active and may suppress the OEM "
                "performance key; disable the screen-rotation handler"
            )
        else:
            blockers.append(
                "Shared WMI/AP ownership suppresses the OEM performance key; "
                "the production screen-rotation handler is intentionally disabled"
            )
    elif feature_key.startswith("keyboard_light_") and status == "available":
        blockers.append(
            "User-session keyboard owner verifies every command with HID 0x88 read-back"
        )
    else:
        blockers.append("Read-only D-Bus contract exposes no Apply method")
    return CapabilityView(
        feature_key=feature_key,
        title=title or feature_key,
        status=status,
        value=value,
        blockers=tuple(dict.fromkeys(blockers)),
        active=active,
        maturity=_text(metadata.get("maturity"), "unknown"),
        control_surface=_text(metadata.get("control_surface"), "unknown"),
        backend=_text(metadata.get("backend"), "unknown"),
        evidence_scope=_text(metadata.get("evidence_scope"), "not cataloged"),
        next_step=_text(
            metadata.get("next_step"),
            "catalog this feature before exposing a control",
        ),
        lower_level_candidates=candidates,
    )


def capability_subtitle(view: CapabilityView, *, include_value: bool = False) -> str:
    parts = []
    if include_value:
        parts.append(f"Current: {view.value}")
    parts.extend((f"Status: {view.status}", f"Blockers: {' | '.join(view.blockers)}"))
    return "\n".join(parts)


def summarize_status(payload: Mapping[str, Any]) -> StatusSummary:
    """Flatten volatile status into values suitable for compact GTK rows."""

    machine = payload.get("machine")
    machine = machine if isinstance(machine, Mapping) else {}
    backend = payload.get("backend")
    backend = backend if isinstance(backend, Mapping) else {}
    snapshot = backend.get("snapshot")
    snapshot = snapshot if isinstance(snapshot, Mapping) else {}
    dbus = _mapping(payload.get("dbus"))
    contract = _mapping(payload.get("contract"))
    cache = _mapping(payload.get("status_cache"))
    error = cache.get("last_error") or payload.get("status_error")
    error = _mapping(error)
    age_ms = cache.get("age_ms")
    cache_age = (
        "Unavailable"
        if not isinstance(age_ms, (int, float)) or isinstance(age_ms, bool)
        else f"{max(0, int(age_ms))} ms"
    )
    standard = _mapping(payload.get("standard_linux"))
    thermal = _mapping(standard.get("thermal"))
    standard_cpu = _mapping(thermal.get("cpu"))
    standard_gpu = _mapping(thermal.get("gpu"))

    def temperature(
        oem_value: Any,
        oem_source: str,
        fallback: Mapping[str, Any],
    ) -> tuple[str, str]:
        if backend.get("available") and isinstance(oem_value, (int, float)) \
                and not isinstance(oem_value, bool) and 0 < oem_value <= 150:
            return _text(oem_value), oem_source
        fallback_value = fallback.get("temperature_c")
        if fallback.get("available") and isinstance(fallback_value, (int, float)) \
                and not isinstance(fallback_value, bool):
            return _text(fallback_value), _text(fallback.get("source"))
        return "Unavailable", "unavailable"

    def fan(value: Any, source: str) -> tuple[str, str]:
        if backend.get("available") and isinstance(value, int) \
                and not isinstance(value, bool) and 0 <= value <= 65535:
            return str(value), source
        return "Unavailable", "oem-backend-required"

    temperature_cpu, temperature_cpu_source = temperature(
        snapshot.get("candidate_cpu_temp_c"), "oem-ec:0x043e", standard_cpu
    )
    temperature_gpu, temperature_gpu_source = temperature(
        snapshot.get("candidate_gpu_temp_c"), "oem-ec:0x044f", standard_gpu
    )
    fan_cpu, fan_cpu_source = fan(
        snapshot.get("candidate_fan1_rpm"), "oem-ec:0x0464-0x0465"
    )
    fan_gpu, fan_gpu_source = fan(
        snapshot.get("candidate_fan2_rpm"), "oem-ec:0x046c-0x046d"
    )
    return StatusSummary(
        machine_ok=bool(machine.get("readonly_match", machine.get("exact_match"))),
        backend_available=bool(backend.get("available")),
        backend_reason=_text(backend.get("reason"), "Kernel backend is not loaded"),
        mode=_text(snapshot.get("mode_name")),
        lease_state=_text(backend.get("lease_state"), "idle"),
        temperature_cpu=temperature_cpu,
        temperature_cpu_source=temperature_cpu_source,
        temperature_gpu=temperature_gpu,
        temperature_gpu_source=temperature_gpu_source,
        fan_cpu=fan_cpu,
        fan_cpu_source=fan_cpu_source,
        fan_gpu=fan_gpu,
        fan_gpu_source=fan_gpu_source,
        dbus_available=bool(dbus.get("available")),
        dbus_reason=_text(dbus.get("reason"), "D-Bus service is unavailable"),
        read_only=bool(payload.get("read_only") or contract.get("read_only") or dbus.get("read_only")),
        cache_enabled=bool(cache.get("enabled")),
        cache_cached=bool(cache.get("cached")),
        cache_generation=int(cache.get("generation", 0))
        if isinstance(cache.get("generation", 0), int) else 0,
        cache_refreshing=bool(cache.get("refreshing")),
        cache_stale=bool(cache.get("stale")),
        cache_age=cache_age,
        status_error=_text(error.get("message"), "None"),
    )


def feature_rows(payload: Mapping[str, Any]) -> list[tuple[str, str]]:
    """Return stable, sorted capability rows for the diagnostics page."""

    features = payload.get("features")
    if not isinstance(features, Mapping):
        return []
    return [(str(name), _text(features[name])) for name in sorted(features)]


def input_capability_rows(
    payload: Mapping[str, Any],
) -> list[tuple[InputCapability, CapabilityView]]:
    """Return the stable input-control slots and their current capability state."""

    return [
        (
            capability,
            capability_view(payload, capability.feature_key, capability.title),
        )
        for capability in INPUT_CAPABILITIES
    ]


def lighting_capability_rows(
    payload: Mapping[str, Any],
) -> list[tuple[LightingCapability, CapabilityView]]:
    """Return one stable list for every disabled lighting control."""

    return [
        (
            capability,
            capability_view(payload, capability.feature_key, capability.title),
        )
        for capability in LIGHTING_CAPABILITIES
    ]


def connect_visible(widget, model, callback):
    """Render the latest snapshot on map and subsequent visible publications."""
    def on_status(summary):
        if widget.get_mapped():
            callback(summary)

    model.connect(on_status)
    widget.connect("map", lambda *_: callback(model.summary))


class PollingModel:
    """Single-flight status model; GTK owns dispatch back to its main loop."""

    def __init__(self, provider: StatusProvider) -> None:
        self.provider = provider
        self.payload: Mapping[str, Any] = {}
        self.summary = summarize_status(self.payload)
        self._callbacks: list[Callable[[StatusSummary], None]] = []
        self._lock = threading.Lock()
        self._publish_lock = threading.RLock()
        self._next_refresh_token = 0
        self._active_refresh_token: int | None = None
        self._payload_revision = 0
        self._refresh_after_current = False
        self._closed = False

    def connect(self, callback: Callable[[StatusSummary], None]) -> bool:
        with self._publish_lock:
            with self._lock:
                if self._closed:
                    return False
                self._callbacks.append(callback)
        return True

    @staticmethod
    def _failure_payload(error: Exception) -> Mapping[str, Any]:
        message = f"asynchronous status refresh failed: {error}"
        return {
            "machine": {"exact_match": False},
            "backend": {"available": False, "reason": message},
            "features": {},
            "read_only": True,
            "status_error": {
                "code": "gui-status-refresh-failed",
                "message": message,
            },
        }

    def _collect(self) -> Mapping[str, Any]:
        try:
            payload = self.provider.get_status()
            if not isinstance(payload, Mapping):
                raise TypeError("status provider returned a non-mapping payload")
            return payload
        except Exception as error:  # defensive worker boundary
            return self._failure_payload(error)

    def _publish(
        self,
        payload: Mapping[str, Any],
        *,
        expected_revision: int | None = None,
    ) -> bool:
        with self._publish_lock:
            with self._lock:
                if self._closed or (
                    expected_revision is not None
                    and expected_revision != self._payload_revision
                ):
                    return False
                self._payload_revision += 1
                self.payload = payload
                summary = summarize_status(payload)
                self.summary = summary
                callbacks = tuple(self._callbacks)
            for callback in callbacks:
                with self._lock:
                    if self._closed:
                        return False
                try:
                    callback(summary)
                except Exception:
                    LOGGER.exception("PollingModel status subscriber failed")
        return True

    def refresh(self) -> bool:
        with self._lock:
            if self._closed:
                return False
            revision = self._payload_revision
        payload = self._collect()
        return self._publish(payload, expected_revision=revision)

    def publish_keyboard_status(self, keyboard: Mapping[str, Any]) -> bool:
        """Publish command read-back and invalidate older async collections."""

        if not isinstance(keyboard, Mapping):
            raise TypeError("keyboard status must be a mapping")
        with self._publish_lock:
            with self._lock:
                if self._closed:
                    return False
                payload = merge_keyboard_status(self.payload, keyboard)
            return self._publish(payload)

    @property
    def refresh_in_flight(self) -> bool:
        with self._lock:
            return self._active_refresh_token is not None

    def refresh_async(
        self,
        dispatcher: Callable[[Callable[[], bool]], Any],
        *,
        queue_if_busy: bool = False,
    ) -> bool:
        """Collect off-thread and dispatch the state commit to the GUI thread."""

        with self._lock:
            if self._closed:
                return False
            if self._active_refresh_token is not None:
                if queue_if_busy:
                    self._refresh_after_current = True
                return False
            self._next_refresh_token += 1
            token = self._next_refresh_token
            self._active_refresh_token = token
            revision = self._payload_revision

        def release_refresh(*, start_queued: bool) -> bool:
            with self._lock:
                if self._active_refresh_token != token:
                    return False
                self._active_refresh_token = None
                refresh_again = (
                    start_queued
                    and self._refresh_after_current
                    and not self._closed
                )
                self._refresh_after_current = False
                return refresh_again

        def finish(payload: Mapping[str, Any]) -> bool:
            try:
                self._publish(payload, expected_revision=revision)
            finally:
                if release_refresh(start_queued=True):
                    self.refresh_async(dispatcher)
            return False

        def worker() -> None:
            try:
                payload = self._collect()
            except BaseException:
                release_refresh(start_queued=False)
                raise
            with self._lock:
                if self._active_refresh_token != token:
                    return
            try:
                source = dispatcher(lambda: finish(payload))
            except Exception:
                release_refresh(start_queued=False)
            except BaseException:
                release_refresh(start_queued=False)
                raise
            else:
                if source == 0:
                    release_refresh(start_queued=False)

        try:
            thread = threading.Thread(
                target=worker,
                name="mechrevo-gui-status-refresh",
                daemon=True,
            )
            thread.start()
        except Exception:
            release_refresh(start_queued=False)
            return False
        except BaseException:
            release_refresh(start_queued=False)
            raise
        return True

    def close(self) -> None:
        with self._publish_lock:
            with self._lock:
                self._closed = True
                self._active_refresh_token = None
                self._refresh_after_current = False


class AsyncCommandLifecycle:
    """Issue one command at a time and invalidate completions after close."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._closed = False
        self._next_token = 0
        self._active_token: int | None = None
        self._execution_started = False
        self._terminal_error: str | None = None

    def begin(self) -> int | None:
        with self._lock:
            if self._closed or self._active_token is not None:
                return None
            self._next_token += 1
            self._active_token = self._next_token
            self._execution_started = False
            return self._active_token

    def begin_execution(self, token: int) -> bool:
        """Commit a queued command to its worker before calling the daemon."""

        with self._lock:
            if (
                self._closed
                or token != self._active_token
                or self._execution_started
            ):
                return False
            self._execution_started = True
            return True

    def complete(self, token: int) -> bool:
        with self._lock:
            if self._closed or token != self._active_token:
                return False
            self._active_token = None
            self._execution_started = False
            return True

    def fail_closed(self, token: int, reason: str) -> bool:
        """Disable future commands when an accepted result becomes unknowable."""

        with self._lock:
            if self._closed or token != self._active_token:
                return False
            self._active_token = None
            self._execution_started = False
            self._terminal_error = reason
            self._closed = True
            return True

    @property
    def can_begin(self) -> bool:
        with self._lock:
            return not self._closed and self._active_token is None

    @property
    def terminal_error(self) -> str | None:
        with self._lock:
            return self._terminal_error

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._active_token = None
