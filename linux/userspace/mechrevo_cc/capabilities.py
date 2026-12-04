"""Static product maturity and backend metadata for control-center features.

Runtime availability belongs in ``status.feature_matrix``.  This module records
the slower-moving evidence and product-integration state so callers do not have
to infer maturity from a volatile status string.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


CATALOG_SCHEMA_VERSION = 1
MATURITY_STATES = (
    "validated",
    "validation-pending",
    "blocked",
    "deferred",
)
CONTROL_SURFACES = (
    "integrated",
    "guarded-cli",
    "status-only",
    "disabled",
)


@dataclass(frozen=True)
class BackendCandidate:
    backend: str
    state: str
    reason: str


@dataclass(frozen=True)
class CapabilityDefinition:
    maturity: str
    control_surface: str
    backend: str
    evidence_scope: str
    next_step: str
    broker_operation: str | None = None
    lower_level_candidates: tuple[BackendCandidate, ...] = ()


def _candidate(backend: str, reason: str) -> BackendCandidate:
    return BackendCandidate(
        backend=backend,
        state="evidence-required",
        reason=reason,
    )


def _definition(
    maturity: str,
    control_surface: str,
    backend: str,
    evidence_scope: str,
    next_step: str,
    *candidates: BackendCandidate,
    broker_operation: str | None = None,
) -> CapabilityDefinition:
    if maturity not in MATURITY_STATES:
        raise ValueError(f"unknown maturity state: {maturity}")
    if control_surface not in CONTROL_SURFACES:
        raise ValueError(f"unknown control surface: {control_surface}")
    return CapabilityDefinition(
        maturity=maturity,
        control_surface=control_surface,
        backend=backend,
        evidence_scope=evidence_scope,
        next_step=next_step,
        broker_operation=broker_operation,
        lower_level_candidates=tuple(candidates),
    )


_NAMED_EC = "machine-scoped named EC lease transaction"
_KEYBOARD_HID = "per-user ITE8291 HID daemon with 0x88 read-back"

# User decision 2026-10-30: matching hardware protocols are accepted for daily
# use independently of upstream UI, persistence or automation. This record is
# deliberately separate from product surface, deployment and historical tests.
DAILY_PROTOCOL_ACCEPTANCE = {
    "input_windows_key_lock": ("0x768 bit0 state / 0x767 bit0 trigger",),
    "input_fn_key_lock": ("0x74e bit4 masked transport/read-back/rollback; false=F keys first; true-side behavior pending",),
    "lid_logo": ("Single/Breathing/Mix/RGB/brightness/apply; local Off sequence",),
    "lid_logo_effect": ("Single/Breathing/Mix and seven breathing color codes",),
    "lid_logo_brightness": ("four hardware brightness steps",),
    "keyboard_light": ("existing firmware effects and local nine-color ripple",),
    "keyboard_light_effect": ("existing validated effect IDs and Off/save=0 frame",),
    "keyboard_light_brightness": ("firmware brightness field",),
    "keyboard_light_speed": ("existing firmware speed/direction fields",),
    "fixed_oem_modes_ec": ("Office/Balanced/Turbo commands; local captured profiles",),
    "fan_boost": ("0x751 bit6 on/off",),
    "custom_cpu_power": ("0x783/0x784/0x785 command fields/order within local frozen ranges",),
    "custom_fan_curve": ("0x7c5 bit7 independent output; 0x787 enabled encoding only",),
    "custom_gpu_ctgp_dynamic_boost": ("Dynamic Boost enable bit and 0x745=0xff/0x746 budget",),
    "shutdown_usb": ("0x767 bit4 EC setting; shared-byte masked write only",),
    "ac_recovery": ("0x726 bit3 EC fallback only; not the BIOS branch",),
}


def daily_acceptance(feature_key: str) -> dict[str, Any]:
    scopes = DAILY_PROTOCOL_ACCEPTANCE.get(feature_key, ())
    if feature_key == "custom_cpu_power":
        scopes += ("AMD TCC enable=0x80|C; off-value difference remains separate",)
    return {"state": "accepted-for-daily-use" if scopes else "not-confirmed-matching",
            "decision_date": "2026-10-30", "scopes": list(scopes),
            "requires_upstream_software_validation": False,
            "requires_repeated_protocol_test": False if scopes else None,
            "basis": "user acceptance of matching local/OEM/open-revo hardware implementation",
            "new_hardware_test_claimed": False}


CAPABILITY_DEFINITIONS: dict[str, CapabilityDefinition] = {
    "software_performance_profile": _definition(
        "validated",
        "integrated",
        "power-profiles-daemon and amd-pstate EPP",
        "standard Linux profile state, stable physical-key edge sync, and "
        "shared cross-process ownership locks",
        "keep the standard Linux path; the OEM action is an OS policy change",
    ),
    "standard_hardware_monitoring": _definition(
        "validated",
        "integrated",
        "Linux hwmon and nvidia-smi read-only telemetry",
        "CPU/GPU temperature fallback selection",
        "keep OEM fan telemetry separate from standard Linux sensors",
    ),
    "candidate_oem_sensors": _definition(
        "validation-pending",
        "status-only",
        "machine-scoped EC read backend",
        "plausible OEM temperature and fan fields are exposed as candidates",
        "cross-validate every OEM field against an independent source",
    ),
    "fixed_oem_modes_ec": _definition(
        "validated",
        "integrated",
        "named committed EC profile plus serialized PPD/physical-edge cooperation",
        "accepted three-mode protocol; committed daily controls and bounded rollback",
        "accepted daily protocol; deploy the matched controls companion and kernel; Settings1 reads current state without startup replay",
        broker_operation="set-fixed-mode",
    ),
    "cpu_curve_optimizer": _definition(
        "validation-pending", "integrated", "amd-smu-per-core",
        "Windows final profile passed 12/12; Linux read all sixteen zero offsets",
        "Confirm negative readback, stability and explicit return to zero on Linux",
    ),
    "custom_cpu_power": _definition(
        "validated",
        "guarded-cli",
        _NAMED_EC,
        "frozen Custom CPU transaction and authoritative command-state read-back",
        "accepted CPU command fields/order within local ranges; implement persistent Custom controls without extending TCC-off or upstream ranges",
        broker_operation="set-custom-variant",
    ),
    "custom_gate": _definition(
        "validated",
        "guarded-cli",
        _NAMED_EC,
        "Custom mode gate, lease ownership, and synchronous rollback",
        "retain the validated local gate; integrate persistent Custom settings separately from the matching subprotocol acceptance",
    ),
    "custom_gpu_ctgp_dynamic_boost": _definition(
        "validated",
        "guarded-cli",
        _NAMED_EC,
        "frozen cTGP and Dynamic Boost transaction/read-back scope",
        "DB enable subprotocol accepted for daily use; resolve DB-off and cTGP range differences independently before expanding the transaction",
        broker_operation="set-custom-variant",
    ),
    "custom_fan_curve": _definition(
        "validated",
        "guarded-cli",
        _NAMED_EC,
        "94-byte CPU/GPU tables and frozen short-lease transaction variants",
        "independent output and ramp-enable accepted; retain local frozen tables and resolve layout/off-value differences before arbitrary curves",
        broker_operation="set-custom-variant",
    ),
    "fan_boost": _definition(
        "validated",
        "integrated",
        "named committed EC Fan Boost switch",
        "accepted Fan Boost bit protocol; committed on/off with read-back and bounded rollback",
        "accepted daily protocol; deploy the matched controls companion and kernel; Settings1 reads current state without startup replay",
        broker_operation="set-fan-boost",
    ),
    "restore_default_fan": _definition(
        "validated",
        "guarded-cli",
        _NAMED_EC,
        "current-mode default table restoration and 94-byte read-back",
        "retain the validated local default tables; implement a separate persistent restoration operation",
        broker_operation="restore-default-fan",
    ),
    "lid_logo": _definition(
        "validated",
        "integrated",
        _NAMED_EC,
        "Single, Breathing, Mix, and Off short-lease visual/read-back validation",
        "accepted daily protocol; deploy the matched controls companion and kernel; Settings1 reads current state without startup replay",
        broker_operation="set-logo",
    ),
    "lid_logo_effect": _definition(
        "validated",
        "integrated",
        _NAMED_EC,
        "Single, Breathing, Mix, and Off effects",
        "accepted daily protocol; deploy the matched controls companion and kernel; Settings1 reads current state without startup replay",
    ),
    "lid_logo_brightness": _definition(
        "validated",
        "integrated",
        _NAMED_EC,
        "logo brightness in the validated logo transaction",
        "accepted daily protocol; deploy the matched controls companion and kernel; Settings1 reads current state without startup replay",
    ),
    "lid_logo_speed": _definition(
        "blocked",
        "status-only",
        "firmware-paced timing; no adjustable speed endpoint",
        "the current logo UAPI and CLI have no speed parameter or speed read-back",
        "retain diagnostic compatibility only; do not offer a speed control",
    ),
    "input_windows_key_lock": _definition(
        "validated",
        "integrated",
        _NAMED_EC,
        "physical suppression, firmware state read-back, and rollback",
        "accepted daily protocol; deploy the matched controls companion and kernel; Settings1 reads current state without startup replay",
        broker_operation="set-input-key",
    ),
    "input_fn_key_lock": _definition(
        "validated",
        "integrated",
        _NAMED_EC,
        "bit4 transport/read-back/rollback; false-side F3/F5 and Fn combos observed 2026-11-16",
        "true-side physical direction reopened; ABI remains raw bit4; verify A/B before accepting multimedia-first behavior",
        broker_operation="set-input-key",
    ),
    "keyboard_light": _definition(
        "validated",
        "integrated",
        _KEYBOARD_HID,
        "single HID owner plus authoritative firmware/custom mode read-back",
        "keep keyboard writes outside the system broker",
    ),
    "keyboard_light_effect": _definition(
        "validated",
        "integrated",
        _KEYBOARD_HID,
        "firmware effects and software ripple with authoritative mode read-back",
        "retain write/read-back verification for every command",
    ),
    "keyboard_light_brightness": _definition(
        "validated",
        "integrated",
        _KEYBOARD_HID,
        "brightness write followed by HID 0x88 read-back",
        "retain write/read-back verification for every command",
    ),
    "keyboard_light_speed": _definition(
        "validated",
        "integrated",
        _KEYBOARD_HID,
        "effect speed write followed by HID 0x88 read-back",
        "retain write/read-back verification for every command",
    ),
    "display_color_calibration": _definition(
        "validation-pending",
        "guarded-cli",
        "colord plus compositor color management",
        "Default temporary round trip passed; sRGB MHC2 application is blocked",
        "keep the faithful OS color path and wait for complete compositor MHC2 support",
    ),
    "igpu_eco_read": _definition(
        "validated",
        "status-only",
        "machine-scoped WMBC selector read",
        "firmware support and selector state read-back",
        "keep read-back available independently of runtime power-off qualification",
    ),
    "nvidia_runtime_pm": _definition(
        "validated",
        "status-only",
        "Linux PCI runtime power management",
        "foreground GNOME Hybrid test: native NVIDIA wake on demand and return to D3cold",
        "keep background telemetry passive; OEM forced shutdown is independent",
    ),
    "lighting_idle_timer": _definition(
        "validation-pending",
        "disabled",
        "per-user keyboard daemon monotonic evdev activity timer",
        "implementation and status metadata exist; physical sleep/wake validation is pending",
        "validate the 10-second sleep, wake, and restored effect sequence",
    ),
    "keyboard_gaming_palette": _definition(
        "validation-pending",
        "disabled",
        _KEYBOARD_HID,
        "four OEM palette slots are known but authoritative restore validation is missing",
        "add read-back and restoration evidence before exposing the control",
    ),
    "nvidia_clock_offsets": _definition(
        "deferred",
        "disabled",
        "NVIDIA NVML clock offsets",
        "core offset applied and restored across reported P-states; memory offset untested",
        "compare memory readback and measured clock at a stable P-state",
        _candidate(
            "P0-scoped NVIDIA kernel or vendor API backend",
            "must match OEM P0-only scope and expose authoritative offset restoration",
        ),
    ),
    "turbo_gpu_oc": _definition(
        "deferred",
        "disabled",
        "NV-CONTROL candidate with incompatible all-P-state scope",
        "OEM Turbo uses fixed P0 offsets; the current Linux candidate does not",
        "resume with the NVIDIA offset work only after scope equivalence is proven",
        _candidate(
            "P0-scoped NVIDIA kernel or vendor API backend",
            "must preserve the OEM fixed 0/150 MHz P0 semantics",
        ),
    ),
    "fixed_oem_modes_nvidia_tail": _definition(
        "blocked",
        "status-only",
        "nvidia-smi capability query",
        "the current driver confirms no writable target-temperature endpoint",
        "do not approximate this OEM tail with an unrelated temperature limit",
    ),
    "mux": _definition(
        "validated",
        "integrated",
        "installed authorized next-boot UEFI transaction with fixed selector synchronization",
        "named Linux round trip verified EFI and actual internal-panel ownership after reboot",
        "install matched controls and use the next-boot setting; old apply-mux remains frozen",
    ),
    "igpu_eco": _definition(
        "blocked",
        "disabled",
        "machine-scoped WMBC named transaction",
        "requires Hybrid plus independent Linux power-off and restoration evidence",
        "keep the production control disabled; next-boot MUX does not qualify Eco",
    ),
    "igpu_eco_write": _definition(
        "blocked",
        "disabled",
        "machine-scoped WMBC named transaction",
        "named selector exists; runtime power-off and restoration remain unverified",
        "retain the diagnostic scope; do not enable production writes",
    ),
    "igpu_eco_write_gate": _definition(
        "blocked",
        "status-only",
        "kernel write gate plus MUX prerequisite",
        "gate state is observable and intentionally closed",
        "do not add a force override",
    ),
    "battery_three_modes": _definition(
        "validation-pending",
        "status-only",
        "machine-scoped EC enum read-back",
        "0x7a6 bits 5:4 state decode is known; High/Middle transactions are incomplete",
        "target one bounded Windows method-body capture if this feature is prioritized",
        _candidate(
            "OEM transaction for the 0x7b9 comparison target",
            "threshold ordering, commit sequence, effect, and rollback require evidence",
        ),
    ),
    "deep_sleep": _definition(
        "blocked",
        "disabled",
        "no Linux backend",
        "the seconds-aware OEM service path is known but its firmware endpoint is not",
        "leave the product slot disabled unless the final endpoint and recovery are proven",
        _candidate(
            "named ACPI/WMI/EC seconds-aware transaction",
            "method, parameter ordering, read-back, and recovery are unresolved",
        ),
    ),
    "shutdown_usb": _definition(
        "validated",
        "integrated",
        "named committed 0x767 bit4 EC setting with Win-trigger exclusion",
        "accepted protocol; persistent Settings1/GTK control with shared-byte preservation and local rollback",
        "deploy the matched bit21 module and controls companion; actual S5 observations stay separate from accepted protocol",
        broker_operation="set-shutdown-usb",
    ),
    "ac_recovery": _definition(
        "validated",
        "integrated",
        "named committed 0x726 bit3 EC fallback; BIOS backend excluded",
        "accepted EC fallback; persistent Settings1/GTK control preserving Custom command and all unrelated bits",
        "deploy the matched bit21 module and controls companion; power-cycle observations remain separate",
        broker_operation="set-ac-recovery",
    ),
    "system_wifi_radio": _definition(
        "validation-pending",
        "integrated",
        "user-session NetworkManager radio control; system service only reports netdev/rfkill",
        "named policy change, permission/hardware gate, read-back and private-bus GTK regression",
        "validate the real session radio change; it does not promise connectivity or an EC switch",
        _candidate(
            "NetworkManager/rfkill named radio operation",
            "prefer it only if the OEM action is confirmed to use the OS radio stack",
        ),
    ),
    "system_bluetooth_radio": _definition(
        "validation-pending",
        "integrated",
        "user-session BlueZ single-adapter Powered control",
        "pinned adapter, permission errors, read-back and private-bus GTK regression",
        "validate the real session; multiple adapters are intentionally not batch-controlled",
        _candidate(
            "BlueZ/rfkill named radio operation",
            "prefer it only if the OEM action is confirmed to use the OS radio stack",
        ),
    ),
    "input_touchpad": _definition(
        "validated",
        "integrated",
        "GNOME touchpad send-events and native touchpad-toggle",
        "Fn+F5 toggled and restored touchpad input in the local GNOME session",
        "OEM firmware permission and indicator are separate from the desktop policy",
        _candidate(
            "libinput desktop touchpad operation",
            "must be presented as a standard Linux equivalent, not an OEM backend",
        ),
        _candidate(
            "OEM TriggerTouchpad named transaction",
            "the final actuator and authoritative read-back remain unresolved",
        ),
    ),
    "system_webcam": _definition(
        "validated", "integrated", "MRO57 named EC camera switch",
        "RGB and IR frames verified before disable and after re-enable",
        "deploy matched kernel and broker for the GTK camera switch",
        broker_operation="set-webcam",
    ),
    "input_touchpad_hotkey": _definition(
        "blocked",
        "disabled",
        "no authoritative Linux backend",
        "only a partial OEM enable-direction path is known",
        "do not derive the missing direction from symmetry",
        _candidate(
            "named OEM touchpad-hotkey permission transaction",
            "both directions and authoritative state read-back are required",
        ),
    ),
    "input_copilot_key_lock": _definition(
        "blocked",
        "guarded-cli",
        _NAMED_EC,
        "firmware write/read-back/rollback passed but Linux key events were unaffected",
        "treat it as a software feature until a physical Linux effect is observed",
    ),
    "system_function_key_osd": _definition(
        "validation-pending",
        "integrated",
        "application toast and optional desktop notifications for debounced Fn/Win changes",
        "per-user persistent preferences and private-bus GTK delivery tests; no standalone overlay",
        "validate desktop notification delivery; observation stops when the application exits",
    ),
    "input_keyboard_remapping": _definition(
        "blocked",
        "disabled",
        "Linux uinput availability probe",
        "uinput is detectable but no mapping policy or lifecycle is integrated",
        "define a constrained mapping model and per-user ownership before implementation",
    ),
    "input_screen_rotation_hotkey": _definition(
        "blocked",
        "disabled",
        "validated kernel event path with production handler intentionally off",
        "the short path works but shared WMI/AP ownership suppresses the OEM performance key",
        "keep production ownership off until safe multi-event dispatch is proven",
        _candidate(
            "shared WMI/AP multi-event dispatcher",
            "must preserve the OEM performance key and restore ownership on every failure",
        ),
    ),
}


def capability_metadata(feature_key: str) -> dict[str, Any]:
    """Return one mutable serialized definition, or an explicit unknown record."""

    definition = CAPABILITY_DEFINITIONS.get(feature_key)
    if definition is None:
        return {
            "maturity": "unknown",
            "control_surface": "unknown",
            "backend": "unknown",
            "evidence_scope": "not cataloged",
            "next_step": "catalog this feature before exposing a control",
            "lower_level_candidates": [],
        }
    return {**asdict(definition), "daily_acceptance": daily_acceptance(feature_key)}


def capability_catalog() -> dict[str, Any]:
    """Return the complete serialized catalog for Status and reports."""
    from .preview_requests import OPERATIONS as PREVIEW_OPERATIONS
    from .daily_controls import OPERATIONS as DAILY_OPERATIONS

    broker_operations: dict[str, list[str]] = {}
    for key, definition in CAPABILITY_DEFINITIONS.items():
        if (
            definition.maturity == "validated"
            and definition.control_surface == "guarded-cli"
            and definition.broker_operation
        ):
            broker_operations.setdefault(definition.broker_operation, []).append(key)
    return {
        "schema_version": CATALOG_SCHEMA_VERSION,
        "maturity_states": list(MATURITY_STATES),
        "control_surfaces": list(CONTROL_SURFACES),
        "optional_daily_controls": {
            "interface": "org.mechrevo.ControlCenter.Settings1",
            "operations": list(DAILY_OPERATIONS),
            "lifecycle": "commit-until-next-change",
            "startup_replay": False,
            "default_enabled": False,
            "session_lock_policy": {"operation": "logo-on-lock", "default_enabled": False,
                                    "trigger": "logind local active graphical LockedHint",
                                    "unlock_relight": False, "gui_required": False},
            "required_support_bits": {op: [19, 21] if op in ("shutdown-usb", "ac-recovery") else
                                      [19, 20] if op in ("fixed-mode", "fan-boost") else [19]
                                      for op in DAILY_OPERATIONS},
        },
        "optional_short_previews": {
            "interface": "org.mechrevo.ControlCenter.Preview1",
            "operations": list(PREVIEW_OPERATIONS),
            "duration_seconds": 5,
            "default_enabled": False,
            "native_end_to_end_validated": False,
        },
        "next_broker_operations": [
            {"operation": operation, "features": sorted(features)}
            for operation, features in sorted(broker_operations.items())
        ],
        "features": {
            key: capability_metadata(key)
            for key, definition in sorted(CAPABILITY_DEFINITIONS.items())
        },
    }
