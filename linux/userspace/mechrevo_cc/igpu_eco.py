"""Verified iGPU Eco command encoding and guarded preflight plans."""

from __future__ import annotations

import hashlib
import os
import re
import struct
from functools import lru_cache
from pathlib import Path
from typing import Any


IGPU_ECO_WMI_GROUP = 0x0300
IGPU_ECO_TEST_PARAM = Path("/sys/module/mechrevo_canglong16x/parameters/enable_igpu_eco_test")
IGPU_ECO_SELECTORS = {
    "off": 0,
    "on": 1,
    "status": 2,
    "support": 3,
}
IGPU_ECO_EXPECTED_POWER = {
    "off": "on",
    "on": "off",
}


class IgpuEcoPlanError(ValueError):
    """An iGPU Eco target or policy input is invalid."""


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return None


def _driver_name(device: Path) -> str | None:
    driver = device / "driver"
    try:
        return driver.resolve(strict=True).name
    except OSError:
        return None


def _nvidia_gpu_devices(sys_root: Path) -> list[Path]:
    devices = sys_root / "bus" / "pci" / "devices"
    result = []
    for device in sorted(devices.glob("*")):
        vendor = _read(device / "vendor")
        class_code = _read(device / "class")
        if vendor is not None and vendor.lower() == "0x10de" and \
                class_code is not None and class_code.lower().startswith("0x03"):
            result.append(device)
    return result


def _pci_function(device: Path) -> dict[str, str | None]:
    return {
        "pci_address": device.name,
        "class": _read(device / "class"),
        "driver": _driver_name(device),
        "runtime_control": _read(device / "power" / "control"),
        "runtime_active_ms": _read(device / "power" / "runtime_active_time"),
        "runtime_suspended_ms": _read(device / "power" / "runtime_suspended_time"),
        "runtime_status": _read(device / "power" / "runtime_status"),
        "power_state": _read(device / "power_state"),
    }


def _slot_functions(gpu: Path) -> list[dict[str, str | None]]:
    slot = gpu.name.rsplit(".", 1)[0]
    return [_pci_function(device) for device in sorted(gpu.parent.glob(f"{slot}.*"))]


@lru_cache(maxsize=1)
def _rtd3_table(path: Path) -> str:
    """Identify the running notification pattern once per boot of the broker."""
    try:
        data = path.read_bytes()
    except OSError:
        return "unavailable"
    if (len(data) < 36 or data[:4] != b"DSDT" or len(data) != int.from_bytes(data[4:8], "little")
            or sum(data) % 256):
        return "unknown"
    if hashlib.sha256(data).hexdigest() == "51ece4bc391c6ba594dca6f3a2818bc19e026639e17a4dd50fa5b35cc69016f7":
        return "legacy-override"
    q9e = b"\x14\x1c_Q9E\x00\x70\x0a\x9eDBG8\x86^^^.GPP0PEGP\x0a\xc0"
    platform = b"\x86NPCF\x0a\xc0"
    pegp = b"\x86^^/\x03PCI0GPP0PEGP\x0a\xc5"
    revision = int.from_bytes(data[24:28], "little")
    if data[10:24] == b"ALASKAA M I \x00\x00" and data.count(q9e) == 1:
        if revision == 0x01072009 and data.count(platform + pegp) == 3:
            return "mro57-c5"
        if revision == 0x01072013 and pegp not in data and data.count(platform + b"\xa3" * len(pegp)) == 3:
            return "mro57-filtered"
    return "unknown"


