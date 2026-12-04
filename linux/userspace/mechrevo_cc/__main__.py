"""CLI entry point."""

from __future__ import annotations

import argparse
import errno
import json
import os
import signal
import shutil
import sys
import threading
import time
from pathlib import Path

from .backend import (
    Backend,
    DEVICE_PATH,
    INPUT_COPILOT_KEY_LOCKED,
    INPUT_FN_KEY_ENABLED,
    INPUT_WIN_KEY_LOCKED,
    SUPPORT_EXPLICIT_LEASE_END,
    SUPPORT_IGPU_ECO_READ,
    SUPPORT_IGPU_ECO_WRITE,
    SUPPORT_UNSAFE_WRITES,
    lease_restore_view,
    snapshot_dict,
    igpu_eco_state_dict,
)
from .firmware import (
    FirmwareStateError,
    MUX_ACKNOWLEDGEMENT,
    MUX_WRITE_BACKEND_BLOCKER,
    MUX_WRITE_BACKEND_ENABLED,
    mux_firmware_plan,
    mux_preflight,
    oem_magic_inode_flags_status,
    oem_magic_status,
    verify_mux_post_reboot,
    write_mux_firmware,
    OEM_MAGIC_PATH,
)
from .display_color import display_color_plan, display_color_preflight
from .display_color_session import (
    DisplayColorTransactionError,
    recover_display_color_session,
    validate_display_color_profile,
)
from .igpu_eco import (
    IGPU_ECO_TEST_PARAM,
    IgpuEcoPlanError,
    collect_igpu_eco_preflight,
    igpu_eco_transition_corroboration,
    igpu_eco_plan,
)
from .hardware_lease import (
    HardwareTransactionError,
    LeaseCoordinator,
    run_hardware_lease,
    signal_cancellation,
)
from .nvidia_oc import (
    CORE_ATTRIBUTE,
    MEMORY_ATTRIBUTE,
    NvidiaOcError,
    NvidiaSettingsBackend,
    nvidia_oc_plan,
    nvidia_validation_preflight,
    turbo_gpu_oc_plan,
)
from .profile import (
    DEFAULT_FAN_EVIDENCE,
    DEFAULT_FAN_MODE_TABLE,
    FIXED_PROFILE_EVIDENCE,
    LOGO_BREATHING_COLORS,
    LOGO_EFFECT_VALUES,
    MODE_VALUES,
    ProfileError,
    custom_wire_plan,
    default_fan_wire_plan,
    fan_boost_wire_plan,
    fixed_profile_ec_wire_plan,
    lid_logo_wire_plan,
    load_profile,
    logo_color_raw,
    validate_profile,
)
from .validation_profiles import (
    load_validation_variant,
    validation_variant_names,
)
from .software_profile import (
    SoftwareProfileBackend,
    SoftwareProfileError,
    run_software_profile_lease,
    software_profile_plan,
)
from .status import LEASE_STATE_PATH, collect_status, drm_topology, machine_status
from .mux_host import scan_gpu_users
from .validation import (
    custom_runtime_blockers,
    custom_validation_preflight,
    default_fan_runtime_blockers,
    default_fan_validation_preflight,
    fan_boost_runtime_blockers,
    fan_boost_validation_preflight,
    fixed_mode_runtime_blockers,
    fixed_mode_validation_preflight,
    input_key_runtime_blockers,
    input_key_validation_preflight,
    logo_runtime_blockers,
    logo_validation_preflight,
)

ACKNOWLEDGEMENT = "I_ACCEPT_EXPERIMENTAL_HARDWARE_WRITES"
IGPU_ECO_TEST_ACKNOWLEDGEMENT = "I_ACCEPT_ONE_IGPU_ECO_OFF_RESTORE_TEST"
SOFTWARE_ACKNOWLEDGEMENT = "I_ACCEPT_TEMPORARY_SOFTWARE_PROFILE"
CUSTOM_MONITOR_INTERVAL_SECONDS = 0.2

INPUT_KEY_TARGETS = {
    "win-lock": {
        "selector": INPUT_WIN_KEY_LOCKED,
        "field": "win_key_locked",
        "semantics": "locked",
        "evidence": "0x767 bit0 pulse; authoritative 0x768 bit0 read-back",
    },
    "fn-enable": {
        "selector": INPUT_FN_KEY_ENABLED,
        "field": "fn_key_enabled",
        "semantics": "f1-f12-direct",
        "evidence": "masked 0x74e bit4 update and same-bit read-back",
    },
    "copilot-lock": {
        "selector": INPUT_COPILOT_KEY_LOCKED,
        "field": "copilot_key_locked",
        "semantics": "locked",
        "evidence": "masked 0x728 bit2 update and same-bit read-back",
    },
}

CUSTOM_OBSERVATION_FIELDS = (
    "mode_name",
    "custom_mode",
    "custom_command_raw",
    "custom_status_raw",
    "custom_mode_ec_raw",
    "ram_fan_active",
    "fan_respective",
    "fan_switch_enabled",
    "fan_switch_ms",
    "cpu_spl_w",
    "cpu_sppt_w",
    "cpu_fppt_w",
    "adapter_id",
    "dxdb",
    "cpu_tcc_enabled",
    "cpu_tcc_c",
    "gpu_ctgp_control_enabled",
    "gpu_ctgp_target_w",
    "gpu_dynamic_boost_control_enabled",
    "gpu_dynamic_boost_enabled",
    "gpu_dynamic_boost_w",
    "candidate_cpu_temp_c",
    "candidate_gpu_temp_c",
    "candidate_fan1_rpm",
    "candidate_fan2_rpm",
)


def _json(value: object) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True))


def _profile_summary(path: str) -> tuple[object, list[dict[str, object]]]:
    profile = validate_profile(load_profile(path))
    plan = [
        {
            "index": index,
            "offset": f"0x{write.offset:03x}",
            "operation": write.operation,
            "mask": f"0x{write.mask:02x}" if write.mask is not None else None,
            "value": f"0x{write.value:02x}" if write.value is not None else None,
            "field": write.field,
        }
        for index, write in enumerate(custom_wire_plan(profile), start=1)
    ]
    return profile, plan


def _wire_plan(writes: object) -> list[dict[str, object]]:
    return [
        {
            "index": index,
            "offset": f"0x{write.offset:03x}",
            "operation": write.operation,
            "mask": f"0x{write.mask:02x}" if write.mask is not None else None,
            "value": f"0x{write.value:02x}" if write.value is not None else None,
            "field": write.field,
        }
        for index, write in enumerate(writes, start=1)
    ]


def _custom_observation(snapshot: dict[str, object]) -> dict[str, object]:
    return {name: snapshot.get(name) for name in CUSTOM_OBSERVATION_FIELDS}


def command_status(arguments: argparse.Namespace) -> int:
    _json(collect_status(probe_nvidia=arguments.probe_nvidia))
    return 0


def command_battery_diagnostics(_arguments: argparse.Namespace) -> int:
    from .battery import collect_battery_diagnostics
    result = collect_battery_diagnostics()
    _json(result)
    return 0 if result["ec"]["available"] else 2


def command_plan_display_color_profile(arguments: argparse.Namespace) -> int:
    _json(display_color_plan(arguments.profile))
    return 0


def command_preflight_display_color_profile(arguments: argparse.Namespace) -> int:
    result = display_color_preflight(arguments.profile)
    _json(result)
    return 0 if result["ready"] else 2


def _display_color_progress(message: str) -> None:
    print(f"[内屏色彩] {message}", file=sys.stderr, flush=True)


def command_validate_display_color_profile(arguments: argparse.Namespace) -> int:
    try:
        result = validate_display_color_profile(
            arguments.profile,
            settle_seconds=arguments.settle_seconds,
            lifecycle_hold_seconds=arguments.lifecycle_hold_seconds,
            event_sink=_display_color_progress,
        )
    except DisplayColorTransactionError as error:
        result = error.result or {
            "profile": arguments.profile,
            "validated": False,
            "error": str(error),
            "persistent_apply_exposed": False,
        }
        _json(result)
        return 2
    _json(result)
    return 0


def command_recover_display_color_profile(
    arguments: argparse.Namespace,
) -> int:
    try:
        result = recover_display_color_session(
            settle_seconds=arguments.settle_seconds,
            event_sink=_display_color_progress,
        )
    except DisplayColorTransactionError as error:
        _json(error.result or {
            "restored": False,
            "error": str(error),
            "persistent_apply_exposed": False,
        })
        return 2
    _json(result)
    return 0 if result["restored"] else 2


def command_plan(arguments: argparse.Namespace) -> int:
    profile, plan = _profile_summary(arguments.profile)
    _json({
        "profile": str(Path(arguments.profile).resolve()),
        "validated": True,
        "encoded": profile.__dict__,
        "write_count": len(plan),
        "writes": plan,
        "notice": "dry-run only; no ACPI/EC/NVIDIA write was executed",
    })
    return 0


def _validation_variant_summary(
    name: str,
) -> tuple[object, dict[str, object], list[dict[str, object]]]:
    _raw, profile, metadata = load_validation_variant(name)
    return profile, metadata, _wire_plan(custom_wire_plan(profile))


