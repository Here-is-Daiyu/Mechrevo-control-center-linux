"""On-demand battery research, with no write or automatic recovery path."""

from __future__ import annotations

import datetime as dt
import errno
from pathlib import Path
from typing import Any

from .backend import API_VERSION, DEVICE_PATH, Backend, ChargeDiagnostics
from .status import _battery, _read, machine_status


def decode_charge_diagnostics(state: ChargeDiagnostics) -> dict[str, Any]:
    if state.api_version != API_VERSION or state.project_id != 0x1A:
        raise ValueError("charge diagnostics ABI or project identity mismatch")
    raw = {name: int(getattr(state, name)) for name in (
        "activation_raw", "health_support_raw", "health_raw", "upper_raw",
        "lower_raw", "platform_raw",
    )}
    valid = {name: value != 0xFF for name, value in raw.items()}
    upper = raw["upper_raw"] & 0x7F
    health = (raw["health_raw"] >> 4) & 3
    return {
        "available": True,
        "comparison_target_percent": upper if valid["upper_raw"] and 1 <= upper < 100 else None,
        "channel": "INOU.ECRR",
        "raw": {**raw, "rom_id": list(state.rom_id), "project_id": int(state.project_id)},
        "unavailable_fields": [name for name, known in valid.items() if not known],
        "candidate": {
            "activation_bit2": bool(raw["activation_raw"] & 4) if valid["activation_raw"] else None,
            "health_supported_bit3": bool(raw["health_support_raw"] & 8) if valid["health_support_raw"] else None,
            "health_mode": ("high-capacity", "balanced", "stationary")[health]
                if valid["health_raw"] and health < 3 else None,
            "upper_percent": upper if valid["upper_raw"] and 1 <= upper <= 100 else None,
            "upper_reached_bit7": bool(raw["upper_raw"] & 0x80) if valid["upper_raw"] else None,
            "lower_percent": None,
        },
    }


def collect_battery_diagnostics() -> dict[str, Any]:
    started = dt.datetime.now(dt.timezone.utc).isoformat()
    machine = machine_status()
    standard = _battery()
    ec: dict[str, Any] = {"available": False, "reason": "machine-mismatch"}
    if machine.get("exact_match"):
        try:
            with Backend(writable=False) as backend:
                ec = decode_charge_diagnostics(backend.charge_diagnostics())
        except OSError as error:
            ec = {"available": False, "reason": "module-update-required"
                  if error.errno == errno.ENOTTY else "backend-unavailable",
                  "error": str(error), "errno": error.errno}
        except (RuntimeError, ValueError) as error:
            ec = {"available": False, "reason": "invalid-diagnostics", "error": str(error)}
    return {
        "schema": "mechrevo-battery-diagnostics-v1",
        "sample_started_at": started,
        "sample_finished_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "machine": machine,
        "runtime": {
            "module_srcversion": _read(Path("/sys/module/mechrevo_canglong16x/srcversion")),
            "device_present": Path(DEVICE_PATH).exists(),
        },
        "standard": standard,
        "ec": ec,
        "charge_limit_verified": False,
        "notes": [
            "Sequential read-only sample; EC fields are research candidates, not proof of stopped charging.",
            "Zero thresholds have unresolved disable/unset semantics; 0xff is treated as unavailable.",
            "current_now: uA; power_now: uW; voltage_now: uV; energy_*: uWh; charge_*: uAh.",
            "No platform/ROMID changes, no 0x87f mailbox calls, no background polling.",
        ],
    }
