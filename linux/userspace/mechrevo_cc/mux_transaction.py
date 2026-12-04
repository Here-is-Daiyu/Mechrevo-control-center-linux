"""The guarded MUX transaction used by both the installed helper and test runner."""
from __future__ import annotations

import datetime as dt
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import time

from .backend import Backend, SUPPORT_MUX_WAKE_DGPU, igpu_eco_state_dict, snapshot_dict
from .firmware import (OEM_MAGIC_PATH, decode_oem_magic, mux_door_status,
    mux_updated_raw, oem_magic_inode_flags_status, unlock_mux_door, write_mux_firmware)
from .mux_evidence import assess, capture, save
from .mux_switch import UPSTREAM_COMMIT

MODULE_NAME = "mechrevo_canglong16x"
PARAMETER_ROOT = Path(f"/sys/module/{MODULE_NAME}/parameters")
BACKEND_SYSFS_ROOT = Path("/sys/class/misc/mechrevo-canglong16x/device")


def run(command, *, timeout=40):
    try:
        result = subprocess.run(command, cwd="/", capture_output=True, text=True,
                                timeout=timeout, check=False,
                                env={"PATH": "/usr/bin:/usr/sbin:/bin:/sbin", "LC_ALL": "C"})
    except (OSError, subprocess.TimeoutExpired) as error:
        return dict(ok=False, returncode=None, stdout="", stderr=str(error))
    return dict(ok=result.returncode == 0, returncode=result.returncode,
                stdout=result.stdout, stderr=result.stderr)


def read_text(path):
    try:
        return path.read_text().strip()
    except (OSError, UnicodeError):
        return None


def state_snapshot():
    return {name: read_text(BACKEND_SYSFS_ROOT / name) for name in
            ("lease_state", "writes_enabled", "screen_flip_ap_present", "screen_flip_hotkey_state")}


def _current_power_source():
    online = []
    for supply in Path("/sys/class/power_supply").glob("*"):
        if read_text(supply / "type") in ("Mains", "USB", "USB_C", "USB_PD", "USB_PD_DRP", "Wireless"):
            value = read_text(supply / "online")
            if value in ("0", "1"):
                online.append(value == "1")
    return "ac" if any(online) else "dc" if online else None


BROKER = "mechrevo-control-center.service"
NVIDIA_SERVICES = ("nvidia-persistenced.service", "nvidia-powerd.service")
SERVICES = (BROKER, *NVIDIA_SERVICES)
PCI_RESCAN = Path("/sys/bus/pci/rescan")
LOCK = Path("/run/lock/mechrevo-mux-switch.lock")


def durable_json(case: Path, name: str, data: dict):
    with (case / name).open("x") as output:
        json.dump(data, output, ensure_ascii=False, indent=2)
        output.write("\n"); output.flush(); os.fsync(output.fileno())
    sync_dir(case)