def command_plan_custom_validation_variant(arguments: argparse.Namespace) -> int:
    profile, metadata, plan = _validation_variant_summary(arguments.variant)
    _json({
        "variant": arguments.variant,
        "description": metadata["description"],
        "control_category": metadata["control_category"],
        "probe_kind": metadata["probe_kind"],
        "changes": metadata["changes"],
        "evidence": metadata["evidence"],
        "encoded": profile.__dict__,
        "write_count": len(plan),
        "writes": plan,
        "notice": "dry-run only; no ACPI/EC/NVIDIA write was executed",
    })
    return 0


def command_plan_mode(arguments: argparse.Namespace) -> int:
    plan = _wire_plan(fixed_profile_ec_wire_plan(arguments.mode))
    _json({
        "mode": arguments.mode,
        "scope": "verified EC portion of the OEM fixed-profile transaction",
        "evidence": FIXED_PROFILE_EVIDENCE,
        "write_count": len(plan),
        "writes": plan,
        "excluded": [
            "NVIDIA GPU temperature target (Linux write endpoint unavailable)",
            "Turbo independent 0/150 MHz NVIDIA OC switch",
            "software Dynamic Boost writes (OEM fixed modes skip this helper)",
        ],
        "ctgp_semantics": (
            "the fixed-profile path writes only the target byte; it preserves "
            "the pre-existing cTGP function-control bit"
        ),
        "notice": "dry-run only; no ACPI/EC/NVIDIA write was executed",
    })
    return 0


def command_preflight_mode_validation(arguments: argparse.Namespace) -> int:
    if not machine_status()["exact_match"]:
        _json({
            "ready": False,
            "blockers": ["exact DMI/BIOS match failed"],
            "target_mode": arguments.mode,
        })
        return 2
    if not Path(DEVICE_PATH).exists():
        _json({
            "ready": False,
            "blockers": [f"{DEVICE_PATH} is unavailable"],
            "target_mode": arguments.mode,
        })
        return 2
    with Backend() as backend:
        snapshot = snapshot_dict(backend.snapshot())
    try:
        lease_state = LEASE_STATE_PATH.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        lease_state = None
    result = fixed_mode_validation_preflight(snapshot, lease_state=lease_state)
    result.update({
        "target_mode": arguments.mode,
        "current_mode": snapshot["mode_name"],
        "snapshot": snapshot,
        "lease_state": lease_state,
        "next_step": (
            "load the module with the write gate and run validate-mode"
            if result["ready"] else
            "resolve every blocker before any EC write"
        ),
        "notice": "read-only preflight; no EC write was executed",
    })
    _json(result)
    return 0 if result["ready"] else 2


def command_preflight_custom_validation(arguments: argparse.Namespace) -> int:
    profile, plan = _profile_summary(arguments.profile)
    if not machine_status()["exact_match"]:
        _json({
            "ready": False,
            "blockers": ["exact DMI/BIOS match failed"],
            "profile": str(Path(arguments.profile).resolve()),
        })
        return 2
    if not Path(DEVICE_PATH).exists():
        _json({
            "ready": False,
            "blockers": [f"{DEVICE_PATH} is unavailable"],
            "profile": str(Path(arguments.profile).resolve()),
        })
        return 2
    with Backend() as backend:
        snapshot = snapshot_dict(backend.snapshot())
    try:
        lease_state = LEASE_STATE_PATH.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        lease_state = None
    result = custom_validation_preflight(
        snapshot, profile, lease_state=lease_state
    )
    result.update({
        "profile": str(Path(arguments.profile).resolve()),
        "write_count": len(plan),
        "current_mode": snapshot["mode_name"],
        "snapshot": snapshot,
        "next_step": (
            "obtain separate approval and run validate-custom"
            if result["ready"] else
            "resolve every blocker before any EC write"
        ),
        "notice": "read-only preflight; no EC write was executed",
    })
    _json(result)
    return 0 if result["ready"] else 2


def command_preflight_custom_validation_variant(
    arguments: argparse.Namespace,
) -> int:
    _raw, profile, metadata = load_validation_variant(arguments.variant)
    if not machine_status()["exact_match"]:
        _json({
            "ready": False,
            "blockers": ["exact DMI/BIOS match failed"],
            "variant": arguments.variant,
        })
        return 2
    if not Path(DEVICE_PATH).exists():
        _json({
            "ready": False,
            "blockers": [f"{DEVICE_PATH} is unavailable"],
            "variant": arguments.variant,
        })
        return 2
    with Backend() as backend:
        snapshot = snapshot_dict(backend.snapshot())
    result = custom_validation_preflight(
        snapshot, profile, lease_state=_lease_state()
    )
    result.update({
        "variant": arguments.variant,
        "description": metadata["description"],
        "control_category": metadata["control_category"],
        "probe_kind": metadata["probe_kind"],
        "changes": metadata["changes"],
        "write_count": len(custom_wire_plan(profile)),
        "current_mode": snapshot["mode_name"],
        "snapshot": snapshot,
        "next_step": (
            "obtain separate approval and run validate-custom-variant"
            if result["ready"] else
            "resolve every blocker before any EC write"
        ),
        "notice": "read-only preflight; no EC write was executed",
    })
    _json(result)
    return 0 if result["ready"] else 2


def _platform_preflight(
    arguments: argparse.Namespace,
    builder: object,
    *,
    operation: str,
    extra: dict[str, object] | None = None,
) -> int:
    if not machine_status()["exact_match"]:
        _json({
            "ready": False,
            "blockers": ["exact DMI/BIOS match failed"],
            "operation": operation,
        })
        return 2
    if not Path(DEVICE_PATH).exists():
        _json({
            "ready": False,
            "blockers": [f"{DEVICE_PATH} is unavailable"],
            "operation": operation,
        })
        return 2
    with Backend() as backend:
        snapshot = snapshot_dict(backend.snapshot())
    try:
        lease_state = LEASE_STATE_PATH.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        lease_state = None
    result = builder(snapshot, lease_state=lease_state)
    result.update({
        "operation": operation,
        "snapshot": snapshot,
        "lease_state": lease_state,
        "next_step": (
            f"obtain separate approval for one guarded {operation} validation"
            if result["ready"] else
            "resolve every blocker before any EC write"
        ),
        "notice": "read-only preflight; no EC write was executed",
    })
    if extra:
        result.update(extra)
    _json(result)
    return 0 if result["ready"] else 2


def command_preflight_fan_boost_validation(arguments: argparse.Namespace) -> int:
    return _platform_preflight(
        arguments,
        fan_boost_validation_preflight,
        operation=f"Fan Boost {arguments.state}",
        extra={"target_enabled": arguments.state == "on"},
    )


def command_preflight_default_fan_validation(
    arguments: argparse.Namespace,
) -> int:
    return _platform_preflight(
        arguments,
        default_fan_validation_preflight,
        operation="restore OEM default fan table",
    )


def command_preflight_logo_validation(arguments: argparse.Namespace) -> int:
    request = _logo_arguments(arguments)
    return _platform_preflight(
        arguments,
        logo_validation_preflight,
        operation=f"lid Logo {arguments.state}",
        extra={"request": {
            key: value for key, value in request.items() if key != "plan"
        }},
    )


def _input_key_target(arguments: argparse.Namespace) -> tuple[dict[str, object], bool]:
    return INPUT_KEY_TARGETS[arguments.target], arguments.state == "on"


def command_plan_input_key(arguments: argparse.Namespace) -> int:
    target, value = _input_key_target(arguments)
    _json({
        "target": arguments.target,
        "field": target["field"],
        "value": value,
        "value_semantics": target["semantics"],
        "named_transaction": target["evidence"],
        "rollback": "kernel lease restores the named pre-write state",
        "raw_ec_interface": False,
        "notice": "dry-run only; no ACPI/EC write was executed",
    })
    return 0


def command_preflight_input_key(arguments: argparse.Namespace) -> int:
    target, value = _input_key_target(arguments)
    field = str(target["field"])
    return _platform_preflight(
        arguments,
        lambda snapshot, lease_state: input_key_validation_preflight(
            snapshot,
            field=field,
            expected_current=not value,
            lease_state=lease_state,
        ),
        operation=f"input key {arguments.target} {arguments.state}",
        extra={
            "field": field,
            "target_value": value,
            "value_semantics": target["semantics"],
        },
    )


def command_preflight_nvidia_validation(_arguments: argparse.Namespace) -> int:
    if not machine_status()["exact_match"]:
        _json({
            "ready": False,
            "blockers": ["exact DMI/BIOS match failed"],
            "notice": "read-only preflight; no NVIDIA assignment was executed",
        })
        return 2
    result = nvidia_validation_preflight()
    _json(result)
    return 0 if result["ready"] else 2