def nvidia_runtime_pm_status(sys_root: Path = Path("/sys")) -> dict[str, Any]:
    """Read the PCI core's cached status without opening any GPU device."""
    gpus = []
    for gpu in _nvidia_gpu_devices(sys_root):
        functions = _slot_functions(gpu)
        primary = next((f for f in functions if f["pci_address"] == gpu.name), {})
        if functions and all(f["runtime_status"] == "suspended" and
                             f["power_state"] == "D3cold" for f in functions):
            state = "d3cold"
        elif primary.get("runtime_status") == "active" and primary.get("power_state") == "D0":
            state = "active"
        else:
            state = "unconfirmed"
        gpus.append({"pci_address": gpu.name, "state": state, "functions": functions,
                     "auto": bool(functions) and all(f["runtime_control"] == "auto" for f in functions)})
    return {"source": "linux-pci-runtime-pm", "available": bool(gpus), "gpus": gpus,
            "dsdt": _rtd3_table(sys_root / "firmware/acpi/tables/DSDT")}


def _gpu_drm_state(gpu: Path, sys_root: Path) -> tuple[list[str], list[dict[str, str]]]:
    drm = gpu / "drm"
    nodes = sorted(entry.name for entry in drm.glob("*") if "-" not in entry.name)
    cards = [name for name in nodes if name.startswith("card")]
    connectors = []
    class_drm = sys_root / "class" / "drm"
    for card in cards:
        for connector in sorted(class_drm.glob(f"{card}-*")):
            status = _read(connector / "status")
            if status is not None:
                connectors.append({"name": connector.name, "status": status})
    return nodes, connectors


def _internal_panel_route(sys_root: Path) -> dict[str, Any]:
    """EFI can be staged before a reboot; use the running DRM topology here."""
    panels = []
    for connector in sorted((sys_root / "class/drm").glob("card*-eDP-*")):
        if _read(connector / "status") != "connected":
            continue
        card = connector.name.split("-", 1)[0]
        device = connector.parent / card / "device"
        panels.append({"connector": connector.name, "vendor": _read(device / "vendor"),
                       "boot_vga": _read(device / "boot_vga")})
    amd_primary = bool(panels) and all(
        panel["vendor"] == "0x1002" and panel["boot_vga"] == "1" for panel in panels
    )
    return {"connected_edp": panels, "amd_primary_verified": amd_primary}


def igpu_eco_transition_corroboration(
    expected_power: str,
    *,
    sys_root: Path = Path("/sys"),
    original_functions: dict[str, str | None] | None = None,
) -> dict[str, Any]:
    """Corroborate WMBC state with the live NVIDIA PCI/DRM topology.

    The OEM selector reports firmware state, not physical power. This second
    check requires positive, settled PCI evidence and includes sibling functions.
    Device disappearance alone remains inconclusive.
    """
    if expected_power not in ("on", "off"):
        raise IgpuEcoPlanError(f"unknown expected dGPU power: {expected_power}")
    records = []
    connected = []
    for gpu in _nvidia_gpu_devices(sys_root):
        _nodes, connectors = _gpu_drm_state(gpu, sys_root)
        record = {
            "pci_address": gpu.name,
            "driver": _driver_name(gpu),
            "runtime_status": _read(gpu / "power" / "runtime_status"),
            "power_state": _read(gpu / "power_state"),
            "slot_functions": _slot_functions(gpu),
            "connectors": connectors,
        }
        records.append(record)
        connected.extend(
            connector["name"] for connector in connectors
            if connector["status"] == "connected"
        )
    active = [
        record for record in records
        if record["driver"] == "nvidia" and
        record["runtime_status"] == "active" and record["power_state"] == "D0"
    ]
    functions = {f["pci_address"]: f for record in records for f in record["slot_functions"]}
    # ACPI eject may hide the display function while leaving another function
    # of the original slot present, so retain evidence from those addresses.
    for address in (original_functions or {}).keys() - functions.keys():
        device = sys_root / "bus/pci/devices" / address
        if device.is_dir():
            functions[address] = _pci_function(device)
    observed_functions = {address: f["driver"] for address, f in functions.items()}
    same_functions = original_functions is None or observed_functions.keys() == original_functions.keys()
    if expected_power == "off":
        # Device disappearance and an in-flight transition are not positive
        # evidence. Audio/USB functions in the same slot must settle too.
        passed = bool(records) and same_functions and not connected and all(
            function["runtime_status"] == "suspended"
            and function["power_state"] == "D3cold"
            for record in records for function in record["slot_functions"]
        ) and all(record["slot_functions"] for record in records)
        reason = None if passed else (
            "dGPU-off requires the original PCI functions, all suspended in D3cold, and no connected connector"
        )
        observation = ("pci-functions-not-enumerated" if not functions else
                       "pci-functions-changed" if not same_functions else
                       "pci-d3cold" if passed else "pci-off-unconfirmed")
    else:
        drivers_restored = original_functions is None or observed_functions == original_functions
        passed = bool(active) and drivers_restored
        reason = None if passed else (
            "NVIDIA dGPU is not active or the original PCI functions and drivers have not returned"
        )
        observation = "nvidia-active" if passed else "pci-restore-unconfirmed"
    return {
        "expected_dgpu_power": expected_power,
        "passed": passed,
        "observation": observation,
        "nvidia_gpus": records,
        "slot_functions": list(functions.values()),
        "active_nvidia_gpus": active,
        "connected_connectors": connected,
        "reason": reason,
        "evidence_scope": "PCI runtime/DRM corroboration; not a physical rail measurement",
        "physical_power_off_verified": False,
    }


