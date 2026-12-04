"""Validation and wire encoding for the verified Custom performance path."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

API_VERSION = 2
FAN_POINTS = 16
GPU_DEFAULT_TGP_W = 65
GPU_MAX_CTGP_W = 115

FLAG_TCC_ENABLED = 1 << 0
FLAG_DYNAMIC_BOOST_ENABLED = 1 << 1
FLAG_FAN_RESPECTIVE = 1 << 2
FLAG_FAN_SWITCH_ENABLED = 1 << 3
FLAG_CTGP_CONTROL_ENABLED = 1 << 4

MODE_VALUES = {"office": 0, "balanced": 1, "turbo": 2, "custom": 3}
# Command bytes recovered from the original EXE.  The physical key was observed
# returning 0xA0/0x30/0x20 on this machine; its common bit 5 is firmware-owned
# read-back state and is intentionally not added to Balanced/Turbo writes.
FAN_MODE_VALUES = {"office": 0xA0, "balanced": 0x00, "turbo": 0x10,
                   "custom": 0x00}
FIXED_CTGP_TARGET_W = {"office": 65, "balanced": 115, "turbo": 115}
FIXED_PROFILE_EVIDENCE = {
    "profile_snapshot": "capture-20260813-022432/001-startup-baseline",
    "office_profile": "Mode2_Profile1.json",
    "office_profile_sha256":
        "134ca01bed1f75a9b2c1bb9b0ef3c7d43559225b86db73dc823c5f3ba66b3e49",
    "balanced_profile": "Mode1_Profile1.json",
    "balanced_profile_sha256":
        "a8d10d5c72c28b6c21d096cf9d44e8b2ccbfe3cade004a840728f3116da197bf",
    "turbo_profile": "Mode3_Profile1.json",
    "turbo_profile_sha256":
        "5a68dc39ed18c819654662b3ae076d58926a62d91ae3f7837f7f29c43985ec9e",
    "fan_tables": "M2T1/M1T1/M3T1 (identical values; names differ)",
    "fan_table_sha256": {
        "office_M2T1":
            "3c12819f9ca186571987485aec52085c386e1d4b5f529c6e8ec28caf4a1fa508",
        "balanced_M1T1":
            "f9ebdd8e655517baa85bec654e4de852a895edd559fbc5e0ec8a2ef8969e7b06",
        "turbo_M3T1":
            "4947c2fbcf28d4e6c4fbd4bb3ec89d5cadcfe54017c12cfd5bdf3782102bec9d",
    },
}
DEFAULT_FAN_EVIDENCE = {
    "source": "same-machine installed Windows runtime configuration",
    "snapshot": (
        "capture-20260813-080815/004-restore-to-balanced/"
        "runtime-config/UserFanTables"
    ),
    "mode_tables": {
        "office": {
            "file": "M2T1.json",
            "sha256": "3c12819f9ca186571987485aec52085c386e1d4b5f529c6e8ec28caf4a1fa508",
        },
        "balanced": {
            "file": "M1T1.json",
            "sha256": "f9ebdd8e655517baa85bec654e4de852a895edd559fbc5e0ec8a2ef8969e7b06",
        },
        "turbo": {
            "file": "M3T1.json",
            "sha256": "4947c2fbcf28d4e6c4fbd4bb3ec89d5cadcfe54017c12cfd5bdf3782102bec9d",
        },
        "custom": {
            "file": "M4T1.json",
            "sha256": "1567ce281b137d45446a23e335722ea17a9dcb901994e94eb44879b8105cb84a",
        },
    },
    "runtime_default_tables": {
        "office": {
            "file": "DefaultFanTable_Office.json",
            "sha256": "c2e8cf9fdc7ed6e2ea35bcb9282a748ce9efeb7ef796e569de831d04df5fc09e",
        },
        "balanced": {
            "file": "DefaultFanTable_Gaming.json",
            "sha256": "04bab734b66541a9f56df923b2b14c58af819e8a9edccf4a295d8a6fd5c7f8cb",
        },
        "turbo": {
            "file": "DefaultFanTable_Turbo.json",
            "sha256": "784cc68e64430e4d34303bc0b8fc6e8cc58293b848ab2af2c3ecbdddb5eabb79",
        },
    },
    "semantic_relationship": (
        "M1T1/M2T1/M3T1/M4T1 and all three runtime DefaultFanTable files "
        "are identical after removing only Name"
    ),
    "installer_template_boundary": (
        "the installer-extracted DefaultFanTable files have different hashes "
        "and values and must never be used for this machine's restore write"
    ),
}

LOGO_EFFECT_VALUES = {"single": 0, "breathing": 1, "mix": 2}
LOGO_BREATHING_COLORS = {
    "white": (1, (255, 255, 255)),
    "red": (2, (255, 0, 0)),
    "green": (3, (0, 255, 0)),
    "blue": (4, (0, 0, 255)),
    "yellow": (5, (255, 255, 0)),
    "purple": (6, (136, 0, 255)),
    "cyan": (7, (0, 255, 255)),
}

_FIXED_CPU_UP = (0, 48, 52, 56, 60, 64, 68, 72,
                 76, 80, 85, 255, 255, 255, 255, 255)
_FIXED_CPU_DOWN = (46, 50, 54, 58, 62, 66, 70, 74,
                   78, 82, 255, 255, 255, 255, 255, 255)
_FIXED_GPU_UP = (0, 46, 50, 54, 58, 62, 66, 70,
                 74, 78, 81, 255, 255, 255, 255, 255)
_FIXED_GPU_DOWN = (44, 48, 52, 56, 60, 64, 68, 72,
                   76, 80, 255, 255, 255, 255, 255, 255)
_FIXED_DUTY = (0, 30, 35, 40, 50, 55, 60, 70,
               80, 90, 100, 100, 100, 100, 100, 100)

DEFAULT_FAN_MODE_TABLE = {
    "office": "M2T1",
    "balanced": "M1T1",
    "turbo": "M3T1",
    "custom": "M4T1",
}

# The installed Windows runtime rewrote all seven same-machine tables to these
# values.  The names/hashes differ, but the JSON is identical after deleting
# only Name.  Do not replace this with the installer-extracted generic files.
_MACHINE_RUNTIME_DEFAULT_FAN = (
    _FIXED_CPU_UP,
    _FIXED_CPU_DOWN,
    _FIXED_DUTY,
    _FIXED_GPU_UP,
    _FIXED_GPU_DOWN,
    _FIXED_DUTY,
)


class ProfileError(ValueError):
    """The profile cannot be encoded safely."""


@dataclass(frozen=True)
class EncodedCustomProfile:
    flags: int
    fan_switch_ms: int
    cpu_spl_w: int
    cpu_sppt_w: int
    cpu_fppt_w: int
    cpu_tcc_c: int
    gpu_ctgp_target_w: int
    gpu_dynamic_boost_w: int
    cpu_up: tuple[int, ...]
    cpu_down: tuple[int, ...]
    cpu_duty: tuple[int, ...]
    gpu_up: tuple[int, ...]
    gpu_down: tuple[int, ...]
    gpu_duty: tuple[int, ...]


@dataclass(frozen=True)
class WireWrite:
    offset: int
    value: int | None
    field: str
    operation: str = "write"
    mask: int | None = None


def load_profile(path: str | Path) -> dict[str, Any]:
    with Path(path).open("r", encoding="utf-8") as handle:
        value = json.load(handle)
    if not isinstance(value, dict):
        raise ProfileError("profile root must be an object")
    return value


def _require_keys(value: dict[str, Any], required: set[str], context: str,
                  optional: set[str] | None = None) -> None:
    optional = optional or set()
    missing = required - value.keys()
    unknown = value.keys() - required - optional
    if missing:
        raise ProfileError(f"{context}: missing keys: {', '.join(sorted(missing))}")
    if unknown:
        raise ProfileError(f"{context}: unknown keys: {', '.join(sorted(unknown))}")


def _integer(value: Any, name: str, minimum: int, maximum: int) -> int:
    if type(value) is not int:
        raise ProfileError(f"{name}: expected integer")
    if not minimum <= value <= maximum:
        raise ProfileError(f"{name}: expected {minimum}..{maximum}, got {value}")
    return value


def _boolean(value: Any, name: str) -> bool:
    if type(value) is not bool:
        raise ProfileError(f"{name}: expected boolean")
    return value


def _fan_curve(value: Any, name: str) -> tuple[tuple[int, ...], ...]:
    if not isinstance(value, list) or len(value) != FAN_POINTS:
        raise ProfileError(f"fan.{name}: expected exactly {FAN_POINTS} points")

    up: list[int] = []
    down: list[int] = []
    duty: list[int] = []
    for index, point in enumerate(value):
        if not isinstance(point, dict):
            raise ProfileError(f"fan.{name}[{index}]: expected object")
        _require_keys(point, {"id", "up_c", "down_c", "duty_percent"},
                      f"fan.{name}[{index}]")
        point_id = _integer(point["id"], f"fan.{name}[{index}].id", 0, 15)
        if point_id != index:
            raise ProfileError(f"fan.{name}[{index}].id: expected {index}")
        up.append(_integer(point["up_c"], f"fan.{name}[{index}].up_c", 0, 255))
        down.append(_integer(point["down_c"], f"fan.{name}[{index}].down_c", 0, 255))
        duty.append(_integer(point["duty_percent"],
                             f"fan.{name}[{index}].duty_percent", 0, 100))

    if up[0] != 0:
        raise ProfileError(f"fan.{name}: point 0 up_c must be 0")
    if up[-1] != 255:
        raise ProfileError(f"fan.{name}: point 15 up_c must be 255")
    if down[-1] != 255:
        raise ProfileError(f"fan.{name}: point 15 down_c must be 255")
    for field_name, entries in (("up_c", up), ("down_c", down)):
        if any(current != 255 and current <= previous
               for previous, current in zip(entries, entries[1:])):
            raise ProfileError(
                f"fan.{name}: active {field_name} values must be strictly increasing"
            )
    if any(current < previous for previous, current in zip(duty, duty[1:])):
        raise ProfileError(f"fan.{name}: duty_percent must be nondecreasing")
    return tuple(up), tuple(down), tuple(duty)


def validate_profile(profile: dict[str, Any]) -> EncodedCustomProfile:
    _require_keys(profile, {"schema_version", "cpu", "gpu", "fan"}, "profile",
                  {"evidence"})
    if profile["schema_version"] != API_VERSION:
        raise ProfileError(f"schema_version: expected {API_VERSION}")

    cpu = profile["cpu"]
    gpu = profile["gpu"]
    fan = profile["fan"]
    if not isinstance(cpu, dict) or not isinstance(gpu, dict) or not isinstance(fan, dict):
        raise ProfileError("cpu, gpu and fan must be objects")

    _require_keys(cpu, {"spl_w", "sppt_w", "fppt_w", "tcc_enabled", "tcc_c"},
                  "cpu")
    spl = _integer(cpu["spl_w"], "cpu.spl_w", 10, 145)
    sppt = _integer(cpu["sppt_w"], "cpu.sppt_w", 10, 145)
    fppt = _integer(cpu["fppt_w"], "cpu.fppt_w", 10, 174)
    if not spl <= sppt <= fppt:
        raise ProfileError("cpu: expected spl_w <= sppt_w <= fppt_w")
    tcc_enabled = _boolean(cpu["tcc_enabled"], "cpu.tcc_enabled")
    tcc = _integer(cpu["tcc_c"], "cpu.tcc_c", 75, 98)

    _require_keys(gpu, {"ctgp_control_enabled", "ctgp_target_w",
                        "dynamic_boost_enabled", "dynamic_boost_w"},
                  "gpu")
    ctgp_control_enabled = _boolean(
        gpu["ctgp_control_enabled"], "gpu.ctgp_control_enabled"
    )
    ctgp = _integer(gpu["ctgp_target_w"], "gpu.ctgp_target_w",
                    GPU_DEFAULT_TGP_W, GPU_MAX_CTGP_W)
    dynamic_boost_enabled = _boolean(gpu["dynamic_boost_enabled"],
                                     "gpu.dynamic_boost_enabled")
    dynamic_boost = _integer(gpu["dynamic_boost_w"], "gpu.dynamic_boost_w", 5, 25)

    _require_keys(fan, {"respective", "switch_speed_enabled", "switch_speed_ms",
                        "cpu", "gpu"}, "fan")
    respective = _boolean(fan["respective"], "fan.respective")
    switch_enabled = _boolean(fan["switch_speed_enabled"],
                              "fan.switch_speed_enabled")
    switch_ms = _integer(fan["switch_speed_ms"], "fan.switch_speed_ms", 100, 12700)
    if switch_ms % 100:
        raise ProfileError("fan.switch_speed_ms: expected a multiple of 100")
    cpu_up, cpu_down, cpu_duty = _fan_curve(fan["cpu"], "cpu")
    gpu_up, gpu_down, gpu_duty = _fan_curve(fan["gpu"], "gpu")
    if cpu_up[1] == 0 and cpu_up[2] == 0:
        raise ProfileError("fan.cpu: encoded 0xF00/0xF01 cannot both be zero")

    flags = 0
    if tcc_enabled:
        flags |= FLAG_TCC_ENABLED
    if dynamic_boost_enabled:
        flags |= FLAG_DYNAMIC_BOOST_ENABLED
    if respective:
        flags |= FLAG_FAN_RESPECTIVE
    if switch_enabled:
        flags |= FLAG_FAN_SWITCH_ENABLED
    if ctgp_control_enabled:
        flags |= FLAG_CTGP_CONTROL_ENABLED

    return EncodedCustomProfile(
        flags=flags,
        fan_switch_ms=switch_ms,
        cpu_spl_w=spl,
        cpu_sppt_w=sppt,
        cpu_fppt_w=fppt,
        cpu_tcc_c=tcc,
        gpu_ctgp_target_w=ctgp,
        gpu_dynamic_boost_w=dynamic_boost,
        cpu_up=cpu_up,
        cpu_down=cpu_down,
        cpu_duty=cpu_duty,
        gpu_up=gpu_up,
        gpu_down=gpu_down,
        gpu_duty=gpu_duty,
    )


def encode_fan_table(profile: EncodedCustomProfile) -> list[WireWrite]:
    writes: list[WireWrite] = []
    for prefix, up, down, duty, up_base, down_base, duty_base in (
        ("cpu", profile.cpu_up, profile.cpu_down, profile.cpu_duty,
         0xF00, 0xF11, 0xF20),
        ("gpu", profile.gpu_up, profile.gpu_down, profile.gpu_duty,
         0xF30, 0xF41, 0xF50),
    ):
        for index in range(15):
            writes.append(WireWrite(up_base + index, up[index + 1],
                                    f"fan.{prefix}.up[{index + 1}]"))
        writes.append(WireWrite(up_base + 15, 0xFF, f"fan.{prefix}.up_tail"))
        for index in range(15):
            writes.append(WireWrite(down_base + index, down[index],
                                    f"fan.{prefix}.down[{index}]"))
        for index in range(FAN_POINTS):
            writes.append(WireWrite(duty_base + index, duty[index] * 2,
                                    f"fan.{prefix}.duty[{index}]*2"))
    return writes


def custom_wire_plan(profile: EncodedCustomProfile) -> list[WireWrite]:
    fan_switch = (0x80 | profile.fan_switch_ms // 100) \
        if profile.flags & FLAG_FAN_SWITCH_ENABLED else 0
    tcc = (0x80 | profile.cpu_tcc_c) \
        if profile.flags & FLAG_TCC_ENABLED else 0
    boost_enabled = bool(profile.flags & FLAG_DYNAMIC_BOOST_ENABLED)

    plan = [
        WireWrite(0x743, 0x04, "Custom preamble: cTGP function control",
                  "set-bits", 0x04),
        WireWrite(0x743, 0x01,
                  "Custom preamble: Dynamic Boost function control",
                  "set-bits", 0x01),
        WireWrite(0x743, 0x02, "Custom preamble: Dynamic Boost enable",
                  "set-bits", 0x02),
        WireWrite(0x727, 0x40, "CustomerModeLightOn: custom status",
                  "set-bits", 0x40),
        WireWrite(0x751, 0, "mode=custom, preserve fan boost",
                  "masked-write", 0xBF),
        WireWrite(0x726, 0x80, "custom mode command bit", "set-bits", 0x80),
        WireWrite(0x7C6, 0, "disable RAM fan table", "clear-bits", 0x04),
    ]
    plan.extend(encode_fan_table(profile))
    plan.extend([
        WireWrite(0x7C5, 0x80 if profile.flags & FLAG_FAN_RESPECTIVE else 0,
                  "fan respective", "masked-write", 0x80),
        WireWrite(0x7C6, 0x04, "enable RAM fan table", "set-bits", 0x04),
        WireWrite(0x783, profile.cpu_spl_w, "cpu SPL W"),
        WireWrite(0x784, profile.cpu_sppt_w, "cpu sPPT W"),
        WireWrite(0x785, profile.cpu_fppt_w, "cpu fPPT W"),
        WireWrite(0x786, tcc, "cpu Tj Max"),
        WireWrite(0x743,
                  0x04 if profile.flags & FLAG_CTGP_CONTROL_ENABLED else 0,
                  "Configurable TGP function control", "masked-write", 0x04),
        WireWrite(0x744, profile.gpu_ctgp_target_w - GPU_DEFAULT_TGP_W,
                  "GPU cTGP target - 65 W"),
        WireWrite(0x745, 0xFF if boost_enabled else 0,
                  "Dynamic Boost processing target"),
        WireWrite(0x746, profile.gpu_dynamic_boost_w if boost_enabled else 0,
                  "Dynamic Boost maximum W"),
        WireWrite(0x743, 0x02 if boost_enabled else 0,
                  "Dynamic Boost enable", "masked-write", 0x02),
        WireWrite(0x743, 0x01, "Dynamic Boost function control",
                  "set-bits", 0x01),
        WireWrite(0x787, fan_switch, "fan switching speed"),
    ])
    return plan


def fixed_profile(mode: str) -> EncodedCustomProfile:
    if mode not in FIXED_CTGP_TARGET_W:
        raise ProfileError(f"mode: expected office, balanced or turbo, got {mode}")
    return EncodedCustomProfile(
        flags=0,
        fan_switch_ms=300,
        cpu_spl_w=0,
        cpu_sppt_w=0,
        cpu_fppt_w=0,
        cpu_tcc_c=0,
        gpu_ctgp_target_w=FIXED_CTGP_TARGET_W[mode],
        gpu_dynamic_boost_w=0,
        cpu_up=_FIXED_CPU_UP,
        cpu_down=_FIXED_CPU_DOWN,
        cpu_duty=_FIXED_DUTY,
        gpu_up=_FIXED_GPU_UP,
        gpu_down=_FIXED_GPU_DOWN,
        gpu_duty=_FIXED_DUTY,
    )


def fixed_profile_ec_wire_plan(mode: str) -> list[WireWrite]:
    profile = fixed_profile(mode)
    plan = [
        WireWrite(0x751, FAN_MODE_VALUES[mode],
                  f"mode={mode}, preserve current fan boost",
                  "masked-write", 0x40),
        WireWrite(0x727, 0, "CustomerModeLightOff: clear custom status",
                  "clear-bits", 0x40),
        WireWrite(0x726, 0, "clear custom mode command bit", "clear-bits", 0x80),
        WireWrite(0x7C6, 0, "disable RAM fan table", "clear-bits", 0x04),
    ]
    plan.extend(encode_fan_table(profile))
    plan.extend([
        WireWrite(0x7C5, 0, "fixed profile uses shared fan control",
                  "clear-bits", 0x80),
        WireWrite(0x7C6, 0x04, "enable RAM fan table", "set-bits", 0x04),
        WireWrite(0x783, 0, "clear CPU SPL software override"),
        WireWrite(0x784, 0, "clear CPU sPPT software override"),
        WireWrite(0x785, 0, "clear CPU fPPT software override"),
        WireWrite(0x744, profile.gpu_ctgp_target_w - GPU_DEFAULT_TGP_W,
                  "GPU cTGP target - 65 W"),
        WireWrite(0x787, 0, "disable fan switching speed"),
    ])
    return plan


def default_fan_wire_plan(current_mode: str) -> list[WireWrite]:
    if current_mode not in MODE_VALUES:
        raise ProfileError(
            "current mode: expected office, balanced, turbo or custom"
        )
    # Resolve the current mode even though this BIOS installation currently
    # stores identical values in M2T1/M1T1/M3T1/M4T1.  The kernel performs the
    # authoritative live-mode decode and rejects ambiguous firmware state.
    DEFAULT_FAN_MODE_TABLE[current_mode]
    values = _MACHINE_RUNTIME_DEFAULT_FAN
    profile = EncodedCustomProfile(
        flags=0,
        fan_switch_ms=0,
        cpu_spl_w=0,
        cpu_sppt_w=0,
        cpu_fppt_w=0,
        cpu_tcc_c=0,
        gpu_ctgp_target_w=GPU_DEFAULT_TGP_W,
        gpu_dynamic_boost_w=0,
        cpu_up=values[0],
        cpu_down=values[1],
        cpu_duty=values[2],
        gpu_up=values[3],
        gpu_down=values[4],
        gpu_duty=values[5],
    )
    return [
        WireWrite(0x7C6, 0, "disable RAM fan table", "clear-bits", 0x04),
        *encode_fan_table(profile),
        WireWrite(0x7C5, 0, "restore shared fan output", "clear-bits", 0x80),
        WireWrite(0x7C6, 0x04, "enable RAM fan table", "set-bits", 0x04),
    ]


def fan_boost_wire_plan(enabled: bool, current_mode: str) -> list[WireWrite]:
    if current_mode not in MODE_VALUES:
        raise ProfileError(
            "current mode: expected office, balanced, turbo or custom"
        )
    fan_mode = FAN_MODE_VALUES[current_mode] | (0x40 if enabled else 0)
    custom_value = 0x80 if current_mode == "custom" else 0
    return [
        WireWrite(0x751, fan_mode,
                  f"fan boost {'on' if enabled else 'off'} in {current_mode}"),
        WireWrite(0x726, custom_value, "maintain custom mode command bit",
                  "masked-write", 0x80),
    ]


def logo_color_raw(value: int) -> int:
    if not 0 <= value <= 255:
        raise ProfileError(f"logo RGB: expected 0..255, got {value}")
    return min(value * 10 // 51, 50)


def lid_logo_wire_plan(*, enabled: bool, effect: str = "single",
                       brightness: int = 4,
                       rgb: tuple[int, int, int] = (0, 255, 255),
                       breathing_color: str = "white") -> list[WireWrite]:
    if not enabled:
        return [
            WireWrite(0x7AB, 0, "logo brightness/power off",
                      "clear-bits", 0xE0),
            WireWrite(0x78C, 0x10, "apply Logo state", "set-bits", 0x10),
        ]
    if effect not in LOGO_EFFECT_VALUES:
        raise ProfileError("logo effect: expected single, breathing or mix")
    if not 0 <= brightness <= 4:
        raise ProfileError("logo brightness: expected 0..4")

    plan = [
        WireWrite(0x767, 0x80 if effect == "mix" else 0,
                  "Mix mode bit", "masked-write", 0x80),
    ]
    if effect == "single":
        raw = tuple(logo_color_raw(value) for value in rgb)
        if raw == (0, 0, 0):
            raise ProfileError(
                "logo single RGB: OEM path cannot apply quantized all-black"
            )
        plan.append(WireWrite(0x7C5, 0, "clear Breathing color",
                              "clear-bits", 0x07))
        plan.extend([
            WireWrite(0x769, raw[0], "Single red / 5.1"),
            WireWrite(0x76A, raw[1], "Single green / 5.1"),
            WireWrite(0x76B, raw[2], "Single blue / 5.1"),
        ])
    elif effect == "breathing":
        if breathing_color not in LOGO_BREATHING_COLORS:
            raise ProfileError(
                "logo breathing color: expected "
                + ", ".join(LOGO_BREATHING_COLORS)
            )
        color_index = LOGO_BREATHING_COLORS[breathing_color][0]
        plan.append(WireWrite(0x7C5, color_index, "Breathing preset color",
                              "masked-write", 0x07))
    else:
        plan.append(WireWrite(0x7C5, 0, "clear Breathing color",
                              "clear-bits", 0x07))

    plan.extend([
        WireWrite(0x7AB, brightness << 5, "logo brightness",
                  "masked-write", 0xE0),
        WireWrite(0x78C, 0x10, "apply Logo state", "set-bits", 0x10),
    ])
    return plan