def command_validate_mode(arguments: argparse.Namespace) -> int:
    if not _write_preflight(arguments):
        return 2
    with Backend() as backend:
        snapshot = snapshot_dict(backend.snapshot())
    try:
        lease_state = LEASE_STATE_PATH.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        lease_state = None
    preflight = fixed_mode_validation_preflight(
        snapshot, lease_state=lease_state
    )
    _json({
        "event": "fixed-mode-validation-preflight",
        "target_mode": arguments.mode,
        "lease_state": lease_state,
        **preflight,
    })
    if not preflight["ready"]:
        print(
            "refusing fixed-mode validation: resolve every preflight blocker",
            file=sys.stderr,
        )
        return 2
    plan = fixed_profile_ec_wire_plan(arguments.mode)

    def monitor(before: dict[str, object], active: dict[str, object]) \
            -> dict[str, object]:
        blockers, details = fixed_mode_runtime_blockers(
            arguments.mode, before, active
        )
        return {"blockers": blockers, "details": details}

    return _run_lease(
        arguments,
        {
            "operation": "fixed-profile-ec-validation",
            "mode": arguments.mode,
            "write_count": len(plan),
            "excluded": "NVIDIA temperature target and independent Turbo OC",
        },
        lambda backend, _before: backend.set_fixed_profile_ec(
            MODE_VALUES[arguments.mode]
        ),
        monitor,
        lambda before: fixed_mode_validation_preflight(
            before, lease_state=_lease_state()
        ),
    )


def command_validate_custom(arguments: argparse.Namespace) -> int:
    if not _write_preflight(arguments):
        return 2
    profile, plan = _profile_summary(arguments.profile)
    with Backend() as backend:
        snapshot = snapshot_dict(backend.snapshot())
    try:
        lease_state = LEASE_STATE_PATH.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        lease_state = None
    preflight = custom_validation_preflight(
        snapshot, profile, lease_state=lease_state
    )
    _json({
        "event": "custom-validation-preflight",
        "profile": str(Path(arguments.profile).resolve()),
        "lease_state": lease_state,
        **preflight,
    })
    if not preflight["ready"]:
        print(
            "refusing Custom validation: resolve every preflight blocker",
            file=sys.stderr,
        )
        return 2

    def monitor(before: dict[str, object], active: dict[str, object]) \
            -> dict[str, object]:
        blockers, details = custom_runtime_blockers(
            profile, before, active
        )
        return {
            "blockers": blockers,
            "details": details,
            "observation": _custom_observation(active),
        }

    return _run_lease(
        arguments,
        {
            "operation": "custom-profile-validation",
            "profile": str(Path(arguments.profile).resolve()),
            "write_count": len(plan),
            "excluded": (
                "NVIDIA clock offsets, NVIDIA target temperature, Whisper "
                "Mode and unsupported CPU/memory overclocking"
            ),
        },
        lambda backend, _before: backend.set_custom_profile(profile),
        monitor,
        lambda before: custom_validation_preflight(
            before, profile, lease_state=_lease_state()
        ),
        monitor_interval_seconds=CUSTOM_MONITOR_INTERVAL_SECONDS,
    )


def command_validate_custom_variant(arguments: argparse.Namespace) -> int:
    if not _write_preflight(arguments):
        return 2
    _raw, profile, metadata = load_validation_variant(arguments.variant)
    with Backend() as backend:
        snapshot = snapshot_dict(backend.snapshot())
    preflight = custom_validation_preflight(
        snapshot, profile, lease_state=_lease_state()
    )
    _json({
        "event": "custom-variant-validation-preflight",
        "variant": arguments.variant,
        "description": metadata["description"],
        "control_category": metadata["control_category"],
        "probe_kind": metadata["probe_kind"],
        "changes": metadata["changes"],
        **preflight,
    })
    if not preflight["ready"]:
        print(
            "refusing Custom variant validation: resolve every preflight blocker",
            file=sys.stderr,
        )
        return 2

    def monitor(before: dict[str, object], active: dict[str, object]) \
            -> dict[str, object]:
        blockers, details = custom_runtime_blockers(
            profile, before, active
        )
        return {
            "blockers": blockers,
            "details": details,
            "observation": _custom_observation(active),
        }

    return _run_lease(
        arguments,
        {
            "operation": "custom-profile-variant-validation",
            "variant": arguments.variant,
            "description": metadata["description"],
            "control_category": metadata["control_category"],
            "probe_kind": metadata["probe_kind"],
            "changes": metadata["changes"],
            "write_count": len(custom_wire_plan(profile)),
            "excluded": (
                "NVIDIA clock offsets, NVIDIA target temperature, "
                "SuperPerformance, Whisper Mode and unsupported CPU/memory "
                "overclocking"
            ),
        },
        lambda backend, _before: backend.set_custom_profile(profile),
        monitor,
        lambda before: custom_validation_preflight(
            before, profile, lease_state=_lease_state()
        ),
        monitor_interval_seconds=CUSTOM_MONITOR_INTERVAL_SECONDS,
    )


def command_plan_mux(arguments: argparse.Namespace) -> int:
    try:
        raw = OEM_MAGIC_PATH.read_bytes()
    except OSError as error:
        raise FirmwareStateError(
            f"cannot read {OEM_MAGIC_PATH}: {error.strerror or error}"
        ) from error
    _json(mux_firmware_plan(arguments.target, raw))
    return 0


def _mux_host_state() -> dict[str, object]:
    connectors: list[str] = []
    for entry in sorted(Path("/sys/class/drm").glob("*-*")):
        try:
            status = (entry / "status").read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if status == "connected":
            connectors.append(entry.name)
    users, scan_errors = scan_gpu_users()
    sessions = _graphical_sessions(scan_errors)
    ac_online = _current_power_source() == "ac"
    return {
        "drm_users": users,
        "graphical_sessions": sessions,
        "host_scan_complete": not scan_errors,
        "host_scan_errors": scan_errors,
        "connected_connectors": connectors,
        "ac_online": ac_online,
        "reboot_available": shutil.which("systemctl") is not None,
    }


def _graphical_sessions(scan_errors: list[str] | None = None) -> list[dict[str, object]]:
    sessions = []
    try:
        paths = sorted(Path("/run/systemd/sessions").iterdir())
    except OSError as error:
        if scan_errors is not None:
            scan_errors.append(f"cannot enumerate login sessions: {error}")
        return sessions
    for path in paths:
        if path.name.endswith(".ref"):
            continue
        try:
            fields = dict(
                line.split("=", 1)
                for line in path.read_text(encoding="utf-8").splitlines()
                if "=" in line
            )
        except (OSError, UnicodeError, ValueError) as error:
            if isinstance(error, OSError) and error.errno in (errno.ENOENT, errno.ESRCH):
                continue
            if scan_errors is not None and len(scan_errors) < 32:
                scan_errors.append(f"cannot inspect login session {path.name}: {error}")
            continue
        session_type = fields.get("TYPE", "").lower()
        if session_type not in ("wayland", "x11", "mir"):
            continue
        if fields.get("STATE") not in ("active", "online"):
            continue
        sessions.append({
            "id": path.name,
            "uid": int(fields["UID"]) if fields.get("UID", "").isdigit() else None,
            "user": fields.get("USER"),
            "type": session_type,
            "state": fields.get("STATE"),
            "active": fields.get("ACTIVE") == "1",
            "service": fields.get("SERVICE"),
            "tty": fields.get("TTY"),
        })
    return sessions


def command_preflight_mux(arguments: argparse.Namespace) -> int:
    raw = OEM_MAGIC_PATH.read_bytes()
    host = _mux_host_state()
    inode_flags = oem_magic_inode_flags_status()
    result = mux_preflight(
        arguments.target,
        raw,
        machine_exact_match=bool(machine_status()["exact_match"]),
        euid=os.geteuid(),
        inode_flags=(
            int(inode_flags["flags"])
            if inode_flags.get("available") else None
        ),
        **host,
    )
    result["firmware"] = oem_magic_status()
    result["firmware_inode_flags"] = inode_flags
    _json(result)
    return 0 if result["ready"] else 2


def command_apply_mux(arguments: argparse.Namespace) -> int:
    if not MUX_WRITE_BACKEND_ENABLED:
        print(
            f"refusing MUX EFI write: {MUX_WRITE_BACKEND_BLOCKER}",
            file=sys.stderr,
        )
        return 2
    if arguments.acknowledge != MUX_ACKNOWLEDGEMENT:
        print(
            f"refusing MUX EFI write: pass --acknowledge {MUX_ACKNOWLEDGEMENT}",
            file=sys.stderr,
        )
        return 2
    if os.geteuid() != 0:
        print("refusing MUX EFI write: run through pkexec", file=sys.stderr)
        return 2
    raw = OEM_MAGIC_PATH.read_bytes()
    host = _mux_host_state()
    inode_flags = oem_magic_inode_flags_status()
    preflight = mux_preflight(
        arguments.target,
        raw,
        machine_exact_match=bool(machine_status()["exact_match"]),
        euid=os.geteuid(),
        inode_flags=(
            int(inode_flags["flags"])
            if inode_flags.get("available") else None
        ),
        **host,
    )
    preflight["firmware_inode_flags"] = inode_flags
    _json({"event": "mux-preflight", **preflight})
    if not preflight["ready"]:
        print("refusing MUX EFI write: resolve every preflight blocker", file=sys.stderr)
        return 2
    before_sha256 = oem_magic_status().get("sha256")
    if not isinstance(before_sha256, str):
        raise FirmwareStateError("cannot obtain the current OEM EFI SHA-256")
    result = write_mux_firmware(
        arguments.target,
        expected_input_sha256=before_sha256,
    )
    _json({
        "event": "mux-efi-write-complete",
        **result,
        "reboot_required": True,
        "notice": "EFI image verified; reboot must be requested separately",
    })
    return 0


