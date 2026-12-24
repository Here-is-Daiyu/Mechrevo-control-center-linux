"""Userspace ABI for the machine-specific kernel backend."""

from __future__ import annotations

import ctypes
import fcntl
import os

from .profile import EncodedCustomProfile

API_VERSION = 9

DEVICE_PATH = "/dev/mechrevo-canglong16x"

SUPPORT_SENSORS = 1 << 0
SUPPORT_MODE_STATE = 1 << 1
SUPPORT_CUSTOM_CPU = 1 << 2
SUPPORT_CUSTOM_GPU_EC = 1 << 3
SUPPORT_FAN_TABLE = 1 << 4
SUPPORT_FIXED_PROFILE_EC = 1 << 5
SUPPORT_FAN_BOOST = 1 << 6
SUPPORT_LID_LOGO = 1 << 7
SUPPORT_IGPU_ECO_READ = 1 << 8
SUPPORT_BATTERY_HEALTH_READ = 1 << 9
SUPPORT_AC_RECOVERY_READ = 1 << 10
SUPPORT_USB_CHARGER_READ = 1 << 11
SUPPORT_FAN_DEFAULT_RESTORE = 1 << 12
SUPPORT_EXPLICIT_LEASE_END = 1 << 13
SUPPORT_FULL_FAN_TABLE_VERIFY = 1 << 14
SUPPORT_IGPU_ECO_WRITE = 1 << 15
SUPPORT_CUSTOM_GATE_READ = 1 << 16
SUPPORT_INPUT_KEY_STATE = 1 << 17
SUPPORT_INPUT_KEY_WRITE = 1 << 18
SUPPORT_ADPT_READ = 1 << 25
SUPPORT_DXDB_READ = 1 << 26
SUPPORT_WEBCAM = 1 << 24
SUPPORT_DAILY_CONTROLS = 1 << 19
SUPPORT_DAILY_PERFORMANCE = 1 << 20
SUPPORT_DAILY_FAN_RESTORE = 1 << 27
SUPPORT_DAILY_POWER = 1 << 21
SUPPORT_CHARGE_DIAGNOSTICS_READ = 1 << 22
SUPPORT_MUX_WAKE_DGPU = 1 << 23
SUPPORT_UNSAFE_WRITES = 1 << 31

INPUT_WIN_KEY_LOCKED = 0
INPUT_FN_KEY_ENABLED = 1
INPUT_COPILOT_KEY_LOCKED = 2
DAILY_POWER_USB_CHARGER = 0
DAILY_POWER_AC_RECOVERY = 1

LEASE_RESTORE_FIELDS = (
    "mode_name",
    "fan_boost",
    "custom_mode",
    "custom_mode_ec_raw",
    "custom_aml_enabled",
    "ram_fan_active",
    "fan_respective",
    "fan_switch_enabled",
    "fan_switch_ms",
    "cpu_spl_w",
    "cpu_sppt_w",
    "cpu_fppt_w",
    "cpu_tcc_enabled",
    "cpu_tcc_c",
    "gpu_ctgp_control_enabled",
    "gpu_ctgp_target_w",
    "gpu_dynamic_boost_control_enabled",
    "gpu_dynamic_boost_enabled",
    "gpu_dynamic_boost_w",
    "logo_effect_name",
    "logo_brightness",
    "logo_red_raw",
    "logo_green_raw",
    "logo_blue_raw",
    "logo_breathing_color",
    "battery_health_raw",
    "ac_recovery_enabled",
    "usb_charger_enabled",
    "win_key_locked",
    "fn_key_enabled",
    "copilot_key_locked",
)


