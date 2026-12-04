"""Read-only evidence for EC mode changes and the shared OEM hotkey journal."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from .backend import Backend, SUPPORT_MODE_STATE
from .hotkey_trace import BACKEND, parse_trace

SUPPLY_ROOT = Path("/sys/class/power_supply")
MAX_EVENT_AGE_NS = 4_000_000_000


def boottime_ns() -> int:
    return time.clock_gettime_ns(time.CLOCK_BOOTTIME)


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        return None


class PerformanceEvidence:
    """One cursor per broker lifetime; an existing or lost record is never replayed."""

    def __init__(self, *, root: Path = BACKEND, supplies: Path = SUPPLY_ROOT) -> None:
        self.root = root
        self.supplies = supplies
        self.reset()

    def reset(self) -> None:
        self._cursor: tuple[int, int] | None = None
        self._ac_online: str | None = None

    def context(self) -> dict[str, Any]:
        handler = _read(self.root / "screen_flip_hotkey_state")
        ac = _read(self.supplies / "AC0/online")
        context: dict[str, Any] = {
            "previous_ac_online": self._ac_online,
            "ac_online": ac,
            "battery_status": _read(self.supplies / "BAT0/status"),
            "hotkey": {"handler_state": handler, "events": []},
        }
        self._ac_online = ac
        hotkey = context["hotkey"]
        try:
            trace = parse_trace((self.root / "hotkey_event_log").read_text(encoding="ascii"))
        except (OSError, ValueError) as error:
            self._cursor = None
            hotkey.update(state="unavailable", error=str(error))
            return context
        epoch, total = trace["epoch_ns"], trace["total"]
        previous = self._cursor
        self._cursor = epoch, total
        hotkey.update(epoch_ns=epoch, total=total, overwritten=trace["overwritten"],
                      observed_boottime_ns=boottime_ns())
        if previous is None:
            hotkey.update(state="baseline")
        elif previous[0] != epoch or total < previous[1]:
            hotkey.update(state="reset")
        else:
            events = [event for event in trace["events"] if event["sequence"] > previous[1]]
            lost = total - previous[1] - len(events)
            hotkey.update(state="gap" if lost else "tracked", events=events, lost=lost)
        return context

    @staticmethod
    def native_mode() -> dict[str, Any]:
        """Take a fresh named snapshot through INOU.ECRR, not a cached Status."""
        started = boottime_ns()
        try:
            with Backend() as backend:
                snapshot = backend.snapshot()
            if snapshot.project_id != 26 or not snapshot.supported & SUPPORT_MODE_STATE:
                raise RuntimeError("named kernel mode read-back is not supported on this machine")
            result = {"raw_ec": snapshot.fan_mode_raw, "mode": snapshot.mode}
        except (OSError, RuntimeError) as error:
            result = {"error": str(error)}
        return {**result, "started_boottime_ns": started, "finished_boottime_ns": boottime_ns()}


def recent_commits(context: dict[str, Any]) -> list[dict[str, Any]]:
    hotkey = context["hotkey"]
    if hotkey["state"] != "tracked":
        return []
    now = hotkey["observed_boottime_ns"]
    return [event for event in hotkey["events"]
            if event["action"] == "performance-committed" and event.get("result") == 0
            and 0 <= now - event["boottime_ns"] <= MAX_EVENT_AGE_NS]