def command_verify_mux(arguments: argparse.Namespace) -> int:
    raw = OEM_MAGIC_PATH.read_bytes()
    result = verify_mux_post_reboot(
        arguments.target,
        raw,
        drm_topology(),
        machine_exact_match=bool(machine_status()["exact_match"]),
    )
    _json(result)
    return 0 if result["status"] == "PASS" else 2


def _current_power_source() -> str | None:
    online = []
    for supply in sorted(Path("/sys/class/power_supply").glob("*")):
        try:
            supply_type = (supply / "type").read_text(encoding="utf-8").strip()
            value = (supply / "online").read_text(encoding="utf-8").strip()
        except (OSError, UnicodeError):
            continue
        if supply_type in ("Mains", "USB", "USB_C"):
            online.append(value == "1")
    return "ac" if any(online) else "dc" if online else None


def command_plan_igpu_eco(arguments: argparse.Namespace) -> int:
    power_source = (
        _current_power_source()
        if arguments.power_source == "current" else arguments.power_source
    )
    mux_mode = None
    try:
        raw = OEM_MAGIC_PATH.read_bytes()
        mux_mode = mux_firmware_plan("hybrid", raw)["current"]
    except (OSError, FirmwareStateError):
        pass
    plan = igpu_eco_plan(
        arguments.target,
        power_source=power_source,
        mux_mode=mux_mode,
    )
    plan["preflight"] = _igpu_test_preflight(plan, mux_mode)
    _json(plan)
    return 0


def _igpu_mux_mode() -> tuple[str | None, dict[str, object] | None]:
    """Return the verified firmware MUX mode and its decoded status."""
    try:
        raw = OEM_MAGIC_PATH.read_bytes()
        status = oem_magic_status()
        return str(mux_firmware_plan("hybrid", raw)["current"]), status
    except (OSError, FirmwareStateError):
        return None, None


def _igpu_kernel_state() -> tuple[bool, dict[str, object] | None, str | None]:
    """Read the backend gates without opening it writable."""
    if not Path(DEVICE_PATH).exists():
        return False, None, f"{DEVICE_PATH} is unavailable"
    try:
        with Backend() as backend:
            snapshot = snapshot_dict(backend.snapshot())
            eco = igpu_eco_state_dict(backend.igpu_eco_state())
    except (OSError, RuntimeError) as error:
        return False, None, str(error)
    support = int(snapshot.get("supported", 0))
    lease_state = _lease_state()
    dedicated_test = IGPU_ECO_TEST_PARAM.is_file()
    ready = bool(
        dedicated_test and not snapshot.get("writes_enabled") and
        support & SUPPORT_IGPU_ECO_READ and
        support & SUPPORT_IGPU_ECO_WRITE and
        snapshot.get("project_id") == 26 and
        eco.get("supported") and
        eco.get("dgpu_power_state") == "on" and lease_state == "idle"
    )
    reason = (
        None if ready else
        "kernel does not provide the dedicated iGPU Eco test gate" if not dedicated_test else
        "kernel lease is not confirmed idle" if lease_state != "idle" else
        "kernel Eco test gate, platform support, or dGPU-on baseline is not ready"
    )
    return ready, {"snapshot": snapshot, "igpu_eco": eco, "lease_state": lease_state,
                   "dedicated_test_available": dedicated_test}, reason


def _igpu_resolved_plan(arguments: argparse.Namespace) -> tuple[dict[str, object], str | None]:
    power_source = (
        _current_power_source()
        if arguments.power_source == "current" else arguments.power_source
    )
    mux_mode, _firmware = _igpu_mux_mode()
    plan = igpu_eco_plan(
        arguments.target,
        power_source=power_source,
        mux_mode=mux_mode,
    )
    return plan, mux_mode


def _igpu_power_source_check(plan: dict[str, object]) -> dict[str, object]:
    expected = plan.get("power_source")
    actual = _current_power_source()
    blockers = []
    if expected not in ("ac", "dc"):
        blockers.append("AC/DC power source is not confirmed")
    elif actual != expected:
        blockers.append(
            f"power source changed from requested {expected!r} to {actual!r}"
        )
    return {"expected": expected, "actual": actual, "blockers": blockers}


def _igpu_test_preflight(plan: dict[str, object], mux_mode: str | None) -> dict[str, object]:
    power_check = _igpu_power_source_check(plan)
    kernel_ready, kernel_state, kernel_reason = _igpu_kernel_state()
    preflight = collect_igpu_eco_preflight(
        str(plan["resolved_target"]),
        mux_mode=mux_mode,
        machine_exact_match=bool(machine_status()["exact_match"]),
        kernel_write_ready=kernel_ready,
        kernel_state=kernel_state,
    )
    if kernel_reason and kernel_reason not in preflight["blockers"]:
        preflight["blockers"].append(kernel_reason)
    preflight["power_source"] = power_check
    preflight["blockers"].extend(power_check["blockers"])
    session_errors: list[str] = []
    sessions = _graphical_sessions(session_errors)
    preflight["graphical_sessions"] = sessions
    preflight["graphical_session_scan_errors"] = session_errors
    if sessions:
        preflight["blockers"].append("graphical login sessions are still open")
    if session_errors:
        preflight["blockers"].append("graphical login session inspection is incomplete")
    if plan["resolved_target"] != "on":
        preflight["blockers"].append("only the dGPU-off then restore test is available")
    preflight["userspace_quiescence_passed"] &= not (sessions or session_errors)
    preflight["apply_ready"] = not preflight["blockers"]
    return preflight


def command_preflight_igpu_eco(arguments: argparse.Namespace) -> int:
    plan, mux_mode = _igpu_resolved_plan(arguments)
    preflight = _igpu_test_preflight(plan, mux_mode)
    _json({
        "event": "igpu-eco-preflight",
        "plan": plan,
        **preflight,
        "notice": "read-only iGPU Eco preflight; no power transition was executed",
    })
    return 0 if preflight["apply_ready"] else 2


def command_apply_igpu_eco(arguments: argparse.Namespace) -> int:
    if arguments.acknowledge != IGPU_ECO_TEST_ACKNOWLEDGEMENT:
        print(f"refusing iGPU Eco test: pass --acknowledge {IGPU_ECO_TEST_ACKNOWLEDGEMENT}",
              file=sys.stderr)
        return 2
    if os.geteuid() != 0:
        print("refusing iGPU Eco test: run as root from a local text console", file=sys.stderr)
        return 2

    plan, mux_mode = _igpu_resolved_plan(arguments)
    preflight = _igpu_test_preflight(plan, mux_mode)
    _json({"event": "igpu-eco-preflight", "plan": plan, **preflight})
    if not preflight["apply_ready"]:
        print(
            "refusing iGPU Eco write: resolve every preflight blocker",
            file=sys.stderr,
        )
        return 2

    before_state = dict(preflight["kernel_state"]["igpu_eco"])
    original_functions = {f["pci_address"]: f["driver"] for g in preflight["nvidia_gpus"]
                          for f in g["slot_functions"]}

    stop = False
    apply_attempted = False
    lease_active = False
    operation_error: BaseException | None = None
    rollback_error: BaseException | None = None
    restored_state: dict[str, object] | None = None
    restored_topology = None

    def request_stop(_signum: int, _frame: object) -> None:
        nonlocal stop
        stop = True

    for handled_signal in (
        signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT
    ):
        signal.signal(handled_signal, request_stop)

    with Backend(writable=True) as backend:
        def wait_corroboration(expected: str, *, under_lease: bool = False) -> dict[str, object]:
            deadline = time.monotonic() + 5.0
            while True:
                if under_lease:
                    if stop or _igpu_power_source_check(plan)["blockers"]:
                        raise HardwareTransactionError("iGPU Eco test interrupted or AC/DC changed")
                    backend.heartbeat()
                result = igpu_eco_transition_corroboration(expected, original_functions=original_functions)
                if result["passed"] or time.monotonic() >= deadline:
                    return result
                time.sleep(0.2)

        try:
            if stop or _igpu_power_source_check(plan)["blockers"]:
                raise HardwareTransactionError("iGPU Eco test interrupted or AC/DC changed before the write")
            apply_attempted = True
            backend.set_igpu_eco(True)
            lease_active = True
            active = igpu_eco_state_dict(backend.igpu_eco_state())
            _json({"event": "igpu-eco-firmware-readback", "active": active})
            if active["dgpu_power_state"] != "off":
                raise HardwareTransactionError(
                    f"iGPU Eco read-back is {active['dgpu_power_state']!r}; "
                    "expected 'off'"
                )
            active_topology = wait_corroboration("off", under_lease=True)
            if not active_topology["passed"]:
                _json({"event": "igpu-eco-topology-unconfirmed", "active": active,
                       "topology": active_topology})
                raise HardwareTransactionError(
                    "iGPU Eco WMBC state passed but live PCI/NVIDIA corroboration failed: "
                    + str(active_topology["reason"])
                )
            _json({
                "event": "igpu-eco-lease-active",
                "target": plan["resolved_target"],
                "duration_seconds": arguments.duration,
                "before": before_state,
                "active": active,
                "topology": active_topology,
            })
            deadline = time.monotonic() + arguments.duration
            while not stop and time.monotonic() < deadline:
                backend.heartbeat()
                if _igpu_power_source_check(plan)["blockers"]:
                    raise HardwareTransactionError("AC/DC changed while verifying iGPU Eco")
                live = igpu_eco_state_dict(backend.igpu_eco_state())
                if live["dgpu_power_state"] != "off":
                    raise HardwareTransactionError(
                        f"iGPU Eco state drifted to {live['dgpu_power_state']!r}; "
                        "expected 'off'"
                    )
                topology = igpu_eco_transition_corroboration("off", original_functions=original_functions)
                if not topology["passed"]:
                    _json({"event": "igpu-eco-topology-unconfirmed", "topology": topology})
                    raise HardwareTransactionError(
                        "iGPU Eco topology drifted: " + str(topology["reason"])
                    )
                time.sleep(min(1.0, max(0.0, deadline - time.monotonic())))
            if stop:
                raise HardwareTransactionError("iGPU Eco test interrupted before the dwell completed")
        except BaseException as error:
            operation_error = error
        finally:
            if apply_attempted:
                try:
                    backend.end_lease()
                except OSError as error:
                    if lease_active or error.errno != errno.EPERM:
                        rollback_error = error
                if rollback_error is None:
                    try:
                        restored_state = igpu_eco_state_dict(backend.igpu_eco_state())
                        restored_topology = wait_corroboration("on")
                        if not restored_topology["passed"]:
                            rollback_error = HardwareTransactionError(
                                "restored WMBC state but live PCI/NVIDIA corroboration failed: "
                                + str(restored_topology["reason"])
                            )
                    except (OSError, RuntimeError, ValueError) as error:
                        rollback_error = error

    if not apply_attempted and operation_error is not None:
        raise operation_error
    restored_lease_state = _lease_state() if apply_attempted else None
    rollback_confirmed = (rollback_error is None and restored_state is not None
                          and restored_topology is not None and restored_topology["passed"]
                          and restored_lease_state == "idle"
                          and restored_state["dgpu_power_raw"] == before_state["dgpu_power_raw"])
    _json({"event": "igpu-eco-lease-end", "rollback_confirmed": rollback_confirmed,
           "restored": restored_state, "topology": restored_topology,
           "lease_state": restored_lease_state,
           "operation_error": str(operation_error) if operation_error is not None else None,
           "rollback_error": str(rollback_error) if rollback_error is not None else None})

    if rollback_error is not None:
        raise HardwareTransactionError(
            f"operation={operation_error!r}; synchronous iGPU Eco rollback failed: "
            f"{rollback_error}"
        ) from rollback_error
    if restored_state is None:
        raise HardwareTransactionError("iGPU Eco rollback completed without a state read-back")
    if restored_state["dgpu_power_raw"] != before_state["dgpu_power_raw"]:
        raise HardwareTransactionError(
            "iGPU Eco rollback read-back differs from the original dGPU power state: "
            + json.dumps({"before": before_state, "restored": restored_state}, sort_keys=True)
        )
    if not rollback_confirmed:
        raise HardwareTransactionError("iGPU Eco lease did not return to a confirmed idle state")
    if operation_error is not None:
        raise operation_error
    return 0