def _relevant_device_nodes(drm_nodes: list[str], audio_cards: set[int], dev_root: Path) -> set[str]:
    nodes = {
        str(dev_root / "nvidia0"),
        str(dev_root / "nvidiactl"),
        str(dev_root / "nvidia-modeset"),
        str(dev_root / "nvidia-uvm"),
        str(dev_root / "nvidia-uvm-tools"),
    }
    nodes.update(str(dev_root / "dri" / name) for name in drm_nodes)
    for node in (dev_root / "snd").glob("*"):
        index = re.match(r"(?:controlC|hwC|pcmC|midiC)(\d+)(?:D|$)", node.name)
        if index and int(index[1]) in audio_cards:
            nodes.add(str(node))
    return nodes


def _process_device_users(
    proc_root: Path,
    device_nodes: set[str],
    *,
    euid: int,
) -> dict[str, Any]:
    users: dict[tuple[int, str], set[str]] = {}
    persistence = []
    unreadable_processes = set()

    for process in sorted(proc_root.glob("[0-9]*"), key=lambda path: int(path.name)):
        pid = int(process.name)
        comm = _read(process / "comm") or "unknown"
        if comm in ("nvidia-persistenced", "nvidia-persiste"):
            persistence.append({"pid": pid, "comm": comm})
        try:
            descriptors = list((process / "fd").iterdir())
        except (FileNotFoundError, ProcessLookupError):
            continue
        except OSError:
            unreadable_processes.add(pid)
            continue
        for descriptor in descriptors:
            try:
                target = os.readlink(descriptor)
            except (FileNotFoundError, ProcessLookupError):
                continue
            except OSError:
                unreadable_processes.add(pid)
                continue
            target = target.removesuffix(" (deleted)")
            if target in device_nodes:
                users.setdefault((pid, comm), set()).add(target)

    return {
        "complete": euid == 0 and proc_root.is_dir() and not unreadable_processes,
        "requires_root": euid != 0,
        "unreadable_process_count": len(unreadable_processes),
        "users": [
            {"pid": pid, "comm": comm, "device_nodes": sorted(nodes)}
            for (pid, comm), nodes in sorted(users.items())
        ],
        "persistence_processes": persistence,
    }


