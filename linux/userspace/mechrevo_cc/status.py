"""Read-only host and backend status collection."""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path
from typing import Any

from .capabilities import capability_catalog
from .igpu_eco import IGPU_ECO_TEST_PARAM, nvidia_runtime_pm_status
from .curve_optimizer import HELPER as CO_HELPER
from .backend import (
    Backend,
    DEVICE_PATH,
    SUPPORT_IGPU_ECO_READ,
    SUPPORT_IGPU_ECO_WRITE,
    SUPPORT_INPUT_KEY_STATE,
    SUPPORT_INPUT_KEY_WRITE,
    SUPPORT_DAILY_CONTROLS, SUPPORT_DAILY_FAN_RESTORE,
    SUPPORT_DAILY_PERFORMANCE,
    SUPPORT_DAILY_POWER,
    SUPPORT_USB_CHARGER_READ,
    SUPPORT_AC_RECOVERY_READ,
    SUPPORT_MUX_WAKE_DGPU,
    igpu_eco_state_dict,
    snapshot_dict,
)
from .firmware import oem_magic_status
from .display_color import collect_display_color_status
from .software_profile import legacy_sync_processes

EXPECTED_DMI = {
    "sys_vendor": "MECHREVO",
    "product_name": "CANGLONG Series",
    "board_name": "CANGLONG Series-X6xR55xY",
    "bios_version": "N.1.40MRO57",
}
PHYSICAL_KEY_OBSERVED_MAPPING = {
    "office": {
        "raw": "0xa0",
        "normalized": "0x80",
        "key_light": "green",
        "power_profile": "power-saver",
    },
    "balanced": {
        "raw": "0x20",
        "normalized": "0x00",
        "key_light": "blue",
        "power_profile": "balanced",
    },
    "turbo": {
        "raw": "0x30",
        "normalized": "0x10",
        "key_light": "red",
        "power_profile": "performance",
    },
}
DMI_ROOT = Path("/sys/class/dmi/id")
INOU_ROOT = Path("/sys/bus/acpi/devices/INOU0000:00")
# Follow the registered misc device's parent on both platform and legacy ACPI
# drivers. Keep this unresolved so module load/unload is observed on every read.
BACKEND_SYSFS_ROOT = Path("/sys/class/misc/mechrevo-canglong16x/device")
LEASE_STATE_PATH = BACKEND_SYSFS_ROOT / "lease_state"
SCREEN_FLIP_STATE_PATH = BACKEND_SYSFS_ROOT / "screen_flip_hotkey_state"
SCREEN_FLIP_LAST_PAYLOAD_PATH = BACKEND_SYSFS_ROOT / "screen_flip_last_payload"
SCREEN_FLIP_CANDIDATE_B0_COUNT_PATH = (
    BACKEND_SYSFS_ROOT / "screen_flip_candidate_b0_count"
)
HWMON_ROOT = Path("/sys/class/hwmon")

CPU_HWMON_PRIORITY = {
    "k10temp": 0,
    "zenpower": 1,
    "coretemp": 2,
    "acpitz": 10,
}
GPU_HWMON_NAMES = frozenset({"amdgpu", "nouveau", "nvidia"})


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return None


def _read_int(path: Path) -> int | None:
    value = _read(path)
    if value is None:
        return None
    try:
        return int(value, 0)
    except ValueError:
        return None


def _run(command: list[str], timeout: float = 4.0) -> dict[str, Any]:
    try:
        result = subprocess.run(command, check=False, text=True,
                                stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, timeout=timeout)
    except (FileNotFoundError, subprocess.TimeoutExpired) as error:
        return {"available": False, "error": str(error)}
    return {
        "available": result.returncode == 0,
        "returncode": result.returncode,
        "stdout": result.stdout.strip(),
        "stderr": result.stderr.strip(),
    }


def _temperature_c(raw: str | None) -> float | None:
    try:
        value = int(raw or "") / 1000.0
    except ValueError:
        return None
    if not -20.0 <= value <= 150.0:
        return None
    return round(value, 3)