def command_plan_nvidia_oc(arguments: argparse.Namespace) -> int:
    _json(nvidia_oc_plan(arguments.core_mhz, arguments.memory_mhz))
    return 0


def command_plan_turbo_gpu_oc(arguments: argparse.Namespace) -> int:
    _json(turbo_gpu_oc_plan(arguments.state == "on"))
    return 0


def command_plan_software_profile(arguments: argparse.Namespace) -> int:
    _json(software_profile_plan(arguments.profile))
    return 0


def command_plan_fan_boost(arguments: argparse.Namespace) -> int:
    enabled = arguments.state == "on"
    plan = _wire_plan(fan_boost_wire_plan(enabled, arguments.current_mode))
    _json({
        "state": arguments.state,
        "current_mode": arguments.current_mode,
        "write_count": len(plan),
        "writes": plan,
        "limitation": (
            "OEM FanBoostUpdate/FanBoostOffFromEC automatic-revocation policy "
            "is not recovered; apply remains a time-limited lease"
        ),
        "notice": "dry-run only; no ACPI/EC/NVIDIA write was executed",
    })
    return 0


def command_plan_restore_default_fan(arguments: argparse.Namespace) -> int:
    plan = default_fan_wire_plan(arguments.current_mode)
    selected = DEFAULT_FAN_MODE_TABLE[arguments.current_mode]
    _json({
        "current_mode": arguments.current_mode,
        "selected_runtime_table": selected,
        "runtime_tables_semantically_identical": True,
        "evidence": DEFAULT_FAN_EVIDENCE,
        "write_count": len(plan),
        "writes": _wire_plan(plan),
        "notice": "dry-run only; no ACPI/EC write was executed",
    })
    return 0


def _parse_rgb(value: str) -> tuple[int, int, int]:
    try:
        parts = tuple(int(part, 0) for part in value.split(","))
    except ValueError as error:
        raise ProfileError("logo RGB: expected R,G,B integers") from error
    if len(parts) != 3 or any(component < 0 or component > 255 for component in parts):
        raise ProfileError("logo RGB: expected exactly three values in 0..255")
    return parts


def _logo_arguments(arguments: argparse.Namespace) -> dict[str, object]:
    enabled = arguments.state == "on"
    effect = arguments.effect or "single"
    brightness = arguments.brightness if arguments.brightness is not None else 4
    rgb = _parse_rgb(arguments.rgb) if arguments.rgb else (0, 255, 255)
    breathing_color = arguments.color or "white"
    if not enabled and any((arguments.effect, arguments.brightness is not None,
                            arguments.rgb, arguments.color)):
        raise ProfileError("logo off: effect/color/brightness arguments are not valid")
    if enabled and effect != "single" and arguments.rgb:
        raise ProfileError("logo --rgb is valid only for the single effect")
    if enabled and effect != "breathing" and arguments.color:
        raise ProfileError("logo --color is valid only for the breathing effect")
    plan = lid_logo_wire_plan(
        enabled=enabled,
        effect=effect,
        brightness=brightness,
        rgb=rgb,
        breathing_color=breathing_color,
    )
    return {
        "enabled": enabled,
        "effect": effect,
        "brightness": brightness,
        "rgb": rgb,
        "breathing_color": breathing_color,
        "breathing_color_index": LOGO_BREATHING_COLORS[breathing_color][0]
        if effect == "breathing" else 0,
        "plan": plan,
    }


def command_plan_logo(arguments: argparse.Namespace) -> int:
    request = _logo_arguments(arguments)
    plan = _wire_plan(request["plan"])
    _json({
        "state": arguments.state,
        "effect": request["effect"] if request["enabled"] else None,
        "brightness": request["brightness"] if request["enabled"] else 0,
        "write_count": len(plan),
        "writes": plan,
        "notice": "dry-run only; no ACPI/EC write was executed",
    })
    return 0


def _write_preflight(arguments: argparse.Namespace) -> bool:
    if arguments.acknowledge != ACKNOWLEDGEMENT:
        print(
            f"refusing hardware write: pass --acknowledge {ACKNOWLEDGEMENT}",
            file=sys.stderr,
        )
        return False
    machine = machine_status()
    if not machine["exact_match"]:
        print("refusing hardware write: exact DMI/BIOS match failed", file=sys.stderr)
        return False
    if not Path(DEVICE_PATH).exists():
        print(f"refusing hardware write: {DEVICE_PATH} is unavailable", file=sys.stderr)
        return False
    return True


def _lease_state() -> str | None:
    try:
        return LEASE_STATE_PATH.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return None


_CLI_HARDWARE_LEASES = LeaseCoordinator()


def _run_lease(arguments: argparse.Namespace, event: dict[str, object],
               apply: object, monitor: object | None = None,
               pre_apply: object | None = None,
               *, monitor_interval_seconds: float = 1.0) -> int:
    if not _write_preflight(arguments):
        return 2

    operation = str(event.get("operation") or "unnamed-hardware-operation")

    def execute(cancel: threading.Event) -> int:
        with signal_cancellation(cancel):
            return run_hardware_lease(
                duration_seconds=arguments.duration,
                event=event,
                apply=apply,  # type: ignore[arg-type]
                monitor=monitor,  # type: ignore[arg-type]
                pre_apply=pre_apply,  # type: ignore[arg-type]
                monitor_interval_seconds=monitor_interval_seconds,
                backend_factory=lambda: Backend(writable=True),
                snapshot_reader=lambda backend: snapshot_dict(
                    backend.snapshot()
                ),
                restore_view=lease_restore_view,
                emit=_json,
                refuse=lambda message: print(message, file=sys.stderr),
                cancel=cancel,
                monotonic=time.monotonic,
            )

    return _CLI_HARDWARE_LEASES.run(operation, execute)


def command_apply(arguments: argparse.Namespace) -> int:
    # Keep the historical spelling as a strict alias; it must not bypass the
    # validation preflight or runtime monitor.
    return command_validate_custom(arguments)


def command_apply_mode(arguments: argparse.Namespace) -> int:
    return command_validate_mode(arguments)


