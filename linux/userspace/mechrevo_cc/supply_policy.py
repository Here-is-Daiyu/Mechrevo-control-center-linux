"""Debounced, administrator-selected AC0 actions for the two existing owners."""
import json
import logging
import threading
import time
from pathlib import Path

from .keyboard_light import MAX_BRIGHTNESS, valid_brightness
from .task_validation import TaskError, require_not_cancelled

CONFIG = Path("/etc/mechrevo-control-center/supply.json")
ONLINE = Path("/sys/class/power_supply/AC0/online")
SOURCES = ("ac", "battery")
MODES = ("keep", "office", "balanced", "turbo")


def validate(data):
    if not isinstance(data, dict) or set(data) != set(SOURCES):
        raise ValueError("需要接电及电池两套配置")
    for source, row in data.items():
        keys = {"mode", "brightness"}
        if isinstance(row, dict) and "reapply_logo" in row:
            keys.add("reapply_logo")
            if type(row["reapply_logo"]) is not bool:
                raise ValueError("无效的 Logo 重新应用设置")
        if source == "battery" and isinstance(row, dict) and "eco" in row:
            keys.add("eco")
            if type(row["eco"]) is not bool:
                raise ValueError("无效的独显节能设置")
        if not isinstance(row, dict) or set(row) != keys or row["mode"] not in MODES:
            raise ValueError("无效的性能档")
        level = row["brightness"]
        if level is not None and not valid_brightness(level):
            raise ValueError(f"键盘亮度须为 0–{MAX_BRIGHTNESS} 的整数，或保持现状")
    return data


def read_config():
    try:
        return validate(json.loads(CONFIG.read_text()))
    except FileNotFoundError:
        return {source: {"mode": "keep", "brightness": None} for source in SOURCES}


def power_source():
    return {"1": "ac", "0": "battery"}.get(ONLINE.read_text().strip())


def watch(field, apply, stop, logo=None):
    candidate = applied = None
    since = previous = 0
    while not stop.is_set():
        now = time.clock_gettime(time.CLOCK_BOOTTIME)
        try:
            rules = read_config()
            active = any(row[field] not in (None, "keep") for row in rules.values())
            lighting = logo and any(row.get("reapply_logo") for row in rules.values())
            source = power_source() if active or lighting else None
            state = (source, rules[source][field]) if active and source else None
            if state != candidate or now - previous > 4:
                candidate, since = state, now
            if state is None:
                applied = None
            elif state != applied and now - since >= 8:
                if state[1] in ("keep", None) or apply(state):
                    applied = state
            if logo:
                logo.observe(rules, source if lighting else None, now, now - previous > 4)
        except (OSError, ValueError, RuntimeError) as error:
            logging.warning("Power source policy: %s", error)
            candidate = None
            if logo:
                logo.reset()
        previous = now
        stop.wait(2)


class SupplyAuthorization:
    origin = "power-source"

    def __init__(self, state):
        self.state = state

    def authorize(self, sender, cancel):
        self.check_sender(sender, 0, cancel)
        return 0

    def check_sender(self, sender, uid, cancel):
        require_not_cancelled(cancel)
        source = power_source()
        if uid != 0 or not source or (source, read_config()[source]["mode"]) != self.state:
            raise TaskError("cancelled", "电源或偏好已改变")


class SupplyLogoPolicy:
    """Re-submit only a live, lit configuration after an observed AC0 edge."""
    def __init__(self, tasks, sender, lock_policy):
        self.tasks, self.sender, self.lock_policy = tasks, sender, lock_policy
        self.reset()

    def reset(self):
        self.rules = self.baseline = self.candidate = None

    def observe(self, rules, source, now, gap=False):
        if not source or gap or rules != self.rules or self.baseline is None:
            self.rules, self.baseline, self.candidate = rules, source, None
            return
        if source == self.baseline:
            self.candidate = None
            return
        if source != self.candidate:
            self.candidate, self.since = source, now
            self.revision = self.tasks.logo_revision
            return
        if now - self.since < 8:
            return
        # Mode changes share this worker. Allow brief contention before
        # admission, but never queue or retry a submitted Logo transaction.
        if (rules[source].get("reapply_logo") and now - self.since <= 14
                and self.revision == self.tasks.logo_revision):
            try:
                if not self._submit(source):
                    return
            except Exception as error:
                if isinstance(error, TaskError) and error.code == "busy":
                    return
                logging.warning("Supply Logo skipped: %s", error)
        self.baseline, self.candidate = source, None

    def unlocked(self):
        policy = self.lock_policy
        with policy.lock:
            if policy.stop.is_set() or policy.saved or policy.pending_id:
                return None
        sessions = policy.sessions.read()
        return sessions if sessions and all(value is False for value in sessions.values()) else None

    def _submit(self, source):
        from .lock_logo import logo_signature, restore_request
        status = self.tasks.status()
        if status["busy"]:
            return False
        if not status["enabled"] or "logo" not in status["operations"]:
            return True
        snapshot = status["current"] or {}
        raw = restore_request(snapshot)
        # Non-breathing requests clear the breathing selector. Never
        # normalize a mixed or ambiguous state during automatic reapply.
        if not raw or (snapshot["logo_effect"] != 1 and snapshot.get("logo_breathing_color") != 0):
            return True
        sessions = self.unlocked()
        if sessions:
            auth = SupplyLogoAuthorization(self, source, sessions, logo_signature(snapshot))
            self.tasks.submit_policy_logo(self.sender, raw, auth)
        return True


class SupplyLogoAuthorization(SupplyAuthorization):
    origin = "power-logo"

    def __init__(self, policy, source, sessions, signature):
        self.policy, self.source, self.sessions = policy, source, sessions
        self.rules, self.revision, self.signature = policy.rules, policy.revision, signature

    def check_sender(self, sender, uid, cancel):
        require_not_cancelled(cancel)
        if (uid != 0 or read_config() != self.rules or power_source() != self.source
                or self.policy.tasks.logo_revision != self.revision
                or self.policy.unlocked() != self.sessions):
            raise TaskError("cancelled", "供电、偏好、会话或 Logo 设置已变化")

    def check_snapshot(self, before):
        from .lock_logo import logo_signature
        if logo_signature(before) != self.signature:
            raise TaskError("cancelled", "Logo 已变化，保留当前设置")


def keyboard_main():
    from .keyboard_light import KeyboardLightClient, KeyboardLightError
    from .mode_effect import watch_mode_effects

    client = KeyboardLightClient()

    def apply(state):
        if not client.get_status().get("writable"):
            return False
        try:
            client.set_brightness(state[1])
        except KeyboardLightError as error:
            logging.warning("Power source brightness: %s", error)
            return error.outcome_unknown
        return True

    stop = threading.Event()
    brightness = threading.Thread(target=watch, args=("brightness", apply, stop), daemon=True)
    brightness.start()
    try:
        watch_mode_effects(client)
    finally:
        stop.set()
        brightness.join()


if __name__ == "__main__":
    keyboard_main()
