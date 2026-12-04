"""Read-only preflight and result helpers for the first fixed-mode EC test."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from .backend import (
    LEASE_RESTORE_FIELDS,
    SUPPORT_CUSTOM_CPU,
    SUPPORT_CUSTOM_GPU_EC,
    SUPPORT_EXPLICIT_LEASE_END,
    SUPPORT_FAN_BOOST,
    SUPPORT_FAN_DEFAULT_RESTORE,
    SUPPORT_FAN_TABLE,
    SUPPORT_FULL_FAN_TABLE_VERIFY,
    SUPPORT_LID_LOGO,
    SUPPORT_INPUT_KEY_STATE,
    SUPPORT_INPUT_KEY_WRITE,
)
from .profile import (
    EncodedCustomProfile,
    FLAG_CTGP_CONTROL_ENABLED,
    FLAG_DYNAMIC_BOOST_ENABLED,
    FLAG_FAN_RESPECTIVE,
    FLAG_FAN_SWITCH_ENABLED,
    FLAG_TCC_ENABLED,
)
from .software_profile import legacy_sync_processes


CPU_TEMP_LIMIT_C = 80.0
GPU_TEMP_LIMIT_C = 75.0
CPU_RUNTIME_ABORT_C = 90.0
GPU_RUNTIME_ABORT_C = 85.0
OEM_CPU_RUNTIME_ABORT_C = 100
OEM_GPU_RUNTIME_ABORT_C = 90
LOAD_PER_CPU_LIMIT = 0.50
CPU_POWER_COMMAND_FIELDS = (
    "cpu_spl_w",
    "cpu_sppt_w",
    "cpu_fppt_w",
)


def _stable_expected(
    before: dict[str, object],
    overrides: dict[str, object],
) -> dict[str, object]:
    expected = {
        name: before[name]
        for name in LEASE_RESTORE_FIELDS
        if name in before
    }
    if "logo_effectively_on" in before:
        expected["logo_effectively_on"] = before["logo_effectively_on"]
    expected.update(overrides)
    return expected


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return None


def _standard_temperatures(hwmon_root: Path = Path("/sys/class/hwmon")) \
        -> dict[str, Any]:
    readings: list[dict[str, Any]] = []
    cpu_values: list[float] = []
    gpu_values: list[float] = []
    for hwmon in sorted(hwmon_root.glob("hwmon*")):
        name = _read(hwmon / "name")
        if not name:
            continue
        for path in sorted(hwmon.glob("temp*_input")):
            raw = _read(path)
            try:
                value = int(raw) / 1000.0 if raw is not None else None
            except ValueError:
                value = None
            if value is None:
                continue
            label = _read(path.with_name(path.name.replace("_input", "_label")))
            readings.append({
                "source": name,
                "label": label,
                "celsius": value,
            })
            if name in ("k10temp", "acpitz_0", "acpitz_1") or \
                    name.startswith("acpitz"):
                cpu_values.append(value)
            if name in ("amdgpu", "nvidia") or name.startswith("nvidia"):
                gpu_values.append(value)
    return {
        "readings": readings,
        "cpu_max_c": max(cpu_values) if cpu_values else None,
        "gpu_max_c": max(gpu_values) if gpu_values else None,
    }


def _supply_context(power_root: Path) -> tuple[bool | None, list[dict]]:
    sources = []
    known = []
    for supply in sorted(power_root.glob("*")):
        kind = _read(supply / "type")
        if kind not in ("Mains", "USB", "USB_C", "USB_PD", "USB_PD_DRP", "Wireless"):
            continue
        raw = _read(supply / "online")
        sources.append({"name": supply.name, "type": kind, "online": raw})
        # Retain the established preflight admission criteria.
        if kind in ("Mains", "USB", "USB_C") and raw in ("0", "1"):
            known.append(raw == "1")
    return (any(known) if known else None), sources


def fixed_mode_validation_preflight(
    snapshot: dict[str, object],
    *,
    lease_state: str | None = None,
    proc_root: Path = Path("/proc"),
    hwmon_root: Path = Path("/sys/class/hwmon"),
    power_root: Path = Path("/sys/class/power_supply"),
    load_average: tuple[float, float, float] | None = None,
    cpu_count: int | None = None,
) -> dict[str, Any]:
    temperatures = _standard_temperatures(hwmon_root)
    load_average = load_average or os.getloadavg()
    cpu_count = cpu_count or os.cpu_count() or 1
    load_per_cpu = load_average[0] / cpu_count
    blockers = []

    if lease_state != "idle":
        blockers.append(
            "kernel lease state is not confirmed idle"
            if lease_state is None else
            f"kernel lease state is {lease_state!r}, expected 'idle'"
        )
    if not bool(snapshot.get("writes_enabled")):
        blockers.append("kernel write gate is closed")
    if not int(snapshot.get("supported", 0)) & SUPPORT_EXPLICIT_LEASE_END:
        blockers.append("kernel lacks synchronous lease-end rollback")
    if snapshot.get("project_id") != 0x1A:
        blockers.append("EC project ID is not 0x1a")
    if snapshot.get("mode_name") == "unknown":
        blockers.append("current OEM mode is unknown")
    if int(snapshot.get("fan_mode_raw", 0)) & 0x90 == 0x90 and \
            not bool(snapshot.get("custom_mode")):
        blockers.append("current EC mode bits 7/4 are ambiguous (0x90)")
    ac_online, power_sources = _supply_context(power_root)
    if ac_online is not True:
        blockers.append("AC mains is not confirmed online")
    if temperatures["cpu_max_c"] is None:
        blockers.append("standard CPU temperature is unavailable")
    elif float(temperatures["cpu_max_c"]) > CPU_TEMP_LIMIT_C:
        blockers.append(
            f"standard CPU temperature {temperatures['cpu_max_c']:.1f} C "
            f"exceeds {CPU_TEMP_LIMIT_C:.1f} C"
        )
    if temperatures["gpu_max_c"] is not None and \
            float(temperatures["gpu_max_c"]) > GPU_TEMP_LIMIT_C:
        blockers.append(
            f"standard GPU temperature {temperatures['gpu_max_c']:.1f} C "
            f"exceeds {GPU_TEMP_LIMIT_C:.1f} C"
        )
    if load_per_cpu > LOAD_PER_CPU_LIMIT:
        blockers.append(
            f"one-minute load per CPU {load_per_cpu:.3f} exceeds "
            f"{LOAD_PER_CPU_LIMIT:.3f}"
        )
    candidate_cpu = snapshot.get("candidate_cpu_temp_c")
    candidate_gpu = snapshot.get("candidate_gpu_temp_c")
    if isinstance(candidate_cpu, int) and candidate_cpu >= OEM_CPU_RUNTIME_ABORT_C:
        blockers.append(
            f"candidate OEM CPU temperature {candidate_cpu} C reaches the "
            f"{OEM_CPU_RUNTIME_ABORT_C} C emergency boundary"
        )
    if isinstance(candidate_gpu, int) and candidate_gpu >= OEM_GPU_RUNTIME_ABORT_C:
        blockers.append(
            f"candidate OEM GPU temperature {candidate_gpu} C reaches the "
            f"{OEM_GPU_RUNTIME_ABORT_C} C emergency boundary"
        )
    sync = legacy_sync_processes(proc_root)
    if sync:
        blockers.append(
            "physical-key profile synchronizer is running; stop it for an "
            "unambiguous EC validation"
        )

    return {
        "ready": not blockers,
        "blockers": blockers,
        "lease_state": lease_state,
        "ac_online": ac_online,
        "power_sources": power_sources,
        "load_average": list(load_average),
        "logical_cpu_count": cpu_count,
        "load_per_cpu": load_per_cpu,
        "temperature_limits_c": {
            "cpu": CPU_TEMP_LIMIT_C,
            "gpu": GPU_TEMP_LIMIT_C,
        },
        "standard_temperatures": temperatures,
        "candidate_oem_temperatures_c": {
            "cpu": snapshot.get("candidate_cpu_temp_c"),
            "gpu": snapshot.get("candidate_gpu_temp_c"),
        },
        "physical_key_sync_processes": sync,
    }


def input_key_validation_preflight(
    snapshot: dict[str, object],
    *,
    field: str,
    expected_current: bool,
    lease_state: str | None = None,
    proc_root: Path = Path("/proc"),
    hwmon_root: Path = Path("/sys/class/hwmon"),
    power_root: Path = Path("/sys/class/power_supply"),
    load_average: tuple[float, float, float] | None = None,
    cpu_count: int | None = None,
) -> dict[str, Any]:
    valid_fields = {
        "win_key_locked",
        "fn_key_enabled",
        "copilot_key_locked",
    }
    if field not in valid_fields:
        raise ValueError(f"unknown input key state field: {field}")

    result = fixed_mode_validation_preflight(
        snapshot,
        lease_state=lease_state,
        proc_root=proc_root,
        hwmon_root=hwmon_root,
        power_root=power_root,
        load_average=load_average,
        cpu_count=cpu_count,
    )
    blockers = list(result["blockers"])
    supported = int(snapshot.get("supported", 0))
    if not supported & SUPPORT_INPUT_KEY_STATE:
        blockers.append("kernel lacks named input key state read-back")
    if not supported & SUPPORT_INPUT_KEY_WRITE:
        blockers.append("kernel lacks named input key write transaction")
    if snapshot.get(field) is not expected_current:
        blockers.append(
            f"{field} is {snapshot.get(field)!r}, expected {expected_current!r}"
        )
    result.update({
        "ready": not blockers,
        "blockers": blockers,
        "field": field,
        "expected_current": expected_current,
        "current": snapshot.get(field),
    })
    return result


def custom_validation_preflight(
    snapshot: dict[str, object],
    profile: EncodedCustomProfile,
    *,
    expected_current_mode: str = "balanced",
    lease_state: str | None = None,
    proc_root: Path = Path("/proc"),
    hwmon_root: Path = Path("/sys/class/hwmon"),
    power_root: Path = Path("/sys/class/power_supply"),
    load_average: tuple[float, float, float] | None = None,
    cpu_count: int | None = None,
) -> dict[str, Any]:
    result = fixed_mode_validation_preflight(
        snapshot,
        lease_state=lease_state,
        proc_root=proc_root,
        hwmon_root=hwmon_root,
        power_root=power_root,
        load_average=load_average,
        cpu_count=cpu_count,
    )
    blockers = list(result["blockers"])
    supported = int(snapshot.get("supported", 0))
    required = {
        "Custom CPU controls": SUPPORT_CUSTOM_CPU,
        "Custom GPU EC controls": SUPPORT_CUSTOM_GPU_EC,
        "RAM fan-table transaction": SUPPORT_FAN_TABLE,
        "post-write full fan-table verification":
            SUPPORT_FULL_FAN_TABLE_VERIFY,
    }
    for name, flag in required.items():
        if not supported & flag:
            blockers.append(f"kernel lacks {name}")
    if snapshot.get("mode_name") != expected_current_mode:
        blockers.append(
            f"current OEM mode is {snapshot.get('mode_name')!r}; first Custom "
            f"validation requires {expected_current_mode!r}"
        )
    result.update({
        "ready": not blockers,
        "blockers": blockers,
        "expected_current_mode": expected_current_mode,
        "profile_contract": {
            "mode": "custom",
            "cpu_spl_w": profile.cpu_spl_w,
            "cpu_sppt_w": profile.cpu_sppt_w,
            "cpu_fppt_w": profile.cpu_fppt_w,
            "cpu_power_ec_semantics": (
                "write-verified command bytes; an all-zero group is an "
                "accepted firmware-consumed state"
            ),
            "cpu_power_effect_corroborated": False,
            "cpu_tcc_enabled": bool(profile.flags & FLAG_TCC_ENABLED),
            "cpu_tcc_c": profile.cpu_tcc_c,
            "gpu_ctgp_control_enabled": bool(
                profile.flags & FLAG_CTGP_CONTROL_ENABLED
            ),
            "gpu_ctgp_target_w": profile.gpu_ctgp_target_w,
            "gpu_dynamic_boost_enabled": bool(
                profile.flags & FLAG_DYNAMIC_BOOST_ENABLED
            ),
            "gpu_dynamic_boost_w": profile.gpu_dynamic_boost_w,
            "fan_respective": bool(profile.flags & FLAG_FAN_RESPECTIVE),
            "fan_switch_enabled": bool(
                profile.flags & FLAG_FAN_SWITCH_ENABLED
            ),
            "fan_switch_ms": profile.fan_switch_ms,
        },
    })
    return result


def _specialized_preflight(
    snapshot: dict[str, object],
    required: dict[str, int],
    *,
    lease_state: str | None = None,
    proc_root: Path = Path("/proc"),
    hwmon_root: Path = Path("/sys/class/hwmon"),
    power_root: Path = Path("/sys/class/power_supply"),
    load_average: tuple[float, float, float] | None = None,
    cpu_count: int | None = None,
) -> dict[str, Any]:
    result = fixed_mode_validation_preflight(
        snapshot,
        lease_state=lease_state,
        proc_root=proc_root,
        hwmon_root=hwmon_root,
        power_root=power_root,
        load_average=load_average,
        cpu_count=cpu_count,
    )
    blockers = list(result["blockers"])
    supported = int(snapshot.get("supported", 0))
    for name, flag in required.items():
        if not supported & flag:
            blockers.append(f"kernel lacks {name}")
    result.update({"ready": not blockers, "blockers": blockers})
    return result


def fan_boost_validation_preflight(
    snapshot: dict[str, object], **kwargs: Any
) -> dict[str, Any]:
    return _specialized_preflight(
        snapshot, {"Fan Boost transaction": SUPPORT_FAN_BOOST}, **kwargs
    )


def default_fan_validation_preflight(
    snapshot: dict[str, object], **kwargs: Any
) -> dict[str, Any]:
    return _specialized_preflight(
        snapshot,
        {
            "default-fan restore transaction": SUPPORT_FAN_DEFAULT_RESTORE,
            "RAM fan-table transaction": SUPPORT_FAN_TABLE,
            "post-write full fan-table verification":
                SUPPORT_FULL_FAN_TABLE_VERIFY,
        },
        **kwargs,
    )


def logo_validation_preflight(
    snapshot: dict[str, object], **kwargs: Any
) -> dict[str, Any]:
    return _specialized_preflight(
        snapshot, {"lid Logo transaction": SUPPORT_LID_LOGO}, **kwargs
    )


def fixed_mode_active_mismatches(
    target: str,
    before: dict[str, object],
    active: dict[str, object],
) -> dict[str, dict[str, object]]:
    expected = _stable_expected(before, {
        "mode_name": target,
        "fan_boost": before["fan_boost"],
        "custom_mode": 0,
        "ram_fan_active": 1,
        "fan_respective": 0,
        "fan_switch_enabled": 0,
        "fan_switch_ms": 0,
        "cpu_spl_w": 0,
        "cpu_sppt_w": 0,
        "cpu_fppt_w": 0,
        # Fixed OEM profiles submit only the target byte.  They do not call
        # SetGpuConfigurableTgpFunCtrlEnable, so bit 2 must remain unchanged.
        "gpu_ctgp_control_enabled": before["gpu_ctgp_control_enabled"],
        "gpu_ctgp_target_w": 65 if target == "office" else 115,
    })
    return {
        name: {"expected": value, "actual": active.get(name)}
        for name, value in expected.items()
        if active.get(name) != value
    }


def custom_active_mismatches(
    profile: EncodedCustomProfile,
    before: dict[str, object],
    active: dict[str, object],
) -> dict[str, dict[str, object]]:
    tcc_enabled = bool(profile.flags & FLAG_TCC_ENABLED)
    boost_enabled = bool(profile.flags & FLAG_DYNAMIC_BOOST_ENABLED)
    fan_switch_enabled = bool(profile.flags & FLAG_FAN_SWITCH_ENABLED)
    expected = _stable_expected(before, {
        "mode_name": "custom",
        "fan_boost": before["fan_boost"],
        "custom_mode": 1,
        "ram_fan_active": 1,
        "fan_respective": int(bool(profile.flags & FLAG_FAN_RESPECTIVE)),
        "fan_switch_enabled": int(fan_switch_enabled),
        "fan_switch_ms": profile.fan_switch_ms if fan_switch_enabled else 0,
        "cpu_spl_w": profile.cpu_spl_w,
        "cpu_sppt_w": profile.cpu_sppt_w,
        "cpu_fppt_w": profile.cpu_fppt_w,
        "cpu_tcc_enabled": int(tcc_enabled),
        "cpu_tcc_c": profile.cpu_tcc_c if tcc_enabled else 0,
        "gpu_ctgp_control_enabled": int(bool(
            profile.flags & FLAG_CTGP_CONTROL_ENABLED
        )),
        "gpu_ctgp_target_w": profile.gpu_ctgp_target_w,
        "gpu_dynamic_boost_control_enabled": 1,
        "gpu_dynamic_boost_enabled": int(boost_enabled),
        "gpu_dynamic_boost_w": profile.gpu_dynamic_boost_w
        if boost_enabled else 0,
    })
    mismatches = {
        name: {"expected": value, "actual": active.get(name)}
        for name, value in expected.items()
        if active.get(name) != value
    }
    # PMSF can leave one of its temperature presets in APTC with APTN clear.
    if not tcc_enabled and active.get("cpu_tcc_enabled") == 0 and active.get("cpu_tcc_c") in (87, 90, 95):
        mismatches.pop("cpu_tcc_c", None)
    if custom_cpu_power_command_state(profile, active) in (
        "visible",
        "consumed",
    ):
        for name in CPU_POWER_COMMAND_FIELDS:
            mismatches.pop(name, None)
    return mismatches


def custom_cpu_power_command_state(
    profile: EncodedCustomProfile,
    active: dict[str, object],
) -> str:
    """Classify the three EC power bytes without claiming CPU-side effect."""
    actual = tuple(active.get(name) for name in CPU_POWER_COMMAND_FIELDS)
    expected = (
        profile.cpu_spl_w,
        profile.cpu_sppt_w,
        profile.cpu_fppt_w,
    )
    if actual == expected:
        return "visible"
    if actual == (0, 0, 0):
        return "consumed"
    return "invalid"


def fan_boost_active_mismatches(
    enabled: bool,
    before: dict[str, object],
    active: dict[str, object],
) -> dict[str, dict[str, object]]:
    expected = _stable_expected(before, {
        "mode_name": before["mode_name"],
        "fan_boost": int(enabled),
        "custom_mode": before["custom_mode"],
    })
    expected["custom_command_raw"] = before["custom_command_raw"]
    return {
        name: {"expected": value, "actual": active.get(name)}
        for name, value in expected.items()
        if active.get(name) != value
    }


def default_fan_active_mismatches(
    before: dict[str, object],
    active: dict[str, object],
) -> dict[str, dict[str, object]]:
    expected = _stable_expected(before, {
        "mode_name": before["mode_name"],
        "fan_boost": before["fan_boost"],
        "custom_mode": before["custom_mode"],
        "ram_fan_active": 1,
        "fan_respective": 0,
    })
    return {
        name: {"expected": value, "actual": active.get(name)}
        for name, value in expected.items()
        if active.get(name) != value
    }


def logo_active_mismatches(
    expected: dict[str, object],
    before: dict[str, object],
    active: dict[str, object],
) -> dict[str, dict[str, object]]:
    contract = _stable_expected(before, {
        "mode_name": before["mode_name"],
        "fan_boost": before["fan_boost"],
        "custom_mode": before["custom_mode"],
        "logo_effectively_on": expected["enabled"],
        "logo_brightness": expected["brightness"] if expected["enabled"] else 0,
    })
    if expected["enabled"]:
        contract["logo_effect_name"] = expected["effect"]
        if expected["effect"] == "single":
            contract.update({
                "logo_red_raw": expected["red_raw"],
                "logo_green_raw": expected["green_raw"],
                "logo_blue_raw": expected["blue_raw"],
                "logo_breathing_color": 0,
            })
        elif expected["effect"] == "breathing":
            contract["logo_breathing_color"] = expected["breathing_color"]
        else:
            contract["logo_breathing_color"] = 0
    return {
        name: {"expected": value, "actual": active.get(name)}
        for name, value in contract.items()
        if active.get(name) != value
    }


def _runtime_environment_blockers(
    active: dict[str, object],
    *,
    hwmon_root: Path,
    power_root: Path,
) -> tuple[list[str], dict[str, Any]]:
    temperatures = _standard_temperatures(hwmon_root)
    blockers = []
    ac_online, power_sources = _supply_context(power_root)
    if ac_online is not True:
        blockers.append("AC mains went offline during the EC lease")
    cpu = temperatures["cpu_max_c"]
    gpu = temperatures["gpu_max_c"]
    if cpu is None:
        blockers.append("standard CPU temperature disappeared during the lease")
    elif float(cpu) >= CPU_RUNTIME_ABORT_C:
        blockers.append(
            f"standard CPU temperature {cpu:.1f} C reached the "
            f"{CPU_RUNTIME_ABORT_C:.1f} C abort boundary"
        )
    if gpu is not None and float(gpu) >= GPU_RUNTIME_ABORT_C:
        blockers.append(
            f"standard GPU temperature {gpu:.1f} C reached the "
            f"{GPU_RUNTIME_ABORT_C:.1f} C abort boundary"
        )
    candidate_cpu = active.get("candidate_cpu_temp_c")
    candidate_gpu = active.get("candidate_gpu_temp_c")
    if isinstance(candidate_cpu, int) and candidate_cpu >= OEM_CPU_RUNTIME_ABORT_C:
        blockers.append(
            f"candidate OEM CPU temperature {candidate_cpu} C reached the "
            f"{OEM_CPU_RUNTIME_ABORT_C} C emergency boundary"
        )
    if isinstance(candidate_gpu, int) and candidate_gpu >= OEM_GPU_RUNTIME_ABORT_C:
        blockers.append(
            f"candidate OEM GPU temperature {candidate_gpu} C reached the "
            f"{OEM_GPU_RUNTIME_ABORT_C} C emergency boundary"
        )
    return blockers, {
        "ac_online": ac_online,
        "power_sources": power_sources,
        "standard_temperatures": temperatures,
        "candidate_oem_temperatures_c": {
            "cpu": candidate_cpu,
            "gpu": candidate_gpu,
        },
    }


def fixed_mode_runtime_blockers(
    target: str,
    before: dict[str, object],
    active: dict[str, object],
    *,
    hwmon_root: Path = Path("/sys/class/hwmon"),
    power_root: Path = Path("/sys/class/power_supply"),
) -> tuple[list[str], dict[str, Any]]:
    mismatches = fixed_mode_active_mismatches(target, before, active)
    blockers = [
        "active fixed-mode state mismatch: " + str(mismatches)
    ] if mismatches else []
    environment_blockers, details = _runtime_environment_blockers(
        active, hwmon_root=hwmon_root, power_root=power_root
    )
    blockers.extend(environment_blockers)
    details["active_mismatches"] = mismatches
    return blockers, details


def custom_runtime_blockers(
    profile: EncodedCustomProfile,
    before: dict[str, object],
    active: dict[str, object],
    *,
    hwmon_root: Path = Path("/sys/class/hwmon"),
    power_root: Path = Path("/sys/class/power_supply"),
) -> tuple[list[str], dict[str, Any]]:
    mismatches = custom_active_mismatches(profile, before, active)
    blockers = [
        "active Custom state mismatch: " + str(mismatches)
    ] if mismatches else []
    environment_blockers, details = _runtime_environment_blockers(
        active, hwmon_root=hwmon_root, power_root=power_root
    )
    blockers.extend(environment_blockers)
    details["active_mismatches"] = mismatches
    details["cpu_power_command_state"] = custom_cpu_power_command_state(
        profile, active
    )
    details["cpu_power_effect_corroborated"] = False
    return blockers, details


def _specialized_runtime_blockers(
    mismatches: dict[str, dict[str, object]],
    label: str,
    active: dict[str, object],
    *,
    hwmon_root: Path,
    power_root: Path,
) -> tuple[list[str], dict[str, Any]]:
    blockers = [f"active {label} state mismatch: {mismatches}"] \
        if mismatches else []
    environment_blockers, details = _runtime_environment_blockers(
        active, hwmon_root=hwmon_root, power_root=power_root
    )
    blockers.extend(environment_blockers)
    details["active_mismatches"] = mismatches
    return blockers, details


def fan_boost_runtime_blockers(
    enabled: bool,
    before: dict[str, object],
    active: dict[str, object],
    *,
    hwmon_root: Path = Path("/sys/class/hwmon"),
    power_root: Path = Path("/sys/class/power_supply"),
) -> tuple[list[str], dict[str, Any]]:
    return _specialized_runtime_blockers(
        fan_boost_active_mismatches(enabled, before, active),
        "Fan Boost", active, hwmon_root=hwmon_root, power_root=power_root,
    )


def default_fan_runtime_blockers(
    before: dict[str, object],
    active: dict[str, object],
    *,
    hwmon_root: Path = Path("/sys/class/hwmon"),
    power_root: Path = Path("/sys/class/power_supply"),
) -> tuple[list[str], dict[str, Any]]:
    return _specialized_runtime_blockers(
        default_fan_active_mismatches(before, active),
        "default-fan restore", active,
        hwmon_root=hwmon_root, power_root=power_root,
    )


def logo_runtime_blockers(
    expected: dict[str, object],
    before: dict[str, object],
    active: dict[str, object],
    *,
    hwmon_root: Path = Path("/sys/class/hwmon"),
    power_root: Path = Path("/sys/class/power_supply"),
) -> tuple[list[str], dict[str, Any]]:
    return _specialized_runtime_blockers(
        logo_active_mismatches(expected, before, active),
        "lid Logo", active, hwmon_root=hwmon_root, power_root=power_root,
    )


def input_key_runtime_blockers(
    field: str,
    target: bool,
    before: dict[str, object],
    active: dict[str, object],
    *,
    hwmon_root: Path = Path("/sys/class/hwmon"),
    power_root: Path = Path("/sys/class/power_supply"),
) -> tuple[list[str], dict[str, Any]]:
    expected = _stable_expected(before, {field: target})
    mismatches = {
        name: {"expected": value, "actual": active.get(name)}
        for name, value in expected.items()
        if active.get(name) != value
    }
    blockers, details = _specialized_runtime_blockers(
        mismatches,
        "input key",
        active,
        hwmon_root=hwmon_root,
        power_root=power_root,
    )
    details.update({
        "field": field,
        "target": target,
    })
    return blockers, details