def command_apply_fan_boost(arguments: argparse.Namespace) -> int:
    enabled = arguments.state == "on"

    def apply(backend: Backend, before: dict[str, object]) -> None:
        current_mode = str(before["mode_name"])
        plan = fan_boost_wire_plan(enabled, current_mode)
        _json({
            "event": "resolved-fan-boost-plan",
            "current_mode": current_mode,
            "write_count": len(plan),
            "writes": _wire_plan(plan),
        })
        backend.set_fan_boost(enabled)

    def monitor(before: dict[str, object], active: dict[str, object]) \
            -> dict[str, object]:
        blockers, details = fan_boost_runtime_blockers(
            enabled, before, active
        )
        return {"blockers": blockers, "details": details}

    return _run_lease(
        arguments,
        {"operation": "fan-boost", "state": arguments.state},
        apply,
        monitor,
        lambda before: fan_boost_validation_preflight(
            before, lease_state=_lease_state()
        ),
    )


def command_apply_restore_default_fan(arguments: argparse.Namespace) -> int:
    def apply(backend: Backend, before: dict[str, object]) -> None:
        current_mode = str(before["mode_name"])
        plan = default_fan_wire_plan(current_mode)
        _json({
            "event": "resolved-default-fan-plan",
            "current_mode": current_mode,
            "selected_runtime_table": DEFAULT_FAN_MODE_TABLE[current_mode],
            "runtime_tables_semantically_identical": True,
            "write_count": len(plan),
        })
        backend.restore_default_fan()

    def monitor(before: dict[str, object], active: dict[str, object]) \
            -> dict[str, object]:
        blockers, details = default_fan_runtime_blockers(before, active)
        return {"blockers": blockers, "details": details}

    return _run_lease(
        arguments,
        {"operation": "restore-default-fan"},
        apply,
        monitor,
        lambda before: default_fan_validation_preflight(
            before, lease_state=_lease_state()
        ),
    )


def command_apply_logo(arguments: argparse.Namespace) -> int:
    request = _logo_arguments(arguments)
    plan = request["plan"]
    rgb = tuple(int(value) for value in request["rgb"])
    # The EC request has two mutually exclusive color encodings: single uses
    # the three RGB bytes, while breathing/mix use the preset selector and
    # require all RGB bytes to be zero (the kernel validates this contract).
    wire_rgb = (
        rgb if request["enabled"] and request["effect"] == "single"
        else (0, 0, 0)
    )
    expected = {
        "enabled": bool(request["enabled"]),
        "effect": str(request["effect"]),
        "brightness": int(request["brightness"]),
        "breathing_color": int(request["breathing_color_index"]),
        "red_raw": logo_color_raw(wire_rgb[0]),
        "green_raw": logo_color_raw(wire_rgb[1]),
        "blue_raw": logo_color_raw(wire_rgb[2]),
    }

    def monitor(before: dict[str, object], active: dict[str, object]) \
            -> dict[str, object]:
        blockers, details = logo_runtime_blockers(expected, before, active)
        return {"blockers": blockers, "details": details}

    return _run_lease(
        arguments,
        {
            "operation": "lid-logo",
            "state": arguments.state,
            "effect": request["effect"] if request["enabled"] else None,
            "write_count": len(plan),
        },
        lambda backend, _before: backend.set_lid_logo(
            enabled=bool(request["enabled"]),
            effect=LOGO_EFFECT_VALUES[str(request["effect"])]
            if request["enabled"] else 0,
            brightness=int(request["brightness"])
            if request["enabled"] else 0,
            breathing_color=int(request["breathing_color_index"])
            if request["enabled"] else 0,
            rgb=wire_rgb,
        ),
        monitor,
        lambda before: logo_validation_preflight(
            before, lease_state=_lease_state()
        ),
    )


def command_apply_input_key(arguments: argparse.Namespace) -> int:
    target, value = _input_key_target(arguments)
    field = str(target["field"])
    selector = int(target["selector"])

    def monitor(before: dict[str, object], active: dict[str, object]) \
            -> dict[str, object]:
        blockers, details = input_key_runtime_blockers(
            field, value, before, active
        )
        return {"blockers": blockers, "details": details}

    return _run_lease(
        arguments,
        {
            "operation": "input-key-state",
            "target": arguments.target,
            "field": field,
            "value": value,
            "value_semantics": target["semantics"],
        },
        lambda backend, _before: backend.set_input_key_state(selector, value),
        monitor,
        lambda before: input_key_validation_preflight(
            before,
            field=field,
            expected_current=not value,
            lease_state=_lease_state(),
        ),
        monitor_interval_seconds=0.2,
    )


def command_apply_nvidia_oc(arguments: argparse.Namespace) -> int:
    if arguments.acknowledge != ACKNOWLEDGEMENT:
        print(
            f"refusing hardware write: pass --acknowledge {ACKNOWLEDGEMENT}",
            file=sys.stderr,
        )
        return 2
    if os.geteuid() == 0:
        print(
            "refusing NVIDIA write as root; run from the normal graphical session",
            file=sys.stderr,
        )
        return 2
    if not machine_status()["exact_match"]:
        print("refusing hardware write: exact DMI/BIOS match failed", file=sys.stderr)
        return 2

    backend = NvidiaSettingsBackend()
    preflight = nvidia_validation_preflight(backend)
    _json({"event": "nvidia-oc-preflight", **preflight})
    if not preflight["ready"]:
        print(
            "refusing NVIDIA write: resolve every graphical-session preflight blocker",
            file=sys.stderr,
        )
        return 2
    plan = nvidia_oc_plan(arguments.core_mhz, arguments.memory_mhz)
    before = dict(preflight["current_offsets_mhz"] or {})
    stop = False
    operation_error: BaseException | None = None

    def request_stop(_signum: int, _frame: object) -> None:
        nonlocal stop
        stop = True

    for handled_signal in (
        signal.SIGINT,
        signal.SIGTERM,
        signal.SIGHUP,
        signal.SIGQUIT,
    ):
        signal.signal(handled_signal, request_stop)
    _json({
        "event": "nvidia-oc-lease-start",
        "duration_seconds": arguments.duration,
        "before": before,
        "target": plan["target"],
    })
    try:
        if not stop:
            backend.assign_verified(CORE_ATTRIBUTE, arguments.core_mhz)
        if not stop:
            backend.assign_verified(MEMORY_ATTRIBUTE, arguments.memory_mhz)
        deadline = time.monotonic() + arguments.duration
        while not stop and time.monotonic() < deadline:
            actual = backend.snapshot()
            if actual != plan["target"]:
                raise NvidiaOcError(
                    f"NVIDIA offsets drifted to {actual}; expected {plan['target']}"
                )
            time.sleep(min(1.0, max(0.0, deadline - time.monotonic())))
    except BaseException as error:
        operation_error = error
    finally:
        try:
            backend.restore(before)
        except NvidiaOcError as rollback_error:
            if operation_error is not None:
                raise NvidiaOcError(
                    f"{operation_error}; additionally {rollback_error}"
                ) from rollback_error
            raise
    if operation_error is not None:
        raise operation_error
    _json({
        "event": "nvidia-oc-lease-end",
        "restored": before,
    })
    return 0


def command_apply_turbo_gpu_oc(arguments: argparse.Namespace) -> int:
    if arguments.acknowledge != ACKNOWLEDGEMENT:
        print(
            f"refusing hardware write: pass --acknowledge {ACKNOWLEDGEMENT}",
            file=sys.stderr,
        )
        return 2
    if os.geteuid() == 0:
        print(
            "refusing NVIDIA write as root; run from the normal graphical session",
            file=sys.stderr,
        )
        return 2
    if not machine_status()["exact_match"]:
        print("refusing hardware write: exact DMI/BIOS match failed", file=sys.stderr)
        return 2
    if not Path(DEVICE_PATH).exists():
        print(
            f"refusing Turbo OC: {DEVICE_PATH} is required for OEM mode verification",
            file=sys.stderr,
        )
        return 2

    plan = turbo_gpu_oc_plan(arguments.state == "on")
    target = int(plan["target_core_mhz"])
    nvidia = NvidiaSettingsBackend()
    preflight = nvidia_validation_preflight(nvidia)
    _json({"event": "turbo-gpu-oc-preflight", **preflight})
    if not preflight["ready"]:
        print(
            "refusing Turbo GPU OC: resolve every NVIDIA preflight blocker",
            file=sys.stderr,
        )
        return 2
    stop = False
    operation_error: BaseException | None = None
    before: int | None = None

    def request_stop(_signum: int, _frame: object) -> None:
        nonlocal stop
        stop = True

    for handled_signal in (
        signal.SIGINT,
        signal.SIGTERM,
        signal.SIGHUP,
        signal.SIGQUIT,
    ):
        signal.signal(handled_signal, request_stop)

    try:
        with Backend() as platform:
            mode = str(snapshot_dict(platform.snapshot())["mode_name"])
            if mode != "turbo":
                raise NvidiaOcError(
                    f"OEM mode is {mode!r}; Turbo GPU OC requires 'turbo'"
                )
            before = nvidia.query(CORE_ATTRIBUTE)
            _json({
                "event": "turbo-gpu-oc-lease-start",
                "duration_seconds": arguments.duration,
                "state": arguments.state,
                "before_core_mhz": before,
                "target_core_mhz": target,
            })
            nvidia.assign_verified(CORE_ATTRIBUTE, target)
            deadline = time.monotonic() + arguments.duration
            while not stop and time.monotonic() < deadline:
                mode = str(snapshot_dict(platform.snapshot())["mode_name"])
                if mode != "turbo":
                    raise NvidiaOcError(
                        f"OEM mode changed to {mode!r} during Turbo GPU OC"
                    )
                actual = nvidia.query(CORE_ATTRIBUTE)
                if actual != target:
                    raise NvidiaOcError(
                        f"Turbo GPU OC drifted to {actual} MHz; expected {target} MHz"
                    )
                time.sleep(min(1.0, max(0.0, deadline - time.monotonic())))
    except BaseException as error:
        operation_error = error
    finally:
        if before is not None:
            try:
                nvidia.assign_verified(CORE_ATTRIBUTE, before)
            except NvidiaOcError as rollback_error:
                if operation_error is not None:
                    raise NvidiaOcError(
                        f"{operation_error}; additionally {rollback_error}"
                    ) from rollback_error
                raise
    if operation_error is not None:
        raise operation_error
    _json({
        "event": "turbo-gpu-oc-lease-end",
        "restored_core_mhz": before,
    })
    return 0