def sync_dir(case: Path):
    fd = os.open(case, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def boot_environment() -> dict:
    source = _current_power_source()
    return {"ac_online": None if source is None else source == "ac",
            "reboot_available": shutil.which("systemctl") is not None}


def next_boot_preflight(target: str, raw: bytes, *, machine_exact_match: bool,
                        inode_flags: int | None, ac_online: bool | None, reboot_available: bool) -> dict:
    """The pending UEFI setting does not need an idle display stack.

    Record external power for diagnostics only. Keep this policy separate from
    the frozen legacy writer and Eco preflight.
    No driver unbind, display-route hot-switch or dGPU power-off is performed.
    """
    current = decode_oem_magic(raw)
    mux_updated_raw(target, raw)  # Validate the fixed layout and legal target.
    errors = []
    if not machine_exact_match:
        errors.append("exact DMI/BIOS match failed")
    if os.geteuid() != 0:
        errors.append("MUX EFI writes require root")
    if not reboot_available:
        errors.append("a system reboot mechanism is unavailable")
    if inode_flags is None:
        errors.append("OEM EFI inode flags could not be queried")
    return {"ready": not errors, "blockers": errors, "target": target,
            "current": current["mux"]["mode"], "change_required": current["mux"]["mode"] != target,
            "scope": "next-boot-uefi-mux", "desktop_shutdown_required": False,
            "live_route_switch": False, "inode_flags": inode_flags, "ac_online": ac_online,
            "reboot_available": reboot_available}


def acquire_lock():
    fd = os.open(LOCK, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1 or info.st_mode & 0o077:
            raise RuntimeError("MUX lock must be a private root-owned regular file")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return os.fdopen(fd, "a")
    except BaseException:
        os.close(fd)
        raise


def service_info(unit: str) -> dict:
    result = run(["systemctl", "show", unit, "--property=LoadState,ActiveState,UnitFileState,MainPID"])
    fields = dict(line.split("=", 1) for line in result["stdout"].splitlines() if "=" in line)
    if not result["ok"] or fields.get("LoadState") not in {"loaded", "not-found", "masked"}:
        raise RuntimeError(f"cannot preserve {unit}: {result['stderr']}")
    if fields.get("ActiveState") not in {"active", "inactive", "failed"}:
        raise RuntimeError(f"{unit} is transitioning; wait before starting the test")
    if fields.get("ActiveState") == "active" and fields.get("UnitFileState", "").startswith("masked"):
        raise RuntimeError(f"active masked unit {unit} cannot be safely restored")
    return fields


def module_errors(candidate: Path | None = None) -> list[str]:
    errors = []
    installed = run(["modinfo", "-F", "srcversion", MODULE_NAME])
    loaded = read_text(Path(f"/sys/module/{MODULE_NAME}/srcversion"))
    if not installed["ok"] or not loaded or loaded != installed["stdout"].strip():
        errors.append("loaded/installed backend identity differs; install the matching module and reboot")
    if candidate is not None:
        frozen = run(["modinfo", "-F", "srcversion", str(candidate)])
        if not frozen["ok"] or not loaded or loaded != frozen["stdout"].strip():
            errors.append("loaded/frozen-candidate backend identity differs")
    expected = {"allow_unsafe_writes": {"N", "0"}, "enable_daily_controls": {"Y", "1"},
                "enable_screen_flip_hotkey": {"N", "0"}, "enable_shared_hotkey_dispatch": {"N", "0"}}
    if any(read_text(PARAMETER_ROOT / key) not in values for key, values in expected.items()):
        errors.append("requires daily controls, closed generic writes and both hotkey diagnostics disabled")
    if state_snapshot() != {"lease_state": "idle", "writes_enabled": "0", "screen_flip_ap_present": "0",
                            "screen_flip_hotkey_state": "disabled"} or \
            read_text(BACKEND_SYSFS_ROOT / "daily_controls_state") != "enabled":
        errors.append("kernel idle/AP=0/closed/known state is not confirmed")
    return errors


def collect(target: str, *, frozen: dict | None = None, blockers=(), check_module=None) -> tuple[dict, bytes]:
    errors = list(blockers)
    before, raw = capture(target, "linux")
    before["phase"] = "before"
    before["assessment"] = assess("before", before, raw)
    host = boot_environment()
    services = {}
    for unit in SERVICES:
        try:
            services[unit] = service_info(unit)
        except RuntimeError as error:
            errors.append(str(error))
    flags = oem_magic_inode_flags_status()
    preflight = next_boot_preflight(target, raw, machine_exact_match=before["machine"].get("exact_match") is True,
        inode_flags=flags.get("flags") if flags.get("available") else None, **host)
    errors += preflight["blockers"]
    if before["assessment"]["status"] != "READY":
        errors.append("EFI and physical output do not form a consistent transition baseline")
    errors += (check_module or module_errors)()
    door = kernel = power = None
    try:
        door = mux_door_status()
        with Backend() as backend:
            kernel = snapshot_dict(backend.snapshot())
            power = igpu_eco_state_dict(backend.igpu_eco_state())
        if kernel["project_id"] != 26 or not kernel["supported"] & SUPPORT_MUX_WAKE_DGPU:
            errors.append("requires the new Project26 named MUX wake ioctl (bit23); update and reboot first")
        allowed_power = (0x55, 0xaa) if target == "dgpu" else (0xaa,)
        if power["support_raw"] != 0x55 or power["dgpu_power_raw"] not in allowed_power:
            errors.append("requires a supported selector and " + (
                "known dGPU firmware state (0x55/0xaa)" if target == "dgpu" else
                "dGPU already on; Eco power transitions are a separate test"))
    except (OSError, RuntimeError, ValueError) as error:
        errors.append(str(error))
    if not PCI_RESCAN.is_file():
        errors.append("the fixed PCI rescan node is unavailable")
    return {"schema": "mechrevo-open-revo-mux-preparation-v2", "target": target, "before": before,
        "status": "BLOCKED" if errors else "READY_FOR_NAMED_TEST", "blockers": errors,
        "frozen_preparation": frozen, "upstream_commit": UPSTREAM_COMMIT, "host": host, "services": services,
        "preflight": preflight, "door": door,
        "kernel": kernel, "power": power, "inode_flags": flags, "hardware_writes": False,
        "legacy_writer_qualified": False, "write_authorized": False, "reboot_requested": False}, raw


class Execution:
    def __init__(self, case: Path, prepared: dict, raw: bytes, *, recollect=None,
                 check_module=None, progress=print):
        self.case, self.prepared, self.raw = case, prepared, raw
        self.recollect = recollect or collect
        self.check_module = check_module or module_errors
        self.progress = progress
        self.target = prepared["target"]
        self.owned_masks = []
        self.stopped = []
        self.hardware_attempted = False
        self.committed = False
        self.pre_reboot_saved = False
        self.reboot_dispatch_started = False
        self.reboot_result = None
        self.selector_synced = False

    def journal(self, event: str, **data):
        with (self.case / "journal.jsonl").open("a") as output:
            json.dump({"utc": dt.datetime.now(dt.timezone.utc).isoformat(), "event": event, **data},
                      output, ensure_ascii=False)
            output.write("\n"); output.flush(); os.fsync(output.fileno())
        sync_dir(self.case)

    def command(self, args: list[str]):
        result = run(args, timeout=40)
        self.journal("command", command=args, **result)
        if not result["ok"]:
            raise RuntimeError(f"{args[0]} failed: {result['stderr']}")
        return result

    def stop(self, unit: str):
        info = service_info(unit)
        if info["LoadState"] == "not-found":
            self.journal("service-absent", unit=unit)
            return
        if not info.get("UnitFileState", "").startswith("masked"):
            self.owned_masks.append(unit)
            self.command(["systemctl", "mask", "--runtime", unit])
        if info["ActiveState"] == "active":
            self.stopped.append(unit)
            self.command(["systemctl", "stop", unit])
        if service_info(unit)["ActiveState"] not in {"inactive", "failed"}:
            raise RuntimeError(f"{unit} did not stop")

    def assert_services_frozen(self):
        for unit in SERVICES:
            info = service_info(unit)
            if info["LoadState"] != "not-found" and (
                    info["ActiveState"] not in {"inactive", "failed"} or
                    not info.get("UnitFileState", "").startswith("masked")):
                raise RuntimeError(f"{unit} was reactivated or unmasked during the test")

    def wake(self):
        with Backend(writable=True) as backend:
            before = igpu_eco_state_dict(backend.igpu_eco_state())
            expected = self.prepared["power"]["dgpu_power_raw"] if self.target == "dgpu" and \
                not self.selector_synced else 0xaa
            if before["support_raw"] != 0x55 or before["dgpu_power_raw"] != expected:
                raise RuntimeError("dGPU selector state changed; do not retry the MUX transaction")
            self.hardware_attempted = True
            backend.mux_wake_dgpu(before["dgpu_power_raw"])
            after = igpu_eco_state_dict(backend.igpu_eco_state())
            self.journal("selector-off-receipt", before=before, after=after)
            if after["support_raw"] != 0x55 or after["dgpu_power_raw"] != 0xaa:
                raise RuntimeError("selector OFF did not confirm dGPU on; do not retry or power it off")
            self.selector_synced = True

    def verify_image(self):
        if OEM_MAGIC_PATH.read_bytes() != mux_updated_raw(self.target, self.raw):
            raise RuntimeError("the complete EFI image changed after commit; keep evidence and do not reboot")

    def assert_write_context(self):
        self.assert_services_frozen()
        preflight = next_boot_preflight(self.target, OEM_MAGIC_PATH.read_bytes(), machine_exact_match=True,
            inode_flags=oem_magic_inode_flags_status().get("flags"), **boot_environment())
        blockers = preflight["blockers"] + self.check_module()
        if blockers:
            raise RuntimeError("next-boot MUX write conditions changed: " + "; ".join(blockers))

    def perform(self, name: str, delay: float | None):
        wait = f" (wait {delay:g}s)" if delay is not None else ""
        self.progress(f"STEP: {name}{wait}", flush=True)
        self.journal("step-start", step=name)
        if name == "freeze-and-quiesce":
            for unit in SERVICES:
                if service_info(unit) != self.prepared["services"][unit]:
                    raise RuntimeError(f"{unit} changed since the baseline; no hardware action started")
                self.stop(unit)
            fresh, fresh_raw = self.recollect(self.target)
            if fresh["blockers"] or fresh_raw != self.raw or fresh["before"]["boot_id"] != self.prepared["before"]["boot_id"]:
                raise RuntimeError("service freeze/baseline changed: " + "; ".join(fresh["blockers"]))
            if fresh["door"] != self.prepared["door"]:
                raise RuntimeError("OemMagicDoor changed while freezing services")
            if fresh["power"] != self.prepared["power"]:
                raise RuntimeError("dGPU selector state changed while freezing services")
            durable_json(self.case, "services-frozen.json", fresh)
        elif delay is not None:
            time.sleep(delay)
        elif "selector" in name:
            self.assert_services_frozen()
            self.wake()
        elif "rescan" in name:
            self.hardware_attempted = True
            with PCI_RESCAN.open("w") as output:
                if output.write("1\n") != 2:
                    raise RuntimeError("short PCI rescan request")
        elif name == "unlock-oem-magic-door":
            self.assert_write_context()
            self.hardware_attempted = True
            receipt = unlock_mux_door(expected_input_sha256=self.prepared["door"]["sha256"])
            durable_json(self.case, "door-write.json", receipt)
        elif name == "write-oem-display-mode":
            self.assert_write_context()
            self.hardware_attempted = True
            receipt = write_mux_firmware(self.target, expected_input_sha256=hashlib.sha256(self.raw).hexdigest())
            self.committed = True
            durable_json(self.case, "firmware-write.json", receipt)
        elif name == "verify-exact-efi-image":
            self.verify_image()
        elif name == "stop-nvidia-services":
            for unit in NVIDIA_SERVICES:
                self.stop(unit)
        elif name == "save-pre-reboot":
            self.assert_write_context()
            self.verify_image()
            with Backend() as backend:
                power = igpu_eco_state_dict(backend.igpu_eco_state())
            if power["support_raw"] != 0x55 or power["dgpu_power_raw"] != 0xaa:
                raise RuntimeError("dGPU selector synchronization was lost before reboot")
            door = mux_door_status()
            if door["raw_hex"] != "0700000001" or \
                    oem_magic_inode_flags_status().get("flags") != self.prepared["inode_flags"]["flags"]:
                raise RuntimeError("MagicDoor key or original EFI inode flags changed before reboot")
            current, raw = capture(self.target, "linux")
            current["selector_power"] = power
            current["phase"] = "pre-reboot"
            current["assessment"] = assess("pre-reboot", current, raw, self.prepared["before"], self.raw)
            save(self.case, "pre-reboot", current, raw)
            if current["assessment"]["status"] != "PASS":
                raise RuntimeError("pre-reboot evidence failed; do not reboot")
            self.pre_reboot_saved = True
        else:
            raise ValueError(f"unknown fixed MUX step: {name}")
        self.journal("step-complete", step=name)

    def restore_before_hardware(self):
        if self.hardware_attempted:
            return []  # Preserve pending/unknown state, not an automatic reverse transaction.
        errors = []
        for unit in reversed(self.owned_masks):
            try:
                self.command(["systemctl", "unmask", "--runtime", unit])
            except Exception as error:
                errors.append(f"unmask {unit}: {error}")
        for unit in reversed(self.stopped):
            try:
                self.command(["systemctl", "start", unit])
            except Exception as error:
                errors.append(f"restart {unit}: {error}")
        return errors

    def request_reboot(self):
        if not self.pre_reboot_saved or not self.committed:
            raise RuntimeError("reboot requires a committed image and durable pre-reboot PASS")
        # This record survives shutdown even if SIGTERM arrives before systemctl
        # returns. Only a new boot and post-reboot route evidence prove reboot.
        command = ["systemctl", "reboot"]
        durable_json(self.case, "reboot-request.json", {"status": "DISPATCHING", "command": command,
            "boot_id": self.prepared["before"]["boot_id"], "pre_reboot_saved": True})
        self.journal("reboot-request-started", command=command)
        self.reboot_dispatch_started = True
        self.progress("REBOOT: pre-reboot evidence saved; requesting a normal reboot.", flush=True)
        self.reboot_result = run(command, timeout=40)
        durable_json(self.case, "reboot-command-result.json", self.reboot_result)
        if not self.reboot_result["ok"]:
            raise RuntimeError("normal reboot request failed; no forced fallback: " + self.reboot_result["stderr"])


