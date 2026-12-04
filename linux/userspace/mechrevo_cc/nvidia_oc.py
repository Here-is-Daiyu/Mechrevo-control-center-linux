"""Guarded NVIDIA clock-offset transactions for this machine."""

from __future__ import annotations

import re
import os
import subprocess
from collections.abc import Callable
from typing import Any


CORE_ATTRIBUTE = "GPUGraphicsClockOffsetAllPerformanceLevels"
MEMORY_ATTRIBUTE = "GPUMemoryTransferRateOffsetAllPerformanceLevels"
CORE_RANGE_MHZ = (0, 250)
MEMORY_RANGE_MHZ = (-1000, 1000)
TURBO_GPU_OC_MHZ = 150


class NvidiaOcError(RuntimeError):
    """An NVIDIA offset request or verified transaction failed."""


def validate_offsets(core_mhz: int, memory_mhz: int) -> None:
    if not CORE_RANGE_MHZ[0] <= core_mhz <= CORE_RANGE_MHZ[1]:
        raise NvidiaOcError(
            f"core offset must be in {CORE_RANGE_MHZ[0]}..{CORE_RANGE_MHZ[1]} MHz"
        )
    if not MEMORY_RANGE_MHZ[0] <= memory_mhz <= MEMORY_RANGE_MHZ[1]:
        raise NvidiaOcError(
            "memory offset must be in "
            f"{MEMORY_RANGE_MHZ[0]}..{MEMORY_RANGE_MHZ[1]} MHz"
        )


def nvidia_oc_plan(core_mhz: int, memory_mhz: int) -> dict[str, Any]:
    validate_offsets(core_mhz, memory_mhz)
    return {
        "target": {"core_mhz": core_mhz, "memory_mhz": memory_mhz},
        "oem_ranges_mhz": {
            "core": list(CORE_RANGE_MHZ),
            "memory": list(MEMORY_RANGE_MHZ),
        },
        "attributes": {
            "core": CORE_ATTRIBUTE,
            "memory": MEMORY_ATTRIBUTE,
        },
        "transaction": [
            "query and retain both current offsets",
            "assign core offset and immediately query it back",
            "assign memory offset and immediately query it back",
            "on error, handled termination signal, or lease expiry restore and verify both old values",
        ],
        "evidence": {
            "driver": "NVIDIA 610.57.04",
            "device": "NVIDIA GeForce RTX 5070 Ti Laptop GPU",
            "read_only_capture":
                "analysis/linux-gpu-20260812-223034-259396",
            "driver_ranges_mhz": {
                "core": [-1000, 1000],
                "memory": [-2000, 6000],
            },
            "range_policy": "use the narrower OEM ranges for this machine",
        },
        "unvalidated": [
            "first Linux offset write and immediate readback",
            "GPU reset and NVIDIA driver reload persistence",
            "graphical-session restart and failure-injection rollback",
            "SIGKILL, process crash, and power-loss recovery require a separate supervisor",
        ],
        "notice": "dry-run only; nvidia-settings was not executed",
    }


def turbo_gpu_oc_plan(enabled: bool) -> dict[str, Any]:
    target = TURBO_GPU_OC_MHZ if enabled else 0
    return {
        "state": "on" if enabled else "off",
        "target_core_mhz": target,
        "required_oem_mode": "turbo",
        "attribute": CORE_ATTRIBUTE,
        "transaction": [
            "read and retain the current NVIDIA core offset",
            "verify the OEM EC mode is Turbo through the read-only platform backend",
            "assign the fixed OEM value and immediately query it back",
            "while leased, verify both Turbo mode and the NVIDIA offset once per second",
            "on mode change, offset drift, signal, error, or expiry restore the old core offset",
        ],
        "evidence": {
            "oem_control": "TurboOcToggle",
            "oem_values_mhz": {"off": 0, "on": TURBO_GPU_OC_MHZ},
            "source": "same-machine GCUService.exe JIT plus Windows runtime state",
            "capture": "analysis/windows-capture-20260813-022432",
        },
        "unvalidated": [
            "first Linux nvidia-settings assignment and immediate readback",
            "GPU reset, driver reload, SIGKILL, process crash, and power-loss recovery",
        ],
        "notice": "dry-run only; no NVIDIA or firmware setting was changed",
    }


