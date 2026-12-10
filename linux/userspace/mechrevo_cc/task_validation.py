"""Validation shared by named broker operations and their clients."""
import re
import threading
from typing import Any

MAX_ARGUMENT_BYTES = 4096
REQUEST_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}\Z")
UNIQUE_SENDER = re.compile(r":[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)+\Z")


class TaskError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def require_sender(sender: str) -> None:
    if not isinstance(sender, str) or len(sender) > 255 or not UNIQUE_SENDER.fullmatch(sender):
        raise TaskError("invalid-sender", "a D-Bus unique sender name is required")


def require_not_cancelled(cancel: threading.Event) -> None:
    if cancel.is_set():
        raise TaskError("cancelled", "Task admission was cancelled")


def _object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise TaskError("invalid-json", f"duplicate argument: {key}")
        result[key] = value
    return result


def _invalid_constant(value: str) -> None:
    raise TaskError("invalid-json", f"non-finite JSON number: {value}")