def command_apply_software_profile(arguments: argparse.Namespace) -> int:
    if arguments.acknowledge != SOFTWARE_ACKNOWLEDGEMENT:
        print(
            "refusing system policy change: pass "
            f"--acknowledge {SOFTWARE_ACKNOWLEDGEMENT}",
            file=sys.stderr,
        )
        return 2
    if os.geteuid() != 0:
        print(
            "refusing EPP write without root; run this command through pkexec",
            file=sys.stderr,
        )
        return 2
    if not machine_status()["exact_match"]:
        print("refusing system policy change: exact DMI/BIOS match failed",
              file=sys.stderr)
        return 2

    cancel = threading.Event()
    with signal_cancellation(cancel):
        return run_software_profile_lease(
            profile=arguments.profile,
            duration_seconds=arguments.duration,
            backend=SoftwareProfileBackend(),
            emit=_json,
            cancel=cancel,
            monotonic=time.monotonic,
        )


def _add_lease_arguments(command: argparse.ArgumentParser) -> None:
    command.add_argument(
        "--duration", type=int, choices=range(5, 301), required=True,
        metavar="SECONDS",
    )
    command.add_argument("--acknowledge", required=True)


def _add_software_lease_arguments(command: argparse.ArgumentParser) -> None:
    command.add_argument(
        "--duration", type=int, choices=range(5, 3601), required=True,
        metavar="SECONDS",
    )
    command.add_argument("--acknowledge", required=True)


