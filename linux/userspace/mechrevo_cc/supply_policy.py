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


def selection(field):
    rules = read_config()
    if all(row[field] in (None, "keep") for row in rules.values()):
        return None
    source = {"1": "ac", "0": "battery"}.get(ONLINE.read_text().strip())
    return (source, rules[source][field]) if source else None


def watch(field, apply, stop):
    candidate = applied = None
    since = previous = 0
    while not stop.is_set():
        now = time.clock_gettime(time.CLOCK_BOOTTIME)
        try:
            state = selection(field)
            if state != candidate or now - previous > 4:
                candidate, since = state, now
            if state is None:
                applied = None
            elif state != applied and now - since >= 8:
                if state[1] in ("keep", None) or apply(state):
                    applied = state
        except (OSError, ValueError, RuntimeError) as error:
            logging.warning("Power source policy: %s", error)
            candidate = None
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
        if uid != 0 or selection("mode") != self.state:
            raise TaskError("cancelled", "电源或偏好已改变")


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
