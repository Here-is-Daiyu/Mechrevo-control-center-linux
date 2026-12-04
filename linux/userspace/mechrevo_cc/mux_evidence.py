"""Durable, read-only MUX checkpoints shared by the installed helper and diagnostics."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
from pathlib import Path
from typing import Any

from .firmware import (OEM_MAGIC_PATH, OEM_MAGIC_DISPLAY_MODE_OFFSET, OEM_MAGIC_EFIVAR_HEADER_SIZE,
                       decode_oem_magic, mux_updated_raw, verify_mux_post_reboot)
from .status import drm_topology, machine_status

PHASES = ("before", "pre-reboot", "post-reboot")
SWITCH_SOURCES = ("linux", "bios", "oem-windows")


def assess(phase: str, current: dict[str, Any], raw: bytes,
           before: dict[str, Any] | None = None, before_raw: bytes | None = None,
           committed: dict[str, Any] | None = None) -> dict[str, Any]:
    checks: dict[str, bool] = {
        "exact_machine": current["machine"].get("exact_match") is True,
        "known_boot": bool(current.get("boot_id")),
        "expected_project": current["firmware"]["layout_matches_machine"],
        "known_mode": current["firmware"]["mux"]["known_value"],
        "firmware_matches_raw": current["firmware"] == decode_oem_magic(raw),
    }
    target = current["target"]
    source = current.get("switch_via", "linux")
    checks["known_switch_source"] = source in SWITCH_SOURCES
    if phase == "before":
        checks["transition_required"] = current["firmware"]["mux"]["mode"] != target
        if checks["known_mode"]:
            verified = verify_mux_post_reboot(current["firmware"]["mux"]["mode"], raw,
                current["drm_topology"], machine_exact_match=checks["exact_machine"])
            checks["consistent_start_route"] = verified["status"] == "PASS"
            current["baseline_verification"] = verified
    else:
        assert before is not None and before_raw is not None
        checks["same_target"] = before["target"] == target
        checks["same_switch_source"] = before.get("switch_via", "linux") == source
        checks["valid_baseline"] = before["assessment"]["status"] == "READY"
        checks["baseline_integrity"] = hashlib.sha256(before_raw).hexdigest() == before["firmware"]["sha256"]
        if phase == "pre-reboot":
            checks["linux_checkpoint"] = source == "linux"
            checks["same_boot_as_before"] = current["boot_id"] == before["boot_id"]
            checks["exact_planned_image"] = raw == mux_updated_raw(target, before_raw)
            checks["one_mode_byte_changed"] = [
                i for i, (a, b) in enumerate(zip(before_raw, raw)) if a != b
            ] == [OEM_MAGIC_EFIVAR_HEADER_SIZE + OEM_MAGIC_DISPLAY_MODE_OFFSET]
        else:
            checks["new_boot"] = current["boot_id"] != before["boot_id"]
            if source == "linux":
                checks["pre_reboot_captured"] = bool(committed and committed["assessment"]["status"] == "PASS")
                checks["commit_same_boot_and_target"] = bool(committed and
                    committed["boot_id"] == before["boot_id"] and committed["target"] == target and
                    committed.get("switch_via", "linux") == source)
            verified = verify_mux_post_reboot(target, raw, current["drm_topology"],
                machine_exact_match=checks["exact_machine"])
            checks["post_boot_efi_and_display_route"] = verified["status"] == "PASS"
            current["post_boot_verification"] = verified
    passed = all(checks.values())
    success = "READY" if phase == "before" else (
        "ROUTE_PASS" if source != "linux" else "PASS")
    return {"status": success if passed else "FAIL", "switch_via": source,
            "scope": "linux-readback-and-route" if source == "linux" else "firmware-and-physical-route-only",
            "linux_readback_and_route_verified": passed and phase == "post-reboot" and source == "linux",
            "linux_writer_qualified": False,
            "checks": checks, "failed_checks": [name for name, ok in checks.items() if not ok]}


def capture(target: str, switch_via: str = "linux") -> tuple[dict[str, Any], bytes]:
    raw = OEM_MAGIC_PATH.read_bytes()
    report = {
        "schema": "mechrevo-mux-checkpoint-v1",
        "captured_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "target": target,
        "switch_via": switch_via,
        "boot_id": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
        "kernel_release": os.uname().release,
        "machine": machine_status(),
        "firmware": decode_oem_magic(raw),
        "drm_topology": drm_topology(),
        "hardware_writes": False,
        "notice": "read-only checkpoint; pre-reboot PASS proves read-back, not persistent routing",
    }
    return report, raw


def load(case: Path, phase: str) -> tuple[dict[str, Any], bytes]:
    report = json.loads((case / f"{phase}.json").read_text())
    raw = (case / f"{phase}.bin").read_bytes()
    if report.get("schema") != "mechrevo-mux-checkpoint-v1" or \
            report.get("phase") != phase or \
            report["firmware"] != decode_oem_magic(raw):
        raise ValueError(f"invalid or modified {phase} evidence")
    return report, raw


def save(case: Path, phase: str, report: dict[str, Any], raw: bytes) -> None:
    # Exclusive files prevent replacing an earlier failed checkpoint with PASS.
    # fsync each file before returning so a subsequent reboot has durable data.
    with (case / f"{phase}.bin").open("xb") as handle:
        handle.write(raw)
        handle.flush()
        os.fsync(handle.fileno())
    with (case / f"{phase}.json").open("x") as handle:
        handle.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    fd = os.open(case, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