class Snapshot(ctypes.Structure):
    _fields_ = [
        ("api_version", ctypes.c_uint32),
        ("supported", ctypes.c_uint32),
        ("mode", ctypes.c_uint8),
        ("fan_boost", ctypes.c_uint8),
        ("custom_mode", ctypes.c_uint8),
        ("ram_fan_active", ctypes.c_uint8),
        ("fan_respective", ctypes.c_uint8),
        ("fan_switch_enabled", ctypes.c_uint8),
        ("fan_switch_ms", ctypes.c_uint16),
        ("cpu_spl_w", ctypes.c_uint8),
        ("cpu_sppt_w", ctypes.c_uint8),
        ("cpu_fppt_w", ctypes.c_uint8),
        ("cpu_tcc_enabled", ctypes.c_uint8),
        ("cpu_tcc_c", ctypes.c_uint8),
        ("gpu_ctgp_control_enabled", ctypes.c_uint8),
        ("gpu_ctgp_target_w", ctypes.c_uint16),
        ("gpu_dynamic_boost_control_enabled", ctypes.c_uint8),
        ("gpu_dynamic_boost_enabled", ctypes.c_uint8),
        ("gpu_dynamic_boost_w", ctypes.c_uint8),
        ("candidate_cpu_temp_c", ctypes.c_uint8),
        ("candidate_gpu_temp_c", ctypes.c_uint8),
        ("candidate_fan1_rpm", ctypes.c_uint16),
        ("candidate_fan2_rpm", ctypes.c_uint16),
        ("candidate_fan1_pwm_raw", ctypes.c_uint8),
        ("candidate_fan2_pwm_raw", ctypes.c_uint8),
        ("project_id", ctypes.c_uint8),
        ("logo_effect", ctypes.c_uint8),
        ("logo_brightness", ctypes.c_uint8),
        ("logo_red_raw", ctypes.c_uint8),
        ("logo_green_raw", ctypes.c_uint8),
        ("logo_blue_raw", ctypes.c_uint8),
        ("logo_breathing_color", ctypes.c_uint8),
        ("reserved_v2", ctypes.c_uint8),
        ("battery_health_raw", ctypes.c_uint8),
        ("battery_health_mode", ctypes.c_uint8),
        ("ac_recovery_enabled", ctypes.c_uint8),
        ("usb_charger_enabled", ctypes.c_uint8),
        ("fan_mode_raw", ctypes.c_uint8),
        ("custom_command_raw", ctypes.c_uint8),
        ("custom_status_raw", ctypes.c_uint8),
        ("reserved_v4", ctypes.c_uint8),
        ("custom_mode_ec_raw", ctypes.c_uint8),
        ("custom_aml_enabled", ctypes.c_uint8),
        ("adapter_id", ctypes.c_uint8),
        ("dxdb", ctypes.c_uint8),
        ("win_key_locked", ctypes.c_uint8),
        ("fn_key_enabled", ctypes.c_uint8),
        ("copilot_key_locked", ctypes.c_uint8),
        ("reserved_v7", ctypes.c_uint8),
    ]


class ChargeDiagnostics(ctypes.Structure):
    _fields_ = [
        ("api_version", ctypes.c_uint32),
        ("activation_raw", ctypes.c_uint8),
        ("health_support_raw", ctypes.c_uint8),
        ("health_raw", ctypes.c_uint8),
        ("upper_raw", ctypes.c_uint8),
        ("lower_raw", ctypes.c_uint8),
        ("platform_raw", ctypes.c_uint8),
        ("rom_id", ctypes.c_uint8 * 14),
        ("project_id", ctypes.c_uint8),
        ("reserved", ctypes.c_uint8 * 7),
    ]


class CustomProfile(ctypes.Structure):
    _fields_ = [
        ("api_version", ctypes.c_uint32),
        ("flags", ctypes.c_uint32),
        ("fan_switch_ms", ctypes.c_uint16),
        ("cpu_spl_w", ctypes.c_uint8),
        ("cpu_sppt_w", ctypes.c_uint8),
        ("cpu_fppt_w", ctypes.c_uint8),
        ("cpu_tcc_c", ctypes.c_uint8),
        ("gpu_ctgp_target_w", ctypes.c_uint8),
        ("gpu_dynamic_boost_w", ctypes.c_uint8),
        ("reserved", ctypes.c_uint8 * 2),
        ("cpu_up", ctypes.c_uint8 * 16),
        ("cpu_down", ctypes.c_uint8 * 16),
        ("cpu_duty", ctypes.c_uint8 * 16),
        ("gpu_up", ctypes.c_uint8 * 16),
        ("gpu_down", ctypes.c_uint8 * 16),
        ("gpu_duty", ctypes.c_uint8 * 16),
    ]


