"""Logo preview request validation and worker-side admission.

This module does not open a device, register D-Bus methods, or select an executor.
The application must supply trusted identity/preflight adapters and an executor.
The production read-only service does not wire this M1a boundary yet.
"""

from __future__ import annotations

import json
import re
import threading
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from .hardware_lease import LeaseBusyError, LeaseClosedError, LeaseCoordinator
from .profile import LOGO_BREATHING_COLORS, ProfileError, WireWrite, lid_logo_wire_plan


PREVIEW_SECONDS = 5
POLKIT_ACTION = "org.mechrevo.controlcenter.preview-logo"
MAX_ARGUMENT_BYTES = 4096
REQUEST_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}\Z")
UNIQUE_SENDER = re.compile(r":[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)+\Z")


class PreviewError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def require_sender(sender: str) -> None:
    if not isinstance(sender, str) or len(sender) > 255 or not UNIQUE_SENDER.fullmatch(sender):
        raise PreviewError("invalid-sender", "a D-Bus unique sender name is required")


def require_not_cancelled(cancel: threading.Event) -> None:
    if cancel.is_set():
        raise PreviewError("cancelled", "Logo preview admission was cancelled")


def _object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise PreviewError("invalid-json", f"duplicate argument: {key}")
        result[key] = value
    return result


def _invalid_constant(value: str) -> None:
    raise PreviewError("invalid-json", f"non-finite JSON number: {value}")


@dataclass(frozen=True)
class LogoPreviewRequest:
    state: str
    effect: str | None = None
    brightness: int = 0
    rgb: tuple[int, int, int] = (0, 0, 0)
    color: str | None = None

    @classmethod
    def from_json(cls, raw: str) -> "LogoPreviewRequest":
        if not isinstance(raw, str) or len(raw.encode("utf-8")) > MAX_ARGUMENT_BYTES:
            raise PreviewError("invalid-argument", "Logo arguments exceed 4096 UTF-8 bytes")
        try:
            args = json.loads(raw, object_pairs_hook=_object, parse_constant=_invalid_constant)
        except (ValueError, RecursionError) as error:
            if isinstance(error, PreviewError):
                raise
            raise PreviewError("invalid-json", "Logo arguments must be valid JSON") from error
        if not isinstance(args, dict):
            raise PreviewError("invalid-argument", "Logo arguments must be an object")
        if args.get("state") not in ("on", "off"):
            raise PreviewError("invalid-argument", "state must be on or off")
        if args["state"] == "off":
            required = {"state"}
        else:
            effect = args.get("effect")
            if not isinstance(effect, str) or effect not in ("single", "breathing", "mix"):
                raise PreviewError("invalid-argument", "effect must be single, breathing or mix")
            required = {"state", "effect", "brightness"}
            if effect == "single":
                required.add("rgb")
            elif effect == "breathing":
                required.add("color")
        extra = set(args) - required
        missing = required - set(args)
        if extra:
            raise PreviewError("unexpected-argument", "unused or unknown arguments: " + ", ".join(sorted(extra)))
        if missing:
            raise PreviewError("missing-argument", "missing arguments: " + ", ".join(sorted(missing)))
        if args["state"] == "off":
            return cls(state="off")
        brightness = args["brightness"]
        if type(brightness) is not int or not 1 <= brightness <= 4:
            raise PreviewError("invalid-argument", "brightness must be an integer from 1 to 4; use off to disable")
        rgb = args.get("rgb", [0, 0, 0])
        if not isinstance(rgb, list) or len(rgb) != 3 or any(
            type(channel) is not int or not 0 <= channel <= 255 for channel in rgb
        ):
            raise PreviewError("invalid-argument", "rgb must contain three integers from 0 to 255")
        color = args.get("color")
        if args["effect"] == "breathing" and (
            not isinstance(color, str) or color not in LOGO_BREATHING_COLORS
        ):
            raise PreviewError("invalid-argument", "color must be a named Logo breathing preset")
        request = cls(args["state"], args["effect"], brightness, tuple(rgb), color)
        # Reuse the same quantization and all-black rejection as the CLI Plan.
        try:
            request.wire_plan()
        except ProfileError as error:
            raise PreviewError("invalid-argument", str(error)) from error
        return request

    def wire_plan(self) -> list[WireWrite]:
        return lid_logo_wire_plan(
            enabled=self.state == "on",
            effect=self.effect or "single",
            brightness=self.brightness,
            rgb=self.rgb,
            breathing_color=self.color or "white",
        )

    def arguments(self) -> dict[str, Any]:
        result: dict[str, Any] = {"state": self.state}
        if self.state == "on":
            result.update(effect=self.effect, brightness=self.brightness)
            if self.effect == "single":
                result["rgb"] = list(self.rgb)
            elif self.effect == "breathing":
                result["color"] = self.color
        return result


