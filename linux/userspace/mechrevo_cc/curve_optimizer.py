#!/usr/bin/python3
"""Apply or restore the 2026-12-16 Windows-verified CO profile on this board."""

import argparse
import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile


HELPERS = Path("/usr/lib/mechrevo-control-center/co")
HELPER = Path("/usr/libexec/mechrevo-control-center-co")
READER = HELPERS / "read-co"
WRITER = HELPERS / "ryzenadj"
PROFILE = [-35, -32, -34, -33, -27, -26, -39, -40,
           -23, -24, -24, -23, -19, -23, -28, -28]
PREVIOUS_PROFILE = [-23, -20, -22, -21, -15, -14, -27, -28,
                    -23, -24, -24, -23, -19, -23, -28, -28]
ZERO = [0] * len(PROFILE)
RECEIPT = "/run/mechrevo-canglong-co-trial"
STARTUP_CONFIG = Path("/etc/mechrevo-control-center/co-startup")
STARTUP_ATTEMPT = Path("/run/mechrevo-control-center-co-startup-attempted")


def profile_bios_matches():
    return Path("/sys/class/dmi/id/bios_version").read_text().strip() == "N.1.40MRO57"


def startup_enabled():
    try:
        value = STARTUP_CONFIG.read_bytes()
    except FileNotFoundError:
        return False
    if value in (b"", b"enabled\n"):
        return False  # An unversioned opt-in predates MRO57.
    if value != b"enabled N.1.40MRO57\n":
        raise ValueError("invalid CO startup preference")
    return True


def set_startup(enabled):
    # Same-directory replacement keeps the preference atomic and readable by GTK.
    with tempfile.NamedTemporaryFile(dir=STARTUP_CONFIG.parent, delete=False) as tmp:
        try:
            tmp.write(b"enabled N.1.40MRO57\n" if enabled else b"")
            tmp.flush()
            os.fchmod(tmp.fileno(), 0o644)
            os.fsync(tmp.fileno())
            os.replace(tmp.name, STARTUP_CONFIG)
        finally:
            Path(tmp.name).unlink(missing_ok=True)
    if startup_enabled() != enabled:
        raise RuntimeError("CO startup preference readback mismatch")
    print("STARTUP_ENABLED" if enabled else "STARTUP_DISABLED")


def run_tool(*args):
    reply = subprocess.run(args, capture_output=True, text=True, timeout=12,
                           start_new_session=True, check=False)
    if reply.returncode:
        raise RuntimeError(f"{args[0].name} (exit {reply.returncode}): "
                           f"{reply.stdout.strip()} {reply.stderr.strip()}")
    return reply.stdout


def parse_core_values(raw):
    values = json.loads(raw)
    if (not isinstance(values, list) or len(values) != len(PROFILE)
            or any(type(value) is not int for value in values)):
        raise ValueError(f"invalid CO readback: {values!r}")
    return values


def read_co():
    # The reader checks the board, BIOS, Fire Range family and both CCDs.
    return parse_core_values(run_tool(READER, "--read"))


def set_core(core, offset):
    ccd, local_core = divmod(core, 8)
    packed = (ccd << 28) | (local_core << 20) | (offset & 0xffff)
    run_tool(WRITER, f"--set-coper={packed}")


def record_attempt(fd, offsets):
    # Older helpers only extended the file, leaving one zero byte per slot.
    # Store the attempted negative CO magnitudes so recovery survives upgrades.
    receipt = bytes(-offset for offset in offsets)
    if os.pwrite(fd, receipt, 0) != len(receipt):
        raise OSError("incomplete CO trial receipt")


def restore(fd, current):
    receipt = os.pread(fd, len(PROFILE) + 1, 0)
    if len(receipt) > len(PROFILE):
        raise RuntimeError("invalid CO trial receipt")
    if not receipt and current in (PROFILE, PREVIOUS_PROFILE):
        # Without a receipt, only a complete known profile can be restored.
        record_attempt(fd, current)
        expected = current
    elif receipt == bytes(len(receipt)):
        expected = PREVIOUS_PROFILE[:len(receipt)]
    else:
        expected = [-value for value in receipt]
        if expected not in (PROFILE[:len(receipt)], PREVIOUS_PROFILE[:len(receipt)]):
            raise RuntimeError("invalid CO trial receipt")
    try:
        for core in reversed(range(len(expected))):
            if current[core] == expected[core]:
                set_core(core, 0)
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"Restore request failed: {exc}; checking hardware", file=sys.stderr)
    after = read_co() if any(current) and expected else current
    if after != ZERO:
        raise RuntimeError(f"RESTORE_INCOMPLETE: {after}; inspect remaining CO values")
    os.ftruncate(fd, 0)
    print("RESTORED", after, flush=True)


def trial(action, fd, cancelled):
    if action != "read" and not profile_bios_matches():
        raise RuntimeError("The saved per-core profile requires N.1.40MRO57")
    before = read_co()
    print("BEFORE", before, flush=True)
    if action == "read":
        return
    if action == "restore":
        restore(fd, before)
        return
    if action != "apply":
        raise ValueError(f"unknown CO operation: {action}")
    if before == PROFILE:
        print("ALREADY_APPLIED", before)
        return
    if before != ZERO:
        raise RuntimeError("apply requires the captured all-zero baseline; preserved current values")
    os.ftruncate(fd, 0)
    try:
        for core, offset in enumerate(PROFILE):
            if cancelled():
                raise InterruptedError("apply interrupted")
            # Mark the slot *before* the request, even if the writer loses its reply.
            record_attempt(fd, PROFILE[:core + 1])
            set_core(core, offset)
        after = read_co()
        if after != PROFILE:
            raise RuntimeError(f"apply readback mismatch: {after}")
        if cancelled():
            raise InterruptedError("apply interrupted")
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"APPLY_FAILED: {exc}; checking current values for rollback", file=sys.stderr)
        restore(fd, read_co())
        raise
    print("APPLIED", after, flush=True)


def dispatch(action, fd, cancelled):
    if action in ("enable-startup", "disable-startup"):
        if action == "enable-startup" and not profile_bios_matches():
            raise RuntimeError("The saved startup profile requires N.1.40MRO57")
        set_startup(action == "enable-startup")
        return
    if action == "apply-at-boot":
        if not startup_enabled():
            return
        try:
            STARTUP_ATTEMPT.touch(mode=0o600, exist_ok=False)
        except FileExistsError:
            return
        action = "apply"
    trial(action, fd, cancelled)


def command():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("read", "apply", "restore", "enable-startup",
                                          "disable-startup", "apply-at-boot"))
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.exit(1, "Run this operation with pkexec.\n")
    interrupted = False

    def stop(signum, frame):
        nonlocal interrupted
        interrupted = True

    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, stop)
    fd = os.open(RECEIPT, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            parser.exit(1, "Another CO trial is running.\n")
        dispatch(args.action, fd, lambda: interrupted)
    finally:
        os.close(fd)


def main():
    try:
        command()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as err:
        sys.exit(f"ERROR: {err}")