def collect_igpu_eco_preflight(
    resolved_target: str,
    *,
    mux_mode: str | None,
    machine_exact_match: bool,
    kernel_write_ready: bool = False,
    kernel_state: dict[str, Any] | None = None,
    sys_root: Path = Path("/sys"),
    proc_root: Path = Path("/proc"),
    dev_root: Path = Path("/dev"),
    euid: int | None = None,
    battery_policy: bool = False,
) -> dict[str, Any]:
    if resolved_target not in ("on", "off"):
        raise IgpuEcoPlanError(f"unknown resolved iGPU Eco target: {resolved_target}")

    gpus = _nvidia_gpu_devices(sys_root)
    gpu_records = []
    all_drm_nodes: list[str] = []
    audio_cards: set[int] = set()
    for gpu in gpus:
        drm_nodes, connectors = _gpu_drm_state(gpu, sys_root)
        all_drm_nodes.extend(drm_nodes)
        functions = _slot_functions(gpu)
        for function in functions:
            address = function["pci_address"]
            for sound in (gpu.parent / address / "sound").glob("card[0-9]*"):
                if sound.name[4:].isdecimal():
                    audio_cards.add(int(sound.name[4:]))
        gpu_records.append({
            "pci_address": gpu.name,
            "driver": _driver_name(gpu),
            "runtime_status": _read(gpu / "power" / "runtime_status"),
            "boot_vga": _read(gpu / "boot_vga"),
            "power_state": _read(gpu / "power_state"),
            "slot_functions": functions,
            "drm_nodes": drm_nodes,
            "connectors": connectors,
        })

    device_nodes = _relevant_device_nodes(all_drm_nodes, audio_cards, dev_root)
    process_state = _process_device_users(
        proc_root,
        device_nodes,
        euid=os.geteuid() if euid is None else euid,
    )
    blockers = []
    if not machine_exact_match:
        blockers.append("exact DMI/BIOS match failed")
    if mux_mode != "hybrid":
        blockers.append("OemDisplayMode is not verified as Hybrid")
    route = _internal_panel_route(sys_root)
    if not route["amd_primary_verified"]:
        blockers.append("the running internal display route is not confirmed on the AMD boot GPU")
    if resolved_target == "on" and len(gpu_records) != 1:
        blockers.append(
            f"expected exactly one NVIDIA display-class PCI function; found {len(gpu_records)}"
        )
    if resolved_target == "on" and any(
        gpu["driver"] != "nvidia" for gpu in gpu_records
    ):
        blockers.append("the NVIDIA display function is not bound to the nvidia driver")
    if resolved_target == "on":
        for gpu in gpu_records:
            active = gpu["runtime_status"] == "active" and gpu["power_state"] == "D0"
            asleep = gpu["runtime_status"] == "suspended" and gpu["power_state"] == "D3cold"
            if not active and not (battery_policy and asleep):
                blockers.append("the NVIDIA GPU has no active D0 baseline for the Eco test")
            if battery_policy:
                cards = [name for name in gpu["drm_nodes"] if re.fullmatch(r"card[0-9]+", name)]
                outputs = [
                    connector for card in cards
                    for connector in (sys_root / "class/drm").glob(f"{card}-*")
                ]
                if not outputs or any(_read(port / "status") != "disconnected" for port in outputs):
                    blockers.append("dGPU display route is active or unknown")
    if resolved_target == "off" and len(gpu_records) > 1:
        blockers.append(
            f"expected at most one NVIDIA display-class PCI function; found {len(gpu_records)}"
        )
    if any(
        function["driver"] == "vfio-pci"
        for gpu in gpu_records for function in gpu["slot_functions"]
    ):
        blockers.append("an NVIDIA slot function is bound to vfio-pci")
    if not process_state["complete"]:
        blockers.append("open NVIDIA/DRM device inspection is incomplete")
    if resolved_target == "on":
        if process_state["users"]:
            blockers.append("NVIDIA/DRM or dGPU audio device nodes have open users")
        if process_state["persistence_processes"]:
            blockers.append("nvidia-persistenced is running")
        connected = [
            connector["name"]
            for gpu in gpu_records for connector in gpu["connectors"]
            if connector["status"] == "connected"
        ]
        if connected:
            blockers.append("the NVIDIA GPU owns connected DRM connectors")
    if not kernel_write_ready:
        blockers.append("kernel iGPU Eco write gate is not ready")

    return {
        "scope": "read-only userspace quiescence checks",
        "resolved_target": resolved_target,
        "machine_exact_match": machine_exact_match,
        "mux_mode": mux_mode,
        "internal_display_route": route,
        "nvidia_gpus": gpu_records,
        "relevant_device_nodes": sorted(device_nodes),
        "open_device_inspection": process_state,
        "blockers": blockers,
        "userspace_quiescence_passed": not any(
            not blocker.startswith("kernel ") for blocker in blockers
        ),
        "kernel_write_ready": kernel_write_ready,
        "kernel_state": kernel_state,
        "apply_ready": not blockers,
        "implementation_notes": [
            "the kernel backend exposes named WMBC selectors 0/1 for writes and 2/3 for reads",
            "the kernel serializes the transition under the device mutex and restores the pre-write state on failure or lease end",
            "post-transition PCI/NVIDIA enumeration is still corroborative and must be checked by the caller",
        ],
        "notice": "read-only preflight; no ACPI, EC, PCI, NVIDIA, MUX, or power write was executed",
    }