def _add_logo_arguments(command: argparse.ArgumentParser) -> None:
    command.add_argument("state", choices=("on", "off"))
    command.add_argument("--effect", choices=tuple(LOGO_EFFECT_VALUES))
    command.add_argument("--brightness", type=int, choices=range(0, 5))
    command.add_argument("--rgb", metavar="R,G,B")
    command.add_argument("--color", choices=tuple(LOGO_BREATHING_COLORS))


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(
        prog="mechrevo-cc",
        description="Canglong 16X Pro read-only status and guarded experiments",
    )
    subcommands = result.add_subparsers(dest="command", required=True)

    status = subcommands.add_parser("status", help="collect read-only state")
    status.add_argument("--probe-nvidia", action="store_true",
                        help="query NVIDIA telemetry once; may wake a sleeping GPU")
    status.set_defaults(handler=command_status)

    battery = subcommands.add_parser(
        "battery-diagnostics", help="sample standard battery telemetry and fixed read-only EC candidates",
    )
    battery.set_defaults(handler=command_battery_diagnostics)

    plan_display_color = subcommands.add_parser(
        "plan-display-color-profile",
        help="show the standard colord Default/sRGB transaction without changing it",
    )
    plan_display_color.add_argument("profile", choices=("default", "srgb"))
    plan_display_color.set_defaults(handler=command_plan_display_color_profile)

    preflight_display_color = subcommands.add_parser(
        "preflight-display-color-profile",
        help="inspect panel, ICC and colord readiness without changing display state",
    )
    preflight_display_color.add_argument("profile", choices=("default", "srgb"))
    preflight_display_color.set_defaults(
        handler=command_preflight_display_color_profile
    )

    validate_display_color = subcommands.add_parser(
        "validate-display-color-profile",
        help="temporarily select an OEM ICC, prove compositor application, then restore",
    )
    validate_display_color.add_argument("profile", choices=("default", "srgb"))
    validate_display_color.add_argument(
        "--settle-seconds",
        type=float,
        default=8.0,
        metavar="SECONDS",
        help="maximum wait for both selection and restoration read-back",
    )
    validate_display_color.add_argument(
        "--lifecycle-hold-seconds",
        type=float,
        default=0.0,
        metavar="SECONDS",
        help=(
            "keep the temporary, journal-protected selection for at most "
            "300 seconds before automatic restoration"
        ),
    )
    validate_display_color.set_defaults(
        handler=command_validate_display_color_profile
    )

    recover_display_color = subcommands.add_parser(
        "recover-display-color-profile",
        help="restore a previous interrupted display-color validation journal",
    )
    recover_display_color.add_argument(
        "--settle-seconds",
        type=float,
        default=8.0,
        metavar="SECONDS",
    )
    recover_display_color.set_defaults(
        handler=command_recover_display_color_profile
    )

    plan = subcommands.add_parser("plan-custom", help="validate and expand a dry-run")
    plan.add_argument("profile")
    plan.set_defaults(handler=command_plan)

    plan_variant = subcommands.add_parser(
        "plan-custom-variant",
        help="expand one frozen single-control Custom validation variant",
    )
    plan_variant.add_argument("variant", choices=validation_variant_names())
    plan_variant.set_defaults(handler=command_plan_custom_validation_variant)

    plan_mode = subcommands.add_parser(
        "plan-mode", help="expand the verified EC portion of a fixed mode"
    )
    plan_mode.add_argument("mode", choices=("office", "balanced", "turbo"))
    plan_mode.set_defaults(handler=command_plan_mode)

    preflight_mode = subcommands.add_parser(
        "preflight-mode-validation",
        help="run read-only safety checks for the first fixed-mode EC test",
    )
    preflight_mode.add_argument(
        "mode", choices=("office", "balanced", "turbo")
    )
    preflight_mode.set_defaults(handler=command_preflight_mode_validation)

    preflight_custom = subcommands.add_parser(
        "preflight-custom-validation",
        help="run read-only safety checks for the first Custom EC test",
    )
    preflight_custom.add_argument("profile")
    preflight_custom.set_defaults(handler=command_preflight_custom_validation)

    preflight_custom_variant = subcommands.add_parser(
        "preflight-custom-variant-validation",
        help="run read-only safety checks for one frozen Custom variant",
    )
    preflight_custom_variant.add_argument(
        "variant", choices=validation_variant_names()
    )
    preflight_custom_variant.set_defaults(
        handler=command_preflight_custom_validation_variant
    )

    preflight_boost = subcommands.add_parser(
        "preflight-fan-boost-validation",
        help="run read-only safety checks for one Fan Boost lease",
    )
    preflight_boost.add_argument("state", choices=("on", "off"))
    preflight_boost.set_defaults(
        handler=command_preflight_fan_boost_validation
    )

    preflight_default_fan = subcommands.add_parser(
        "preflight-default-fan-validation",
        help="run read-only safety checks for OEM default-fan restore",
    )
    preflight_default_fan.set_defaults(
        handler=command_preflight_default_fan_validation
    )

    preflight_logo = subcommands.add_parser(
        "preflight-logo-validation",
        help="run read-only safety checks for one lid Logo lease",
    )
    _add_logo_arguments(preflight_logo)
    preflight_logo.set_defaults(handler=command_preflight_logo_validation)

    preflight_input_key = subcommands.add_parser(
        "preflight-input-key-validation",
        help="run read-only safety checks for one firmware input-key lease",
    )
    preflight_input_key.add_argument("target", choices=tuple(INPUT_KEY_TARGETS))
    preflight_input_key.add_argument("state", choices=("on", "off"))
    preflight_input_key.set_defaults(handler=command_preflight_input_key)

    preflight_nvidia = subcommands.add_parser(
        "preflight-nvidia-validation",
        help="query NVIDIA clock-offset attributes without assigning them",
    )
    preflight_nvidia.set_defaults(handler=command_preflight_nvidia_validation)

    plan_mux = subcommands.add_parser(
        "plan-mux", help="inspect the verified OEM EFI MUX transaction"
    )
    plan_mux.add_argument("target", choices=("hybrid", "dgpu"))
    plan_mux.set_defaults(handler=command_plan_mux)

    preflight_mux = subcommands.add_parser(
        "preflight-mux",
        help="check DRM/AC/EFI safety before a persistent MUX change",
    )
    preflight_mux.add_argument("target", choices=("hybrid", "dgpu"))
    preflight_mux.set_defaults(handler=command_preflight_mux)

    apply_mux = subcommands.add_parser(
        "apply-mux",
        help="disabled until the complete OEM MUX commit transaction is recovered",
    )
    apply_mux.add_argument("target", choices=("hybrid", "dgpu"))
    apply_mux.add_argument("--acknowledge", required=True)
    apply_mux.set_defaults(handler=command_apply_mux)

    verify_mux = subcommands.add_parser(
        "verify-mux",
        help="verify EFI mode and display topology after the required reboot",
    )
    verify_mux.add_argument("target", choices=("hybrid", "dgpu"))
    verify_mux.set_defaults(handler=command_verify_mux)

    plan_igpu_eco = subcommands.add_parser(
        "plan-igpu-eco", help="inspect the OEM dGPU power transaction without writing"
    )
    plan_igpu_eco.add_argument("target", choices=("on", "off", "auto"))
    plan_igpu_eco.add_argument(
        "--power-source", choices=("current", "ac", "dc"), default="current"
    )
    plan_igpu_eco.set_defaults(handler=command_plan_igpu_eco)

    preflight_igpu_eco = subcommands.add_parser(
        "preflight-igpu-eco",
        help="check Hybrid, GPU quiescence, kernel gates, and iGPU Eco support",
    )
    preflight_igpu_eco.add_argument("target", choices=("on", "off", "auto"))
    preflight_igpu_eco.add_argument(
        "--power-source", choices=("current", "ac", "dc"), default="current"
    )
    preflight_igpu_eco.set_defaults(handler=command_preflight_igpu_eco)

    apply_igpu_eco = subcommands.add_parser(
        "apply-igpu-eco",
        help="run one guarded iGPU Eco transition under a synchronous lease",
    )
    apply_igpu_eco.add_argument("target", choices=("on",))
    apply_igpu_eco.add_argument(
        "--power-source", choices=("current", "ac", "dc"), default="current"
    )
    apply_igpu_eco.add_argument(
        "--duration", type=int, choices=(5,), default=5,
        metavar="SECONDS",
    )
    apply_igpu_eco.add_argument("--acknowledge", required=True)
    apply_igpu_eco.set_defaults(handler=command_apply_igpu_eco)

    plan_nvidia_oc = subcommands.add_parser(
        "plan-nvidia-oc", help="validate NVIDIA offsets without hardware access"
    )
    plan_nvidia_oc.add_argument("--core-mhz", type=int, required=True)
    plan_nvidia_oc.add_argument("--memory-mhz", type=int, required=True)
    plan_nvidia_oc.set_defaults(handler=command_plan_nvidia_oc)

    plan_turbo_oc = subcommands.add_parser(
        "plan-turbo-gpu-oc",
        help="show the fixed OEM Turbo GPU OC toggle transaction",
    )
    plan_turbo_oc.add_argument("state", choices=("on", "off"))
    plan_turbo_oc.set_defaults(handler=command_plan_turbo_gpu_oc)

    plan_software = subcommands.add_parser(
        "plan-software-profile",
        help="show a standard Linux office/balanced/turbo policy",
    )
    plan_software.add_argument(
        "profile", choices=("office", "balanced", "turbo")
    )
    plan_software.set_defaults(handler=command_plan_software_profile)

    plan_boost = subcommands.add_parser(
        "plan-fan-boost", help="expand Fan Boost encoding without hardware access"
    )
    plan_boost.add_argument("state", choices=("on", "off"))
    plan_boost.add_argument(
        "--current-mode", choices=("office", "balanced", "turbo", "custom"),
        required=True,
    )
    plan_boost.set_defaults(handler=command_plan_fan_boost)

    plan_restore_fan = subcommands.add_parser(
        "plan-restore-default-fan",
        help="expand the current mode's frozen OEM default fan table",
    )
    plan_restore_fan.add_argument(
        "--current-mode", choices=("office", "balanced", "turbo", "custom"),
        required=True,
    )
    plan_restore_fan.set_defaults(handler=command_plan_restore_default_fan)

    plan_logo = subcommands.add_parser(
        "plan-logo", help="expand a lid Logo operation without hardware access"
    )
    _add_logo_arguments(plan_logo)
    plan_logo.set_defaults(handler=command_plan_logo)

    plan_input_key = subcommands.add_parser(
        "plan-input-key",
        help="show one named firmware input-key transaction without writing",
    )
    plan_input_key.add_argument("target", choices=tuple(INPUT_KEY_TARGETS))
    plan_input_key.add_argument("state", choices=("on", "off"))
    plan_input_key.set_defaults(handler=command_plan_input_key)

    apply = subcommands.add_parser(
        "apply-custom", help="run a time-limited experimental lease"
    )
    apply.add_argument("profile")
    _add_lease_arguments(apply)
    apply.set_defaults(handler=command_apply)

    apply_mode = subcommands.add_parser(
        "apply-mode", help="run a fixed-profile EC experiment under a lease"
    )
    apply_mode.add_argument("mode", choices=("office", "balanced", "turbo"))
    _add_lease_arguments(apply_mode)
    apply_mode.set_defaults(handler=command_apply_mode)

    validate_mode = subcommands.add_parser(
        "validate-mode",
        help="run one guarded fixed-mode test with synchronous rollback",
    )
    validate_mode.add_argument(
        "mode", choices=("office", "balanced", "turbo")
    )
    _add_lease_arguments(validate_mode)
    validate_mode.set_defaults(handler=command_validate_mode)

    validate_custom = subcommands.add_parser(
        "validate-custom",
        help="run one guarded Custom profile test with synchronous rollback",
    )
    validate_custom.add_argument("profile")
    _add_lease_arguments(validate_custom)
    validate_custom.set_defaults(handler=command_validate_custom)

    validate_custom_variant = subcommands.add_parser(
        "validate-custom-variant",
        help="run one guarded frozen Custom variant with synchronous rollback",
    )
    validate_custom_variant.add_argument(
        "variant", choices=validation_variant_names()
    )
    _add_lease_arguments(validate_custom_variant)
    validate_custom_variant.set_defaults(
        handler=command_validate_custom_variant
    )

    apply_boost = subcommands.add_parser(
        "apply-fan-boost", help="run Fan Boost under a time-limited lease"
    )
    apply_boost.add_argument("state", choices=("on", "off"))
    _add_lease_arguments(apply_boost)
    apply_boost.set_defaults(handler=command_apply_fan_boost)

    apply_restore_fan = subcommands.add_parser(
        "apply-restore-default-fan",
        help="restore the live mode's OEM default fan table under a lease",
    )
    _add_lease_arguments(apply_restore_fan)
    apply_restore_fan.set_defaults(handler=command_apply_restore_default_fan)

    apply_logo = subcommands.add_parser(
        "apply-logo", help="run a lid Logo operation under a time-limited lease"
    )
    _add_logo_arguments(apply_logo)
    _add_lease_arguments(apply_logo)
    apply_logo.set_defaults(handler=command_apply_logo)

    apply_input_key = subcommands.add_parser(
        "apply-input-key",
        help="run one named firmware input-key change under a lease",
    )
    apply_input_key.add_argument("target", choices=tuple(INPUT_KEY_TARGETS))
    apply_input_key.add_argument("state", choices=("on", "off"))
    _add_lease_arguments(apply_input_key)
    apply_input_key.set_defaults(handler=command_apply_input_key)

    apply_nvidia_oc = subcommands.add_parser(
        "apply-nvidia-oc",
        help="run NVIDIA offsets under a userspace time-limited lease",
    )
    apply_nvidia_oc.add_argument("--core-mhz", type=int, required=True)
    apply_nvidia_oc.add_argument("--memory-mhz", type=int, required=True)
    _add_lease_arguments(apply_nvidia_oc)
    apply_nvidia_oc.set_defaults(handler=command_apply_nvidia_oc)

    apply_turbo_oc = subcommands.add_parser(
        "apply-turbo-gpu-oc",
        help="run the fixed OEM Turbo GPU OC toggle under a lease",
    )
    apply_turbo_oc.add_argument("state", choices=("on", "off"))
    _add_lease_arguments(apply_turbo_oc)
    apply_turbo_oc.set_defaults(handler=command_apply_turbo_gpu_oc)

    apply_software = subcommands.add_parser(
        "apply-software-profile",
        help="temporarily apply and then restore a standard Linux policy",
    )
    apply_software.add_argument(
        "profile", choices=("office", "balanced", "turbo")
    )
    _add_software_lease_arguments(apply_software)
    apply_software.set_defaults(handler=command_apply_software_profile)
    return result


def main() -> int:
    try:
        arguments = parser().parse_args()
        return int(arguments.handler(arguments))
    except (ProfileError, FirmwareStateError, IgpuEcoPlanError) as error:
        print(f"invalid request: {error}", file=sys.stderr)
        return 2
    except NvidiaOcError as error:
        print(f"NVIDIA transaction error: {error}", file=sys.stderr)
        return 2
    except SoftwareProfileError as error:
        print(f"software profile transaction error: {error}", file=sys.stderr)
        return 2
    except HardwareTransactionError as error:
        print(f"hardware transaction error: {error}", file=sys.stderr)
        return 2
    except DisplayColorTransactionError as error:
        print(f"display color transaction error: {error}", file=sys.stderr)
        return 2
    except OSError as error:
        detail = error.strerror or errno.errorcode.get(error.errno, str(error))
        print(f"backend error: {detail} (errno {error.errno})", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