def nvidia_validation_preflight(
    backend: "NvidiaSettingsBackend | None" = None,
    *,
    environ: dict[str, str] | None = None,
    effective_uid: int | None = None,
) -> dict[str, Any]:
    environment = os.environ if environ is None else environ
    uid = os.geteuid() if effective_uid is None else effective_uid
    session = {
        "effective_uid": uid,
        "display": environment.get("DISPLAY"),
        "wayland_display": environment.get("WAYLAND_DISPLAY"),
        "xauthority": environment.get("XAUTHORITY"),
        "xwayland_expected": bool(
            environment.get("DISPLAY") and environment.get("WAYLAND_DISPLAY")
        ),
    }
    blockers: list[str] = []
    if uid == 0:
        blockers.append(
            "NVIDIA validation must run as the normal graphical-session user"
        )
    if not session["display"]:
        blockers.append("DISPLAY is unavailable; nvidia-settings cannot query X attributes")

    values: dict[str, int] | None = None
    query_error: str | None = None
    if not blockers:
        try:
            values = (backend or NvidiaSettingsBackend()).snapshot()
        except NvidiaOcError as error:
            query_error = str(error)
            blockers.append(f"NVIDIA clock-offset attributes are not readable: {error}")

    return {
        "ready": not blockers,
        "blockers": blockers,
        "session": session,
        "attributes": {
            "core": CORE_ATTRIBUTE,
            "memory": MEMORY_ATTRIBUTE,
        },
        "current_offsets_mhz": values,
        "query_error": query_error,
        "next_step": (
            "obtain separate approval for one time-limited NVIDIA lease"
            if not blockers else
            "resolve every blocker in the normal graphical session"
        ),
        "notice": "read-only preflight; nvidia-settings assignment was not executed",
    }


Runner = Callable[[list[str]], subprocess.CompletedProcess[str]]


def _default_runner(command: list[str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            command,
            check=False,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise NvidiaOcError(str(error)) from error


class NvidiaSettingsBackend:
    def __init__(self, runner: Runner = _default_runner):
        self._runner = runner

    @staticmethod
    def _target(attribute: str) -> str:
        return f"[gpu:0]/{attribute}"

    def query(self, attribute: str) -> int:
        command = ["nvidia-settings", "-t", "-q", self._target(attribute)]
        result = self._runner(command)
        if result.returncode != 0:
            detail = result.stderr.strip() or result.stdout.strip()
            raise NvidiaOcError(f"query {attribute} failed: {detail or result.returncode}")
        values = [
            int(line)
            for line in result.stdout.splitlines()
            if re.fullmatch(r"[+-]?\d+", line.strip())
        ]
        if len(values) != 1:
            raise NvidiaOcError(
                f"query {attribute} returned an ambiguous value: {result.stdout!r}"
            )
        return values[0]

    def snapshot(self) -> dict[str, int]:
        return {
            "core_mhz": self.query(CORE_ATTRIBUTE),
            "memory_mhz": self.query(MEMORY_ATTRIBUTE),
        }

    def assign_verified(self, attribute: str, value: int) -> None:
        assignment = f"{self._target(attribute)}={value}"
        result = self._runner(["nvidia-settings", "-a", assignment])
        if result.returncode != 0:
            detail = result.stderr.strip() or result.stdout.strip()
            raise NvidiaOcError(
                f"assign {attribute}={value} failed: {detail or result.returncode}"
            )
        actual = self.query(attribute)
        if actual != value:
            raise NvidiaOcError(
                f"assign {attribute}={value} read back {actual}"
            )

    def set_offsets(self, core_mhz: int, memory_mhz: int) -> None:
        validate_offsets(core_mhz, memory_mhz)
        self.assign_verified(CORE_ATTRIBUTE, core_mhz)
        self.assign_verified(MEMORY_ATTRIBUTE, memory_mhz)

    def restore(self, snapshot: dict[str, int]) -> None:
        errors = []
        for attribute, key in (
            (CORE_ATTRIBUTE, "core_mhz"),
            (MEMORY_ATTRIBUTE, "memory_mhz"),
        ):
            try:
                self.assign_verified(attribute, snapshot[key])
            except NvidiaOcError as error:
                errors.append(str(error))
        if errors:
            raise NvidiaOcError("rollback failed: " + "; ".join(errors))