def command_value(selector: int) -> int:
    if selector not in IGPU_ECO_SELECTORS.values():
        raise IgpuEcoPlanError(f"unknown iGPU Eco selector: {selector}")
    return (IGPU_ECO_WMI_GROUP << 32) | selector


def command_buffer(selector: int) -> bytes:
    return struct.pack("<II", selector, IGPU_ECO_WMI_GROUP)


def resolve_target(target: str, power_source: str | None) -> str:
    if target not in ("on", "off", "auto"):
        raise IgpuEcoPlanError(f"unknown iGPU Eco target: {target}")
    if target != "auto":
        return target
    if power_source not in ("ac", "dc"):
        raise IgpuEcoPlanError("iGPU Eco auto requires a known AC or DC source")
    return "off" if power_source == "ac" else "on"


def igpu_eco_plan(
    target: str,
    *,
    power_source: str | None,
    mux_mode: str | None,
) -> dict[str, Any]:
    resolved = resolve_target(target, power_source)
    selector = IGPU_ECO_SELECTORS[resolved]
    value = command_value(selector)
    buffer = command_buffer(selector)
    return {
        "target": target,
        "resolved_target": resolved,
        "power_source": power_source,
        "mux_mode": mux_mode,
        "preconditions_satisfied": mux_mode == "hybrid",
        "command": {
            "oem_method": "DefaultTool.WMIEC.GetSetULong(Data)",
            "linux_acpi_method": "\\_SB.AMW0.WMBC(0, 4, Buffer(8))",
            "selector": selector,
            "data_u64": f"0x{value:016x}",
            "buffer_hex": buffer.hex(" "),
            "aml_target": f"\\_SB.PCI0.SBRG.EC0.IGPS({selector})",
            "expected_dgpu_power": IGPU_ECO_EXPECTED_POWER[resolved],
        },
        "auto_policy": (
            "userspace AC/DC policy: AC resolves to Eco off (dGPU on); "
            "DC resolves to Eco on (dGPU off)"
            if target == "auto" else None
        ),
        "required_runtime_checks": [
            "MUX firmware state is Hybrid, never dGPU direct",
            "no NVIDIA DRM master, CUDA, NVENC, VFIO, persistence, or open device user",
            "no external display whose connector depends on the NVIDIA GPU",
            "the system is not suspending and the power source is stable",
            "read back selector 2 and corroborate PCI/NVIDIA state after the request",
        ],
        "blocked_apply_reasons": [
            "the recovered IGPS method ejects, powers, and re-enumerates the live NVIDIA device",
            "complete fd inspection requires root and an idle graphical session",
            "the first real transition and failure injection have not been validated on this machine",
        ],
        "notice": "dry-run only; no ACPI, EC, PCI, NVIDIA, MUX, or power write was executed",
    }