class FixedProfileRequest(ctypes.Structure):
    _fields_ = [
        ("api_version", ctypes.c_uint32),
        ("mode", ctypes.c_uint8),
        ("reserved", ctypes.c_uint8 * 3),
    ]


class FanBoostRequest(ctypes.Structure):
    _fields_ = [
        ("api_version", ctypes.c_uint32),
        ("enabled", ctypes.c_uint8),
        ("reserved", ctypes.c_uint8 * 3),
    ]


class LogoRequest(ctypes.Structure):
    _fields_ = [
        ("api_version", ctypes.c_uint32),
        ("enabled", ctypes.c_uint8),
        ("effect", ctypes.c_uint8),
        ("brightness", ctypes.c_uint8),
        ("breathing_color", ctypes.c_uint8),
        ("red", ctypes.c_uint8),
        ("green", ctypes.c_uint8),
        ("blue", ctypes.c_uint8),
        ("reserved", ctypes.c_uint8),
    ]


class IgpuEcoState(ctypes.Structure):
    _fields_ = [
        ("api_version", ctypes.c_uint32),
        ("dgpu_power_raw", ctypes.c_uint8),
        ("support_raw", ctypes.c_uint8),
        ("dgpu_power_state", ctypes.c_uint8),
        ("supported", ctypes.c_uint8),
    ]


class IgpuEcoRequest(ctypes.Structure):
    _fields_ = [
        ("api_version", ctypes.c_uint32),
        ("target", ctypes.c_uint8),
        ("reserved", ctypes.c_uint8 * 3),
    ]


class MuxWakeRequest(ctypes.Structure):
    _fields_ = [
        ("api_version", ctypes.c_uint32),
        ("expected_power_raw", ctypes.c_uint8),
        ("reserved", ctypes.c_uint8 * 3),
    ]


class InputKeyRequest(ctypes.Structure):
    _fields_ = [
        ("api_version", ctypes.c_uint32),
        ("selector", ctypes.c_uint8),
        ("value", ctypes.c_uint8),
        ("reserved", ctypes.c_uint8 * 2),
    ]


class DailyInputRequest(ctypes.Structure):
    _fields_ = [("api_version", ctypes.c_uint32), ("selector", ctypes.c_uint8),
                ("expected", ctypes.c_uint8), ("value", ctypes.c_uint8),
                ("reserved", ctypes.c_uint8)]


class DailyLogoRequest(ctypes.Structure):
    _fields_ = [("target", LogoRequest), ("expected_effect", ctypes.c_uint8),
                ("expected_brightness", ctypes.c_uint8), ("expected_red_raw", ctypes.c_uint8),
                ("expected_green_raw", ctypes.c_uint8), ("expected_blue_raw", ctypes.c_uint8),
                ("expected_breathing_color", ctypes.c_uint8), ("reserved", ctypes.c_uint8 * 2)]


class DailyPerformanceRequest(ctypes.Structure):
    _fields_ = [("api_version", ctypes.c_uint32), ("selector", ctypes.c_uint8),
                ("value", ctypes.c_uint8), ("expected_mode", ctypes.c_uint8),
                ("expected_fan_boost", ctypes.c_uint8)]


class DailyPowerRequest(ctypes.Structure):
    _fields_ = [("api_version", ctypes.c_uint32), ("selector", ctypes.c_uint8),
                ("expected", ctypes.c_uint8), ("value", ctypes.c_uint8),
                ("reserved", ctypes.c_uint8)]


def _ioc(direction: int, type_: int, number: int, size: int) -> int:
    return (direction << 30) | (type_ << 8) | number | (size << 16)