def _hwmon_temperature_sensors(*, sample_nvidia: bool = True) -> list[dict[str, Any]]:
    sensors: list[dict[str, Any]] = []
    for device in sorted(HWMON_ROOT.glob("hwmon*")):
        chip = _read(device / "name")
        if not chip:
            continue
        if not sample_nvidia and chip.startswith(("nvidia", "nouveau")):
            continue
        for input_path in sorted(device.glob("temp*_input")):
            stem = input_path.name.removesuffix("_input")
            temperature = _temperature_c(_read(input_path))
            if temperature is None:
                continue
            label = _read(device / f"{stem}_label") or stem
            sensors.append({
                "chip": chip,
                "label": label,
                "temperature_c": temperature,
                "source": f"hwmon:{chip}:{label}",
            })
    return sensors


def _cpu_sensor(sensors: list[dict[str, Any]]) -> dict[str, Any]:
    candidates = [
        sensor for sensor in sensors
        if sensor["chip"] in CPU_HWMON_PRIORITY
    ]
    if not candidates:
        return {"available": False, "reason": "no CPU hwmon temperature"}

    def priority(sensor: dict[str, Any]) -> tuple[int, int, str]:
        label = str(sensor["label"]).casefold()
        preferred_label = label == "tctl" or label.startswith("package id")
        return (
            CPU_HWMON_PRIORITY[str(sensor["chip"])],
            0 if preferred_label else 1,
            label,
        )

    return {"available": True, **min(candidates, key=priority)}


