"""Private crash-durable JSON receipts for hardware operations."""
import json
import os
import stat
import uuid
from pathlib import Path

from .task_validation import _invalid_constant, _object


def ensure_private_directory(directory: Path):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise PermissionError("task journal directory must be private and owned by the service")


def read_receipt(path: Path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise PermissionError("unsafe task journal record")
    if info.st_size > 262144:
        raise ValueError("task journal record exceeds limit")
    return json.loads(path.read_text(), object_pairs_hook=_object, parse_constant=_invalid_constant)


def save_receipt(path: Path, record):
    temporary = path.parent / ("." + path.stem + "-" + uuid.uuid4().hex)
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(record, stream, ensure_ascii=False, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)
    finally:
        temporary.unlink(missing_ok=True)