class LogoAuthorizer(Protocol):
    def authorize(self, sender: str, cancel: threading.Event) -> int: ...

    def check_sender(self, sender: str, uid: int, cancel: threading.Event) -> None: ...


@dataclass(frozen=True)
class AuthorizedLogoPreview:
    operation_id: str
    request_id: str
    sender: str
    uid: int
    request: LogoPreviewRequest
    duration_seconds: int = field(default=PREVIEW_SECONDS, init=False)


class LogoPreviewAdmission:
    """Run one named, authorized request on a worker; never queue or retry it.

    The executor must own the complete lease and restoration lifecycle. M1a
    exercises this seam with a fake only. Its return is not hardware evidence.
    Request IDs are retained without eviction: once the bounded ledger is full,
    new attempts are rejected rather than making an old ID replayable.
    """

    def __init__(
        self,
        *,
        authorizer: LogoAuthorizer,
        machine_reader: Callable[[], Mapping[str, Any]],
        preflight: Callable[[LogoPreviewRequest], Mapping[str, Any]],
        execute: Callable[[AuthorizedLogoPreview, threading.Event], None],
        coordinator: LeaseCoordinator | None = None,
        max_requests: int = 128,
    ) -> None:
        if max_requests < 1:
            raise ValueError("max_requests must be positive")
        self._authorizer = authorizer
        self._machine_reader = machine_reader
        self._preflight = preflight
        self._execute = execute
        self._coordinator = coordinator or LeaseCoordinator()
        self._max_requests = max_requests
        self._lock = threading.Lock()
        self._attempts: set[tuple[str, str]] = set()
        self._execution_failed = False

    def run(self, sender: str, request_id: str, arguments_json: str) -> AuthorizedLogoPreview:
        """Called with invocation's real sender, outside the D-Bus main loop."""
        require_sender(sender)
        if not isinstance(request_id, str) or not REQUEST_ID.fullmatch(request_id):
            raise PreviewError("invalid-request-id", "request_id must be 1..64 ASCII identifier characters")
        request = LogoPreviewRequest.from_json(arguments_json)
        key = (sender, request_id)
        with self._lock:
            self._check_attempt(key)

        def admit(cancel: threading.Event) -> AuthorizedLogoPreview:
            with self._lock:
                self._check_attempt(key)
                if len(self._attempts) >= self._max_requests:
                    raise PreviewError("request-history-full", "request history is full; no IDs were evicted")
            require_not_cancelled(cancel)
            uid = self._authorizer.authorize(sender, cancel)
            if type(uid) is not int or uid < 0:
                raise PreviewError("invalid-identity", "authorizer returned an invalid UID")
            require_not_cancelled(cancel)
            if self._machine_reader().get("exact_match") is not True:
                raise PreviewError("machine-mismatch", "exact DMI/BIOS/ACPI match failed")
            require_not_cancelled(cancel)
            preflight = self._preflight(request)
            if preflight.get("ready") is not True or preflight.get("blockers") != []:
                raise PreviewError("preflight-blocked", str(preflight.get("blockers", "preflight unavailable")))
            self._authorizer.check_sender(sender, uid, cancel)
            require_not_cancelled(cancel)
            permitted = AuthorizedLogoPreview(uuid.uuid4().hex, request_id, sender, uid, request)
            with self._lock:
                self._attempts.add(key)
            try:
                self._execute(permitted, cancel)
            except Exception:
                # Until an executor supplies authoritative recovery outcomes,
                # an unexpected execution failure cannot admit another write.
                with self._lock:
                    self._execution_failed = True
                raise
            return permitted

        try:
            return self._coordinator.run("set-logo", admit)
        except LeaseBusyError as error:
            raise PreviewError("busy", str(error)) from error
        except LeaseClosedError as error:
            raise PreviewError("closed", str(error)) from error

    def _check_attempt(self, key: tuple[str, str]) -> None:
        if self._execution_failed:
            raise PreviewError("execution-unconfirmed", "previous executor failed; recovery is not confirmed")
        if key in self._attempts:
            raise PreviewError("duplicate-request", "request_id was already attempted by this sender; it will not be replayed")

    def close(self) -> None:
        self._coordinator.close()