MCC_IOC_GET_SNAPSHOT = _ioc(2, 0xB7, 0x00, ctypes.sizeof(Snapshot))
MCC_IOC_SET_CUSTOM_PROFILE = _ioc(1, 0xB7, 0x01, ctypes.sizeof(CustomProfile))
MCC_IOC_HEARTBEAT = _ioc(0, 0xB7, 0x02, 0)
MCC_IOC_SET_FIXED_PROFILE_EC = _ioc(
    1, 0xB7, 0x03, ctypes.sizeof(FixedProfileRequest)
)
MCC_IOC_SET_FAN_BOOST = _ioc(
    1, 0xB7, 0x04, ctypes.sizeof(FanBoostRequest)
)
MCC_IOC_SET_LID_LOGO = _ioc(1, 0xB7, 0x05, ctypes.sizeof(LogoRequest))
MCC_IOC_GET_IGPU_ECO_STATE = _ioc(
    2, 0xB7, 0x06, ctypes.sizeof(IgpuEcoState)
)
MCC_IOC_RESTORE_DEFAULT_FAN = _ioc(0, 0xB7, 0x07, 0)
MCC_IOC_END_LEASE = _ioc(0, 0xB7, 0x08, 0)
MCC_IOC_SET_IGPU_ECO = _ioc(1, 0xB7, 0x09, ctypes.sizeof(IgpuEcoRequest))
MCC_IOC_SET_INPUT_KEY_STATE = _ioc(
    1, 0xB7, 0x0A, ctypes.sizeof(InputKeyRequest)
)
MCC_IOC_SET_WEBCAM = _ioc(1, 0xB7, 0x11, ctypes.sizeof(DailyInputRequest))
MCC_IOC_SET_DAILY_INPUT = _ioc(1, 0xB7, 0x0B, ctypes.sizeof(DailyInputRequest))
MCC_IOC_SET_DAILY_LOGO = _ioc(1, 0xB7, 0x0C, ctypes.sizeof(DailyLogoRequest))
MCC_IOC_SET_DAILY_PERFORMANCE = _ioc(1, 0xB7, 0x0D, ctypes.sizeof(DailyPerformanceRequest))
MCC_IOC_SET_DAILY_POWER = _ioc(1, 0xB7, 0x0E, ctypes.sizeof(DailyPowerRequest))
MCC_IOC_GET_CHARGE_DIAGNOSTICS = _ioc(2, 0xB7, 0x0F, ctypes.sizeof(ChargeDiagnostics))
MCC_IOC_MUX_WAKE_DGPU = _ioc(1, 0xB7, 0x10, ctypes.sizeof(MuxWakeRequest))


def _array(values: tuple[int, ...]) -> ctypes.Array[ctypes.c_uint8]:
    return (ctypes.c_uint8 * 16)(*values)


def native_profile(profile: EncodedCustomProfile) -> CustomProfile:
    native = CustomProfile()
    native.api_version = API_VERSION
    native.flags = profile.flags
    native.fan_switch_ms = profile.fan_switch_ms
    native.cpu_spl_w = profile.cpu_spl_w
    native.cpu_sppt_w = profile.cpu_sppt_w
    native.cpu_fppt_w = profile.cpu_fppt_w
    native.cpu_tcc_c = profile.cpu_tcc_c
    native.gpu_ctgp_target_w = profile.gpu_ctgp_target_w
    native.gpu_dynamic_boost_w = profile.gpu_dynamic_boost_w
    native.cpu_up = _array(profile.cpu_up)
    native.cpu_down = _array(profile.cpu_down)
    native.cpu_duty = _array(profile.cpu_duty)
    native.gpu_up = _array(profile.gpu_up)
    native.gpu_down = _array(profile.gpu_down)
    native.gpu_duty = _array(profile.gpu_duty)
    return native


