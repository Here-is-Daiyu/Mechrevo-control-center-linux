"""Apply the administrator's hybrid-graphics policy on stable battery power."""
import errno
import logging
import signal
import threading
import time

from .backend import Backend
from .firmware import oem_magic_status
from .igpu_eco import collect_igpu_eco_preflight
from .status import BACKEND_SYSFS_ROOT, machine_status
from .supply_policy import ONLINE, read_config

OWNED = BACKEND_SYSFS_ROOT / "battery_eco_owned"


def battery_selected():
    return read_config()["battery"].get("eco", False) and ONLINE.read_text().strip() == "0"


def request_close(stop):
    firmware = oem_magic_status()
    if not firmware.get("layout_matches_machine"):
        return ("firmware layout mismatch",)
    check = collect_igpu_eco_preflight(
        "on", mux_mode=firmware["mux"]["mode"],
        machine_exact_match=machine_status()["exact_match"], kernel_write_ready=True,
        battery_policy=True,
    )
    if not check["apply_ready"]:
        return tuple(check["blockers"])
    with Backend(writable=True) as backend:
        if stop.is_set() or not battery_selected():
            return ()
        backend.set_battery_eco(True)
    logging.info("Battery Eco: firmware acknowledged dGPU close")
    return ()


def release():
    if OWNED.is_file() and OWNED.read_text().strip() == "1":
        with Backend(writable=True) as backend:
            backend.set_battery_eco(False)
        logging.info("Battery Eco: released dGPU")


def watch(stop):
    since = None
    previous = 0
    failed = False
    reasons = ()
    retry_at = 0
    delay = 2
    while not stop.is_set():
        now = time.clock_gettime(time.CLOCK_BOOTTIME)
        try:
            if not battery_selected():
                since = None
                failed = False
                reasons = ()
                retry_at = 0
                delay = 2
                release()
            elif failed:
                release()
            elif since is None or now - previous > 4:
                since = now
                retry_at = 0
            elif now - since >= 8 and now >= retry_at and OWNED.is_file():
                if OWNED.read_text().strip() == "0":
                    try:
                        blocked = request_close(stop)
                    except OSError as error:
                        if error.errno == errno.EBUSY:
                            blocked = ("kernel reports device busy",)
                        elif error.errno == errno.EAGAIN:
                            blocked = ("kernel transition conditions changed",)
                        else:
                            raise
                    if blocked:
                        delay = min(30, delay * 2) if blocked == reasons else 2
                        if blocked != reasons:
                            logging.info("Battery Eco waiting: %s", ", ".join(blocked))
                        retry_at = now + delay
                    reasons = blocked
        except (OSError, RuntimeError, ValueError) as error:
            if isinstance(error, OSError) and error.errno in (errno.EBUSY, errno.EAGAIN):
                pass
            else:
                if not failed:
                    logging.warning("Battery Eco: %s", error)
                failed = True
                since = None
        previous = now
        stop.wait(2)


def main():
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    try:
        watch(stop)
    finally:
        release()


if __name__ == "__main__":
    main()
