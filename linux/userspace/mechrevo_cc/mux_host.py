"""Read-only GPU user scan. Unreadable processes must never mean an idle GPU."""

import errno
import os
from pathlib import Path


def scan_gpu_users(proc_root: Path = Path("/proc")) -> tuple[list[dict], list[str]]:
    users, errors = [], []
    try:
        processes = sorted(entry for entry in proc_root.iterdir() if entry.name.isdecimal())
    except OSError as error:
        return [], [f"cannot enumerate processes: {error}"]
    if not any(process.name == "1" for process in processes):
        errors.append("process 1 is not visible; host process view is incomplete")
    for process in processes:
        try:
            comm = (process / "comm").read_text().strip()
            descriptors = list((process / "fd").iterdir())
        except (OSError, UnicodeError) as error:
            if isinstance(error, OSError) and error.errno in (errno.ENOENT, errno.ESRCH):
                continue  # A process may exit between enumeration and inspection.
            if len(errors) < 32:
                errors.append(f"cannot inspect process {process.name}: {error}")
            continue
        nodes = set()
        for descriptor in descriptors:
            try:
                target = os.readlink(descriptor).removesuffix(" (deleted)")
            except OSError as error:
                if error.errno not in (errno.ENOENT, errno.ESRCH) and len(errors) < 32:
                    errors.append(f"cannot inspect process {process.name} fd {descriptor.name}: {error}")
                continue
            if target.startswith("/dev/dri/") or target.startswith("/dev/nvidia"):
                nodes.add(target)
        if nodes:
            users.append({"pid": int(process.name), "comm": comm, "device_nodes": sorted(nodes)})
    return users, errors