def snapshot_dict(snapshot: Snapshot) -> dict[str, object]:
    mode_names = {0: "office", 1: "balanced", 2: "turbo", 3: "custom",
                  255: "unknown"}
    result = {
        name: getattr(snapshot, name)
        for name, _type in snapshot._fields_
        if not name.startswith("reserved")
    }
    result["adapter_id"] = snapshot.adapter_id if snapshot.supported & SUPPORT_ADPT_READ else None
    result["dxdb"] = snapshot.dxdb if snapshot.supported & SUPPORT_DXDB_READ else None
    result["mode_name"] = mode_names.get(snapshot.mode, "unknown")
    logo_effect_names = {0: "single", 1: "breathing", 2: "mix",
                         255: "unknown"}
    result["logo_effect_name"] = logo_effect_names.get(
        snapshot.logo_effect, "unknown"
    )
    result["logo_rgb_raw"] = [
        snapshot.logo_red_raw,
        snapshot.logo_green_raw,
        snapshot.logo_blue_raw,
    ]
    # The configured level can survive a power change with all outputs dark.
    result["logo_configured_on"] = snapshot.logo_brightness > 0
    result["logo_effectively_on"] = result["logo_configured_on"]  # Legacy API alias.
    result["logo_output_on"] = None
    battery_health_names = {
        0: "performance",
        1: "balanced",
        2: "healthy",
        255: "unknown",
    }
    result["battery_health_raw_hex"] = f"0x{snapshot.battery_health_raw:02x}"
    result["battery_health_mode_name"] = battery_health_names.get(
        snapshot.battery_health_mode, "unknown"
    )
    # The UAPI stores flags as u8. Publish a stable JSON boolean contract;
    # daily performance admission and receipt validation require actual bools.
    result["fan_boost"] = bool(snapshot.fan_boost)
    result["ac_recovery_enabled"] = bool(snapshot.ac_recovery_enabled)
    result["usb_charger_enabled"] = bool(snapshot.usb_charger_enabled)
    result["fan_mode_raw_hex"] = f"0x{snapshot.fan_mode_raw:02x}"
    result["custom_command_raw_hex"] = (
        f"0x{snapshot.custom_command_raw:02x}"
    )
    raw = snapshot.custom_status_raw
    result["webcam_enabled"] = (not bool(raw & 0x08) if snapshot.supported & SUPPORT_WEBCAM
                                and raw != 0xff and not raw & 0x10 else None)
    result["custom_status_raw_hex"] = f"0x{snapshot.custom_status_raw:02x}"
    result["custom_mode_ec_raw_hex"] = (
        f"0x{snapshot.custom_mode_ec_raw:02x}"
    )
    result["custom_aml_enabled"] = bool(snapshot.custom_aml_enabled)
    result["win_key_locked"] = bool(snapshot.win_key_locked)
    result["fn_key_enabled"] = bool(snapshot.fn_key_enabled)
    result["copilot_key_locked"] = bool(snapshot.copilot_key_locked)
    result["writes_enabled"] = bool(snapshot.supported & SUPPORT_UNSAFE_WRITES)
    result["project_id_hex"] = f"0x{snapshot.project_id:02x}"
    return result


def igpu_eco_state_dict(state: IgpuEcoState) -> dict[str, object]:
    power_names = {0: "unknown", 1: "on", 2: "off"}
    return {
        "api_version": state.api_version,
        "dgpu_power_raw": state.dgpu_power_raw,
        "dgpu_power_raw_hex": f"0x{state.dgpu_power_raw:02x}",
        "dgpu_power_state": power_names.get(state.dgpu_power_state, "unknown"),
        "support_raw": state.support_raw,
        "support_raw_hex": f"0x{state.support_raw:02x}",
        "supported": bool(state.supported),
    }


def lease_restore_view(snapshot: dict[str, object]) -> dict[str, object]:
    """Return stable named state that must match after a lease rollback.

    Candidate temperatures/RPM/PWM are intentionally excluded.  EC 0x751 bit
    5 is firmware-owned read-back state, so the raw byte is normalized to the
    OEM mode and Fan Boost bits before comparison.  The named Custom gate
    fields are included because they are part of the firmware policy state.
    """

    result = {name: snapshot.get(name) for name in LEASE_RESTORE_FIELDS}
    result["fan_mode_authoritative_bits"] = int(snapshot["fan_mode_raw"]) & 0xD0
    result["custom_command_bit"] = int(snapshot["custom_command_raw"]) & 0x80
    result["custom_status_bit"] = int(snapshot["custom_status_raw"]) & 0x40
    return result