def _hwmon_gpu_sensors(
    sensors: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    return [
        {"available": True, **sensor}
        for sensor in sensors
        if sensor["chip"] in GPU_HWMON_NAMES
    ]


def _nvidia_status() -> dict[str, Any]:
    status = _run([
        "nvidia-smi",
        "--query-gpu=name,pci.bus_id,display_active,pstate,power.draw,"
        "power.limit,enforced.power.limit,temperature.gpu",
        "--format=csv,noheader,nounits",
    ])
    gpus = []
    if status.get("available"):
        for line in str(status.get("stdout") or "").splitlines():
            fields = [field.strip() for field in line.split(",")]
            if len(fields) != 8:
                continue
            try:
                temperature = float(fields[7])
            except ValueError:
                continue
            if not -20.0 <= temperature <= 150.0:
                continue
            try:
                power = float(fields[4])
            except ValueError:
                power = None
            gpus.append({
                "available": True,
                "chip": "nvidia",
                "label": fields[0],
                "pci_bus_id": fields[1],
                "temperature_c": round(temperature, 3),
                "power_draw_w": power if power is not None and 0 <= power < float("inf") else None,
                "source": "nvidia-smi",
            })
    status["gpus"] = gpus
    if gpus:
        status["temperature_c"] = gpus[0]["temperature_c"]
    return status


def _thermal_status(nvidia: dict[str, Any], *, sample_nvidia: bool = True) -> dict[str, Any]:
    sensors = _hwmon_temperature_sensors(sample_nvidia=sample_nvidia)
    hwmon_gpus = _hwmon_gpu_sensors(sensors)
    nvidia_gpus = nvidia.get("gpus")
    nvidia_gpus = nvidia_gpus if isinstance(nvidia_gpus, list) else []
    gpus = [*nvidia_gpus, *hwmon_gpus]
    return {
        "available": bool(sensors or gpus),
        "cpu": _cpu_sensor(sensors),
        "gpu": gpus[0] if gpus else {
            "available": False,
            "reason": "no readable GPU temperature",
        },
        "gpus": gpus,
        "sensors": sensors,
    }


def read_dmi_identity() -> dict[str, str | None]:
    return {name: _read(DMI_ROOT / name) for name in EXPECTED_DMI}


def machine_status(actual: dict[str, str | None] | None = None) -> dict[str, Any]:
    if actual is None:
        actual = read_dmi_identity()
    mismatches = {
        name: {"expected": expected, "actual": actual[name]}
        for name, expected in EXPECTED_DMI.items()
        if actual[name] != expected
    }
    driver = INOU_ROOT / "physical_node" / "driver"
    if not driver.is_symlink():
        driver = INOU_ROOT / "driver"
    return {
        "expected": EXPECTED_DMI,
        "actual": actual,
        "exact_match": not mismatches,
        "readonly_match": not mismatches,
        "co_profile_match": not mismatches,
        "mismatches": mismatches,
        "acpi": {
            "inou_present": INOU_ROOT.exists(),
            "status": _read(INOU_ROOT / "status"),
            "driver_bound": driver.is_symlink(),
            "driver": os.path.basename(os.path.realpath(driver))
            if driver.is_symlink() else None,
        },
    }


def _cpu_epp() -> dict[str, Any]:
    policies: dict[str, str] = {}
    for path in sorted(Path("/sys/devices/system/cpu/cpufreq").glob(
            "policy*/energy_performance_preference")):
        value = _read(path)
        if value is not None:
            policies[path.parent.name] = value
    return {"available": bool(policies), "policies": policies,
            "values": sorted(set(policies.values()))}


def _battery(root: Path = Path("/sys/class/power_supply")) -> dict[str, Any]:
    batteries = []
    power_sources = []
    for supply in sorted(root.glob("*")):
        kind = _read(supply / "type")
        if kind in ("Mains", "USB", "USB_C", "USB_PD", "USB_PD_DRP", "Wireless"):
            power_sources.append({"name": supply.name, "type": kind,
                                  "online": _read(supply / "online")})
        if kind != "Battery":
            continue
        batteries.append({
            "name": supply.name,
            "status": _read(supply / "status"),
            "capacity_percent": _read(supply / "capacity"),
            # Standard power_supply ABI uses micro-units. Missing stays unknown.
            **{field: _read(supply / field) for field in (
                "present", "current_now", "power_now", "voltage_now",
                "energy_now", "energy_full", "energy_full_design",
                "charge_now", "charge_full", "charge_full_design", "cycle_count",
            )},
            "charge_control_start_threshold":
                _read(supply / "charge_control_start_threshold"),
            "charge_control_end_threshold":
                _read(supply / "charge_control_end_threshold"),
        })
    return {"available": bool(batteries), "batteries": batteries,
            "power_sources": power_sources}


def drm_topology() -> dict[str, Any]:
    cards = []
    drm_root = Path("/sys/class/drm")
    for card in sorted(drm_root.glob("card[0-9]*")):
        if "-" in card.name or not card.is_dir():
            continue
        device = card / "device"
        connectors = []
        for connector in sorted(drm_root.glob(f"{card.name}-*")):
            status = _read(connector / "status")
            if status is not None:
                connectors.append({"name": connector.name, "status": status})
        cards.append({
            "name": card.name,
            "pci_address": Path(device.resolve()).name if device.exists() else None,
            "vendor": _read(device / "vendor"),
            "device": _read(device / "device"),
            "boot_vga": _read(device / "boot_vga"),
            "runtime_status": _read(device / "power" / "runtime_status"),
            "connectors": connectors,
        })
    return {"available": bool(cards), "cards": cards}


def _standard_devices() -> dict[str, Any]:
    wifi = []
    for interface in sorted(Path("/sys/class/net").glob("*")):
        if not (interface / "wireless").exists():
            continue
        wifi.append({
            "name": interface.name,
            "operstate": _read(interface / "operstate"),
            "carrier": _read(interface / "carrier"),
        })

    bluetooth = [
        {"name": device.name}
        for device in sorted(Path("/sys/class/bluetooth").glob("hci*"))
    ]
    cameras = [
        {"name": device.name, "product": _read(device / "name")}
        for device in sorted(Path("/sys/class/video4linux").glob("video*"))
    ]

    input_devices = []
    for event in sorted(Path("/sys/class/input").glob("event*")):
        name = _read(event / "device" / "name")
        if name:
            input_devices.append({"event": event.name, "name": name})
    touchpads = [
        item for item in input_devices if "touchpad" in item["name"].lower()
    ]
    keyboards = [
        item for item in input_devices if "keyboard" in item["name"].lower()
    ]

    rfkill = []
    for radio in sorted(Path("/sys/class/rfkill").glob("rfkill*")):
        rfkill.append({
            "name": _read(radio / "name"),
            "type": _read(radio / "type"),
            "soft_blocked": _read(radio / "soft") == "1",
            "hard_blocked": _read(radio / "hard") == "1",
        })

    return {
        "wifi": {"available": bool(wifi), "interfaces": wifi},
        "bluetooth": {"available": bool(bluetooth), "controllers": bluetooth},
        "camera": {"available": bool(cameras), "devices": cameras},
        "touchpad": {"available": bool(touchpads), "devices": touchpads},
        "keyboard": {"available": bool(keyboards), "devices": keyboards},
        "uinput": {"available": Path("/sys/class/misc/uinput").exists()},
        "rfkill": rfkill,
    }


CPU_PACKAGE_ZONE = Path("/sys/class/powercap/intel-rapl:0")


def _package_energy() -> tuple[int, float] | None:
    if _read(CPU_PACKAGE_ZONE / "name") != "package-0":
        return None
    energy = _read_int(CPU_PACKAGE_ZONE / "energy_uj")
    if energy is None or energy < 0:
        return None
    return energy, time.monotonic()


def _package_power(start, end) -> float | None:
    if start is None or end is None:
        return None
    elapsed = end[1] - start[1]
    delta = end[0] - start[0]
    # Drop counter resets/wraps and windows too short for the energy counter.
    if elapsed < 0.01 or delta < 0:
        return None
    return round(delta / (elapsed * 1_000_000), 2)


def standard_linux_status(*, firmware_mode: str | None = None,
                          probe_nvidia: bool = False) -> dict[str, Any]:
    energy_start = _package_energy()
    topology = drm_topology()
    runtime_pm = nvidia_runtime_pm_status()
    # EFI can be staged before reboot. Poll only if the running NVIDIA boot
    # card actually owns the internal display, and no other NVIDIA GPU would
    # be queried. On Hybrid, even polling an active GPU can keep it awake.
    cards = topology["cards"]
    direct = firmware_mode == "dgpu" and len(runtime_pm["gpus"]) == 1 and any(
        card["vendor"] == "0x10de" and card["boot_vga"] == "1" and any(
            "-eDP-" in connector["name"] and connector["status"] == "connected"
            for connector in card["connectors"]
        ) for card in cards
    )
    sample_nvidia = probe_nvidia or direct
    passive = {"available": False, "reason": "background NVIDIA telemetry is disabled to allow runtime suspend",
               "skipped": True}
    nvidia = _nvidia_status() if sample_nvidia else {**passive, "gpus": []}
    status = {
        "cpu_epp": _cpu_epp(),
        "power_profile": _run(["powerprofilesctl", "get"]),
        "battery": _battery(),
        "drm_topology": topology,
        "display_color": collect_display_color_status(),
        "devices": _standard_devices(),
        "thermal": _thermal_status(nvidia, sample_nvidia=sample_nvidia),
        "nvidia": nvidia,
        "nvidia_runtime_pm": runtime_pm,
        "nvidia_target_temperature_support": _run([
            "nvidia-smi", "-q", "-d", "SUPPORTED_GPU_TARGET_TEMP",
        ]) if sample_nvidia else dict(passive),
        "nvidia_temperature_limits": _run([
            "nvidia-smi",
            "--query-gpu=name,temperature.gpu,temperature.gpu.tlimit",
            "--format=csv,noheader,nounits",
        ]) if sample_nvidia else dict(passive),
    }
    status["cpu_package_power_w"] = _package_power(energy_start, _package_energy())
    return status


def backend_status() -> dict[str, Any]:
    if not Path(DEVICE_PATH).exists():
        return {"available": False, "path": DEVICE_PATH,
                "reason": "kernel backend is not loaded"}
    try:
        with Backend() as backend:
            snapshot = snapshot_dict(backend.snapshot())
            try:
                igpu_eco = {
                    "available": True,
                    **igpu_eco_state_dict(backend.igpu_eco_state()),
                }
            except (OSError, RuntimeError) as error:
                igpu_eco = {"available": False, "reason": str(error)}
            igpu_eco["read_supported"] = bool(
                int(snapshot.get("supported", 0)) & SUPPORT_IGPU_ECO_READ
            )
            igpu_eco["write_supported"] = bool(
                igpu_eco.get("supported") and igpu_eco.get("support_raw") == 0x55
            )
            igpu_eco["write_backend_exposed"] = bool(
                igpu_eco["write_supported"] and
                int(snapshot.get("supported", 0)) & SUPPORT_IGPU_ECO_WRITE
            )
            igpu_eco["write_gate_open"] = bool(
                igpu_eco["write_backend_exposed"] and IGPU_ECO_TEST_PARAM.is_file() and
                not snapshot.get("writes_enabled")
            )
            return {
                "available": True,
                "path": DEVICE_PATH,
                "lease_state": _read(LEASE_STATE_PATH),
                "screen_flip_hotkey": _read(SCREEN_FLIP_STATE_PATH),
                "screen_flip_last_payload": _read(
                    SCREEN_FLIP_LAST_PAYLOAD_PATH
                ),
                "screen_flip_candidate_b0_count": _read_int(
                    SCREEN_FLIP_CANDIDATE_B0_COUNT_PATH
                ),
                "snapshot": snapshot,
                "igpu_eco": igpu_eco,
            }
    except OSError as error:
        return {"available": False, "path": DEVICE_PATH,
                "reason": f"{error.strerror} (errno {error.errno})"}


def feature_matrix(machine: dict[str, Any], backend: dict[str, Any],
                   firmware: dict[str, Any],
                   standard: dict[str, Any] | None = None,
                   profile_sync: dict[str, Any] | None = None) -> dict[str, Any]:
    exact = bool(machine["exact_match"])
    platform_read = exact and bool(backend["available"])
    writes = platform_read and bool(backend.get("snapshot", {}).get("writes_enabled"))
    target_temp = (standard or {}).get(
        "nvidia_target_temperature_support", {}
    )
    target_temp_stdout = str(target_temp.get("stdout", ""))
    if target_temp.get("available") and target_temp_stdout.count("N/A") >= 2:
        nvidia_temperature_tail = (
            "unavailable-driver-confirmed-no-target-temperature-endpoint"
        )
    elif target_temp.get("available"):
        nvidia_temperature_tail = "unavailable-endpoint-needs-validation"
    elif target_temp.get("skipped"):
        nvidia_temperature_tail = "unavailable-background-query-skipped"
    else:
        nvidia_temperature_tail = "unavailable-support-query-failed"
    display_color = (standard or {}).get("display_color", {})
    color_backend = display_color.get("backend", {})
    color_device = display_color.get("device") or {}
    if color_backend.get("available") and color_device.get("matches_oem_panel"):
        active_oem_profile = display_color.get("active_oem_profile")
        if active_oem_profile in ("default", "srgb"):
            display_color_capability = (
                f"read-only-colord-oem-{active_oem_profile}-active-no-apply"
            )
        elif display_color.get("active_profile_readback"):
            display_color_capability = (
                "read-only-colord-device-ready-oem-profile-association-pending"
            )
        else:
            display_color_capability = (
                "read-only-colord-device-ready-default-profile-readback-unavailable"
            )
    elif color_backend.get("available"):
        display_color_capability = "blocked-colord-internal-panel-mismatch"
    else:
        display_color_capability = "unavailable-standard-linux-colord-backend"
    igpu_backend = backend.get("igpu_eco", {})
    igpu_snapshot = backend.get("snapshot", {})
    igpu_read = bool(
        platform_read and igpu_backend.get("available") and
        int(igpu_snapshot.get("supported", 0)) & SUPPORT_IGPU_ECO_READ
    )
    igpu_write_supported = bool(
        igpu_read and igpu_backend.get("supported") and
        igpu_backend.get("support_raw") == 0x55
    )
    igpu_mux_ready = bool(
        firmware.get("available") and
        firmware.get("mux", {}).get("known_value") and
        firmware.get("mux", {}).get("mode") == "hybrid"
    )
    igpu_write_gate = bool(
        igpu_write_supported and igpu_backend.get("write_gate_open") and igpu_mux_ready
    )
    input_key_state_read = bool(
        platform_read and
        int(igpu_snapshot.get("supported", 0)) & SUPPORT_INPUT_KEY_STATE
    )
    input_key_write_backend = bool(
        input_key_state_read and
        int(igpu_snapshot.get("supported", 0)) & SUPPORT_INPUT_KEY_WRITE
    )
    copilot_key_transaction = (
        "experimental-lease-firmware-transaction-validated"
        if input_key_write_backend and writes else
        "implemented-write-gated-firmware-transaction-validated"
        if input_key_write_backend else
        "linux-transaction-unavailable"
    )
    win_key_transaction = (
        "experimental-lease-validated" if input_key_write_backend and writes else
        "implemented-write-gated-validated" if input_key_write_backend else
        "linux-transaction-unavailable"
    )
    fn_key_transaction = (
        "experimental-lease-validated" if input_key_write_backend and writes else
        "implemented-write-gated-validated" if input_key_write_backend else
        "linux-transaction-unavailable"
    )
    daily_kernel_ready = bool(platform_read and int(igpu_snapshot.get("supported", 0)) & SUPPORT_DAILY_CONTROLS)
    daily_performance_ready = bool(daily_kernel_ready and int(igpu_snapshot.get("supported", 0)) & SUPPORT_DAILY_PERFORMANCE)
    daily_power_ready = bool(daily_kernel_ready and int(igpu_snapshot.get("supported", 0)) & SUPPORT_DAILY_POWER)
    if daily_kernel_ready:
        win_key_transaction = fn_key_transaction = "daily-commit-kernel-ready-query-settings-service"
    devices = (standard or {}).get("devices", {})
    wifi_detected = bool(devices.get("wifi", {}).get("available"))
    bluetooth_detected = bool(devices.get("bluetooth", {}).get("available"))
    camera_detected = bool(devices.get("camera", {}).get("available"))
    touchpad_detected = bool(devices.get("touchpad", {}).get("available"))
    keyboard_detected = bool(devices.get("keyboard", {}).get("available"))
    uinput_detected = bool(devices.get("uinput", {}).get("available"))
    keyboard_controls = "user-session-owner-status-not-collected-by-system-service"
    logo_controls = (
        "daily-commit-kernel-ready-query-settings-service" if daily_kernel_ready else
        "experimental-lease-gui-broker-pending" if writes else
        "read-only-gui-broker-pending" if platform_read else "unavailable"
    )
    screen_flip_state = str(backend.get("screen_flip_hotkey") or "unavailable")
    if screen_flip_state in ("daily-f13", "daily-f19"):
        screen_flip_capability = "available"
    elif screen_flip_state == "active":
        screen_flip_capability = (
            "blocked-unsafe-shared-wmi-owner-active-suppresses-oem-"
            "performance-key-disable-required"
        )
    elif screen_flip_state == "disabled":
        screen_flip_capability = (
            "blocked-shared-wmi-owner-conflict-production-handler-"
            "intentionally-disabled-oem-performance-key-preserved"
        )
    else:
        screen_flip_capability = (
            "unavailable-screen-rotation-handler-state-unknown"
        )
    sync = profile_sync or {}
    if sync.get("legacy_conflicts"):
        sync_capability = "blocked-legacy-profile-sync-conflict"
    elif sync.get("follow_hardware") is False:
        sync_capability = "available-via-standard-linux-interfaces"
    elif (sync.get("running") and sync.get("baseline_established") and
          not sync.get("last_error")):
        sync_capability = "available-integrated-physical-key-sync-active"
    elif sync.get("running") and not sync.get("last_error"):
        sync_capability = (
            "available-integrated-physical-key-sync-initializing-no-write"
        )
    elif sync.get("enabled"):
        sync_capability = "blocked-integrated-profile-sync-not-ready"
    else:
        sync_capability = "available-via-standard-linux-interfaces"
    return {
        "software_performance_profile": sync_capability,
        "standard_hardware_monitoring": "available",
        "cpu_curve_optimizer": "available" if machine.get("co_profile_match") and CO_HELPER.is_file() else "unavailable",
        "candidate_oem_sensors": "read-only-needs-cross-validation"
        if platform_read else "unavailable",
        "custom_cpu_power": "experimental-lease" if writes else "read-only" if platform_read else "unavailable",
        "custom_gate": "experimental-lease" if writes else
        "read-only" if platform_read else "unavailable",
        "custom_gpu_ctgp_dynamic_boost":
            "experimental-lease" if writes else
            "read-only" if platform_read else "unavailable",
        "custom_fan_curve": "experimental-lease" if writes else "read-only" if platform_read else "unavailable",
        "nvidia_clock_offsets":
            "nvml-core-shared-pstate-verified-memory-write-pending",
        "turbo_gpu_oc":
            "userspace-oem-p0-fixed-0-or-150-blocked-all-levels-deferred-xorg-coolbits",
        "fixed_oem_modes_ec":
            "daily-commit-kernel-ready-query-settings-service" if daily_performance_ready else
            "experimental-lease" if writes else
            "read-only" if platform_read else "unavailable",
        "fixed_oem_modes_nvidia_tail": nvidia_temperature_tail,
        "display_color_calibration": display_color_capability,
        "fan_boost": "daily-commit-kernel-ready-query-settings-service" if daily_performance_ready else
        "experimental-lease-missing-oem-auto-revocation"
        if writes else "read-only" if platform_read else "unavailable",
        "restore_default_fan": "daily-kernel-ready" if daily_kernel_ready and (
            int(igpu_snapshot.get("supported", 0)) & SUPPORT_DAILY_FAN_RESTORE) else "experimental-lease"
        if writes else "write-gated" if platform_read else "unavailable",
        "mux": (
            "next-boot-controls-installed" if machine.get("exact_match") and
            int(igpu_snapshot.get("supported", 0)) & SUPPORT_MUX_WAKE_DGPU and
            Path("/usr/libexec/mechrevo-control-center-mux").is_file()
            else "read-only-next-boot-controls-unavailable"
        ) if firmware.get("available") and firmware.get("mux", {}).get("known_value")
        else "unavailable-pending-firmware-endpoint",
        "igpu_eco_read": "available" if igpu_read else "unavailable",
        "nvidia_runtime_pm": "available"
        if (standard or {}).get("nvidia_runtime_pm", {}).get("available") else "unavailable",
        "igpu_eco_write": (
            "experimental-lease-unvalidated" if igpu_write_gate else
            "blocked-mux-hybrid-prerequisite-not-verified"
            if igpu_write_supported and not igpu_mux_ready else
            "supported-write-gated" if igpu_write_supported else
            "unavailable-or-oem-unsupported"
        ),
        "igpu_eco_write_gate": "open" if igpu_write_gate else "closed",
        "igpu_eco": (
            "experimental-lease-unvalidated" if igpu_write_gate else
            "blocked-mux-hybrid-prerequisite-not-verified"
            if igpu_write_supported and not igpu_mux_ready else
            "supported-write-gated" if igpu_write_supported else
            "firmware-state-readable-write-unsupported" if igpu_read else
            "unavailable-pending-read-backend"
        ),
        "battery_three_modes":
            "read-only-write-blocked-unknown-threshold-transaction"
            if platform_read else "unavailable",
        "deep_sleep": "unavailable-pending-firmware-endpoint",
        "shutdown_usb":
            "daily-commit-kernel-ready-query-settings-service"
            if daily_power_ready and int(igpu_snapshot.get("supported", 0)) & SUPPORT_USB_CHARGER_READ else
            "read-only-accepted-ec-protocol-daily-control-gated"
            if platform_read else "unavailable",
        "ac_recovery":
            "daily-commit-kernel-ready-query-settings-service"
            if daily_power_ready and int(igpu_snapshot.get("supported", 0)) & SUPPORT_AC_RECOVERY_READ else
            "read-only-oem-bios-backend-not-support-accepted-ec-fallback-daily-control-gated"
            if platform_read else "unavailable",
        "lid_logo": "experimental-lease" if writes else
        "read-only" if platform_read else "unavailable",
        "keyboard_light": "user-session-owner-status-not-collected-by-system-service",
        "lighting_idle_timer":
            "unavailable-oem-seconds-known-timeout-and-wake-validation-pending",
        "keyboard_light_effect": keyboard_controls,
        "keyboard_light_brightness": keyboard_controls,
        "keyboard_light_speed": keyboard_controls,
        "keyboard_gaming_palette":
            "user-session-owner-four-oem-slots-write-unvalidated",
        "lid_logo_effect": logo_controls,
        "lid_logo_brightness": logo_controls,
        "lid_logo_speed": "unavailable-firmware-paced-no-adjustable-speed-endpoint",
        "system_wifi_radio":
            "standard-linux-device-detected-session-policy-permissions-not-collected"
            if wifi_detected else "unavailable-no-linux-device-detected",
        "system_bluetooth_radio":
            "standard-linux-device-detected-session-policy-permissions-not-collected"
            if bluetooth_detected else "unavailable-no-linux-device-detected",
        "input_touchpad":
            "gnome-session-touchpad-policy-oem-actuator-unresolved"
            if touchpad_detected else "unavailable-no-linux-device-detected",
        "system_webcam":
            ("firmware-webcam-enabled" if igpu_snapshot["webcam_enabled"] else "firmware-webcam-disabled")
            if type(igpu_snapshot.get("webcam_enabled")) is bool else "standard-linux-v4l2-detected"
            if camera_detected else "unavailable-no-linux-device-detected",
        "input_touchpad_hotkey":
            "unavailable-partial-oem-evidence-no-authoritative-readback",
        "input_windows_key_lock":
            "firmware-state-readable-"
            f"{'locked' if igpu_snapshot.get('win_key_locked') else 'unlocked'}-"
            f"{win_key_transaction}"
            if input_key_state_read else
            "standard-linux-keyboard-detected-oem-trigger-recovered-"
            "linux-transaction-validated-on-target-machine"
            if keyboard_detected else "unavailable-no-linux-device-detected",
        "system_function_key_osd":
            "session-fn-win-notifications-available-no-standalone-overlay",
        "input_fn_key_lock":
            "firmware-state-readable-"
            f"{'enabled' if igpu_snapshot.get('fn_key_enabled') else 'disabled'}-"
            f"{fn_key_transaction}"
            if input_key_state_read else
            "unavailable-oem-ec-known-write-not-integrated",
        "input_copilot_key_lock":
            "temporarily-considered-software-feature-firmware-state-readable-"
            f"{'locked' if igpu_snapshot.get('copilot_key_locked') else 'unlocked'}-"
            "linux-physical-effect-not-observed-"
            f"{copilot_key_transaction}"
            if input_key_state_read else
            "temporarily-considered-software-feature-"
            "unavailable-no-linux-firmware-effect",
        "input_screen_rotation_hotkey":
            screen_flip_capability,
        "input_keyboard_remapping":
            "standard-linux-uinput-detected-integration-pending"
            if keyboard_detected and uinput_detected else
            "unavailable-pending-linux-input-integration",
    }


def collect_status(
    *, profile_sync_status: dict[str, Any] | None = None, probe_nvidia: bool = False,
    legacy_conflicts: list[dict[str, Any]] | None = None,
    dmi_identity: dict[str, str | None] | None = None,
) -> dict[str, Any]:
    machine = machine_status(dmi_identity)
    backend = backend_status()
    firmware = oem_magic_status()
    mux = firmware.get("mux", {})
    standard = standard_linux_status(
        firmware_mode=mux.get("mode") if firmware.get("available") and mux.get("known_value") else None,
        probe_nvidia=probe_nvidia,
    )
    sync_processes = legacy_sync_processes() if legacy_conflicts is None else legacy_conflicts
    profile_sync = dict(profile_sync_status or {
        "schema_version": 2,
        "owner": "mechrevo-control-center-system-service",
        "enabled": False,
        "running": False,
        "scope": "read EC 0x0751; synchronize power-profiles-daemon only",
        "ec_write_capability": False,
        "baseline_established": False,
        "last_error": None,
    })
    profile_sync["legacy_conflicts"] = sync_processes
    return {
        "machine": machine,
        "backend": backend,
        "oem_firmware": firmware,
        "standard_linux": standard,
        "physical_key_profile_sync": {
            **profile_sync,
            "observed_machine_mapping": {
                name: dict(values)
                for name, values in PHYSICAL_KEY_OBSERVED_MAPPING.items()
            },
            "decode_mask": "0x90 (EC 0x751 bits 7 and 4; bit 5 is ignored)",
        },
        "features": feature_matrix(
            machine, backend, firmware, standard, profile_sync
        ),
        "capability_catalog": capability_catalog(),
    }