class Backend:
    def __init__(self, path: str = DEVICE_PATH, writable: bool = False):
        flags = os.O_RDWR if writable else os.O_RDONLY
        self._fd = os.open(path, flags | os.O_CLOEXEC)
        self.path = path

    def close(self) -> None:
        if self._fd >= 0:
            os.close(self._fd)
            self._fd = -1

    def __enter__(self) -> "Backend":
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def snapshot(self) -> Snapshot:
        value = Snapshot()
        fcntl.ioctl(self._fd, MCC_IOC_GET_SNAPSHOT, value, True)
        if value.api_version != API_VERSION:
            raise RuntimeError(
                f"kernel ABI version {value.api_version}, expected {API_VERSION}"
            )
        return value

    def charge_diagnostics(self) -> ChargeDiagnostics:
        value = ChargeDiagnostics()
        fcntl.ioctl(self._fd, MCC_IOC_GET_CHARGE_DIAGNOSTICS, value, True)
        if value.api_version != API_VERSION:
            raise RuntimeError(
                f"kernel ABI version {value.api_version}, expected {API_VERSION}"
            )
        return value

    def igpu_eco_state(self) -> IgpuEcoState:
        value = IgpuEcoState()
        fcntl.ioctl(self._fd, MCC_IOC_GET_IGPU_ECO_STATE, value, True)
        if value.api_version != API_VERSION:
            raise RuntimeError(
                f"kernel ABI version {value.api_version}, expected {API_VERSION}"
            )
        return value

    def set_igpu_eco(self, enabled: bool) -> None:
        request = IgpuEcoRequest(api_version=API_VERSION, target=int(enabled))
        fcntl.ioctl(self._fd, MCC_IOC_SET_IGPU_ECO, request, False)

    def set_battery_eco(self, enabled: bool) -> None:
        command = _ioc(0, 0xB7, 0x14 if enabled else 0x15, 0)
        fcntl.ioctl(self._fd, command)

    def mux_wake_dgpu(self, expected_power_raw: int) -> None:
        if expected_power_raw not in (0x55, 0xaa):
            raise ValueError("MUX preparation requires a known dGPU power state")
        request = MuxWakeRequest(api_version=API_VERSION, expected_power_raw=expected_power_raw)
        fcntl.ioctl(self._fd, MCC_IOC_MUX_WAKE_DGPU, request, False)

    def set_input_key_state(self, selector: int, value: bool) -> None:
        if selector not in (
            INPUT_WIN_KEY_LOCKED,
            INPUT_FN_KEY_ENABLED,
            INPUT_COPILOT_KEY_LOCKED,
        ):
            raise ValueError(f"unknown input key selector: {selector}")
        request = InputKeyRequest(
            api_version=API_VERSION,
            selector=selector,
            value=int(value),
        )
        fcntl.ioctl(self._fd, MCC_IOC_SET_INPUT_KEY_STATE, request, False)

    def set_custom_profile(self, profile: EncodedCustomProfile) -> None:
        fcntl.ioctl(self._fd, MCC_IOC_SET_CUSTOM_PROFILE,
                    native_profile(profile), False)

    def set_webcam(self, expected: bool, enabled: bool) -> None:
        if type(expected) is not bool or type(enabled) is not bool:
            raise ValueError("camera states must be booleans")
        request = DailyInputRequest(api_version=API_VERSION, expected=expected, value=enabled)
        fcntl.ioctl(self._fd, MCC_IOC_SET_WEBCAM, request, False)

    def set_daily_input(self, selector: int, expected: bool, value: bool) -> None:
        if selector not in (INPUT_WIN_KEY_LOCKED, INPUT_FN_KEY_ENABLED):
            raise ValueError("daily input accepts Win and Fn only")
        if type(expected) is not bool or type(value) is not bool:
            raise ValueError("daily input states must be booleans")
        request = DailyInputRequest(api_version=API_VERSION, selector=selector,
                                    expected=expected, value=value)
        fcntl.ioctl(self._fd, MCC_IOC_SET_DAILY_INPUT, request, False)

    def set_daily_logo(self, before: dict, *, enabled: bool, effect: int,
                       brightness: int, breathing_color: int, rgb: tuple[int, int, int]) -> None:
        request = DailyLogoRequest(
            target=LogoRequest(api_version=API_VERSION, enabled=enabled, effect=effect,
                               brightness=brightness, breathing_color=breathing_color,
                               red=rgb[0], green=rgb[1], blue=rgb[2]),
            expected_effect=before["logo_effect"], expected_brightness=before["logo_brightness"],
            expected_red_raw=before["logo_red_raw"], expected_green_raw=before["logo_green_raw"],
            expected_blue_raw=before["logo_blue_raw"], expected_breathing_color=before["logo_breathing_color"],
        )
        fcntl.ioctl(self._fd, MCC_IOC_SET_DAILY_LOGO, request, False)

    def set_daily_performance(self, selector: int, value: int, before: dict) -> None:
        if (type(selector) is not int or selector not in (0, 1) or
                type(value) is not int or not 0 <= value <= (2 if selector == 0 else 1) or
                type(before.get("mode")) is not int or not 0 <= before["mode"] <= 3 or
                type(before.get("fan_boost")) is not bool):
            raise ValueError("invalid named daily performance state")
        request = DailyPerformanceRequest(api_version=API_VERSION, selector=selector,
            value=value, expected_mode=before["mode"], expected_fan_boost=before["fan_boost"])
        fcntl.ioctl(self._fd, MCC_IOC_SET_DAILY_PERFORMANCE, request, False)

    def set_daily_power(self, selector: int, expected: bool, value: bool) -> None:
        if (type(selector) is not int or selector not in (DAILY_POWER_USB_CHARGER, DAILY_POWER_AC_RECOVERY) or
                type(expected) is not bool or type(value) is not bool):
            raise ValueError("invalid named daily power state")
        request = DailyPowerRequest(api_version=API_VERSION, selector=selector,
                                    expected=expected, value=value)
        fcntl.ioctl(self._fd, MCC_IOC_SET_DAILY_POWER, request, False)

    def set_fixed_profile_ec(self, mode: int) -> None:
        request = FixedProfileRequest(api_version=API_VERSION, mode=mode)
        fcntl.ioctl(self._fd, MCC_IOC_SET_FIXED_PROFILE_EC, request, False)

    def set_fan_boost(self, enabled: bool) -> None:
        request = FanBoostRequest(api_version=API_VERSION, enabled=enabled)
        fcntl.ioctl(self._fd, MCC_IOC_SET_FAN_BOOST, request, False)

    def set_lid_logo(self, *, enabled: bool, effect: int, brightness: int,
                     breathing_color: int, rgb: tuple[int, int, int]) -> None:
        request = LogoRequest(
            api_version=API_VERSION,
            enabled=enabled,
            effect=effect,
            brightness=brightness,
            breathing_color=breathing_color,
            red=rgb[0],
            green=rgb[1],
            blue=rgb[2],
        )
        fcntl.ioctl(self._fd, MCC_IOC_SET_LID_LOGO, request, False)

    def restore_default_fan(self) -> None:
        fcntl.ioctl(self._fd, MCC_IOC_RESTORE_DEFAULT_FAN)

    def trial_charge_target(self, percent: int) -> None:
        if not 40 <= percent <= 99:
            raise ValueError("trial target must be 40..99 percent")
        request = ctypes.c_uint32(percent)
        fcntl.ioctl(self._fd, _ioc(1, 0xB7, 0x12, ctypes.sizeof(request)), request, False)

    def heartbeat(self) -> None:
        fcntl.ioctl(self._fd, MCC_IOC_HEARTBEAT)

    def restore_daily_fan(self) -> None:
        fcntl.ioctl(self._fd, _ioc(0, 0xB7, 0x13, 0))

    def end_lease(self) -> None:
        fcntl.ioctl(self._fd, MCC_IOC_END_LEASE)
