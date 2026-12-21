"""Client for the per-user keyboard HID owner's private Unix socket."""

from __future__ import annotations

import json
import os
import socket
import uuid
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any


SCHEMA_VERSION = 1
EXPECTED_OWNER = "mechrevo-control-center-keyboardd"
AUTHORITATIVE_READBACK_STATES = frozenset({
    "hid-get-effect-0x88",
    "software-ripple+hid-user-mode-0x88",
})
DEFAULT_TIMEOUT_SECONDS = 0.5
MAX_RESPONSE_BYTES = 64 * 1024
MAX_BRIGHTNESS = 100
IDLE_TIMEOUT_SECONDS = (
    10, 15, 20, 30, 45, 60, 120, 300, 600, 1200, 1800, 3600, 7200, 10800, 0,
)
Transport = Callable[[str, bytes, float], bytes]


class KeyboardLightError(RuntimeError):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        outcome_unknown: bool = False,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.outcome_unknown = outcome_unknown


def default_socket_path() -> str:
    configured = os.environ.get("MECHREVO_KEYBOARD_SOCKET")
    if configured:
        return configured
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if not runtime:
        try:
            runtime = f"/run/user/{os.getuid()}"
        except AttributeError:  # pragma: no cover - non-POSIX import safety
            runtime = "/run/user/unknown"
    return str(Path(runtime) / "mechrevo-control-center" / "keyboard.sock")


def _unix_transport(path: str, request: bytes, timeout: float) -> bytes:
    try:
        connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    except OSError as error:
        raise KeyboardLightError(
            "transport-unavailable",
            f"keyboard daemon socket creation failed before request submission: {error}",
        ) from error
    with connection:
        try:
            connection.settimeout(timeout)
            connection.connect(path)
        except OSError as error:
            raise KeyboardLightError(
                "transport-unavailable",
                f"keyboard daemon connection failed before request submission: {error}",
            ) from error
        try:
            connection.sendall(request)
            connection.shutdown(socket.SHUT_WR)
            chunks = []
            received = 0
            while True:
                chunk = connection.recv(
                    min(8192, MAX_RESPONSE_BYTES + 1 - received)
                )
                if not chunk:
                    break
                chunks.append(chunk)
                received += len(chunk)
                if received > MAX_RESPONSE_BYTES:
                    raise KeyboardLightError(
                        "response-too-large",
                        "keyboard daemon response exceeds 64 KiB",
                        outcome_unknown=True,
                    )
            return b"".join(chunks)
        except KeyboardLightError:
            raise
        except OSError as error:
            raise KeyboardLightError(
                "request-outcome-unknown",
                f"keyboard daemon request outcome is unknown: {error}",
                outcome_unknown=True,
            ) from error


def _unavailable(endpoint: str, reason: str) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "available": False,
        "connected": False,
        "writable": False,
        "endpoint": endpoint,
        "reason": reason,
        "mode": "Unavailable",
        "effect": "Unavailable",
        "effect_id": None,
        "speed": None,
        "brightness": None,
        "color": "Unavailable",
        "direction": "Unavailable",
        "reactive": False,
        "fw_version": "Unavailable",
        "state_authority": "unavailable",
        "hid_effect_readback": False,
        "owner": "mechrevo-control-center-keyboardd",
        "idle_timer": {
            "configured_seconds": 0,
            "enabled": False,
            "input_monitoring": False,
            "input_device_count": 0,
            "input_scope": "unknown",
            "sleeping": False,
            "state_authority": "unavailable",
            "implementation_state": "unavailable",
            "last_error": reason,
        },
    }


def _integer(value: Any, minimum: int, maximum: int) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if minimum <= value <= maximum else None


def valid_brightness(value: object) -> bool:
    return _integer(value, 0, MAX_BRIGHTNESS) is not None


def _normalize(
    data: Mapping[str, Any],
    endpoint: str,
    *,
    require_command_confirmation: bool = False,
) -> dict[str, Any]:
    if data.get("schema_version") != SCHEMA_VERSION:
        raise KeyboardLightError(
            "unsupported-schema",
            "keyboard daemon result schema version mismatch",
            outcome_unknown=require_command_confirmation,
        )
    if data.get("owner") != EXPECTED_OWNER:
        raise KeyboardLightError(
            "unexpected-owner",
            "keyboard daemon result owner does not match",
            outcome_unknown=require_command_confirmation,
        )
    effect = data.get("effect")
    effect = effect if isinstance(effect, Mapping) else {}
    daemon_available = data.get("available") is True
    connected = data.get("connected") is True
    authority = str(data.get("state_authority") or "unavailable")
    readback = data.get("hid_effect_readback") is True
    mode = str(data.get("mode") or "unknown")
    effect_id = _integer(effect.get("id"), 0, 255)
    raw_brightness = _integer(effect.get("brightness"), 0, 255)
    brightness = raw_brightness if valid_brightness(raw_brightness) else None
    writable = bool(
        daemon_available and connected and readback and data.get("writable") is True
    )
    custom = data.get("custom_ripple")
    custom = custom if isinstance(custom, Mapping) else {}
    idle = data.get("idle_timer")
    idle = idle if isinstance(idle, Mapping) else {}
    idle_seconds = _integer(idle.get("configured_seconds"), 0, 10800)
    if idle_seconds not in IDLE_TIMEOUT_SECONDS:
        idle_seconds = 0
    idle_devices = _integer(idle.get("input_device_count"), 0, 1024) or 0
    recovery = data.get("recovery")
    recovery = recovery if isinstance(recovery, Mapping) else {}
    normalized = {
        "schema_version": SCHEMA_VERSION,
        "available": daemon_available,
        "connected": connected,
        "writable": writable,
        "welcome_supported": data.get("welcome_supported") is True,
        "welcome_preview_supported": data.get("welcome_preview_supported") is True,
        "endpoint": endpoint,
        "reason": str(data.get("last_error") or ""),
        "recovery": {
            "pending": recovery.get("pending") is True,
            "cause": str(recovery.get("cause") or ""),
            "attempts": _integer(recovery.get("attempts"), 0, 2**63 - 1) or 0,
            "last_error": str(recovery.get("last_error") or ""),
            "last_recovered_utc": str(recovery.get("last_recovered_utc") or ""),
        },
        "mode": mode,
        "effect": str(effect.get("name") or "unknown"),
        "effect_id": effect_id,
        "speed": _integer(effect.get("speed"), 0, 10),
        "brightness": brightness,
        "brightness_step": _integer(data.get("brightness_step"), 1, MAX_BRIGHTNESS),
        "system_backlight": data.get("system_backlight") is True,
        "brightness_raw": raw_brightness,
        "color": str(effect.get("color") or "unknown"),
        "color_id": _integer(effect.get("color_id"), 0, 255),
        "direction": str(effect.get("direction") or "unknown"),
        "direction_id": _integer(effect.get("direction_id"), 0, 15),
        "reactive": effect.get("reactive") is True,
        "save": effect.get("save") if isinstance(effect.get("save"), bool) else None,
        "fw_version": str(data.get("fw_version") or "unknown"),
        "state_authority": authority,
        "hid_effect_readback": readback,
        "owner": EXPECTED_OWNER,
        "observed_utc": data.get("observed_utc"),
        "custom_ripple": dict(custom),
        "mode_effect": dict(data.get("mode_effect") or {}) if isinstance(data.get("mode_effect"), Mapping) else {},
        "idle_timer": {
            "configured_seconds": idle_seconds,
            "enabled": idle.get("enabled") is True and idle_seconds > 0,
            "input_monitoring": idle.get("input_monitoring") is True,
            "input_device_count": idle_devices,
            "input_scope": str(idle.get("input_scope") or "unknown"),
            "sleeping": idle.get("sleeping") is True,
            "restore_mode": str(idle.get("restore_mode") or ""),
            "off_readback": str(idle.get("off_readback") or ""),
            "off_readback_authority": str(
                idle.get("off_readback_authority") or ""
            ),
            "state_authority": str(idle.get("state_authority") or "unavailable"),
            "implementation_state": str(
                idle.get("implementation_state") or "unavailable"
            ),
            "last_activity_utc": idle.get("last_activity_utc"),
            "last_transition_utc": idle.get("last_transition_utc"),
            "last_error": str(idle.get("last_error") or ""),
        },
    }
    if require_command_confirmation:
        confirmed = all((
            daemon_available,
            connected,
            data.get("writable") is True,
            readback,
            authority in AUTHORITATIVE_READBACK_STATES,
            data.get("mode") in ("firmware", "custom"),
            isinstance(effect.get("name"), str) and bool(effect.get("name")),
            effect_id is not None,
            _integer(effect.get("speed"), 0, 10) is not None,
            brightness is not None,
            isinstance(effect.get("color"), str) and bool(effect.get("color")),
            _integer(effect.get("color_id"), 0, 255) is not None,
            isinstance(effect.get("direction"), str)
            and bool(effect.get("direction")),
            _integer(effect.get("direction_id"), 0, 15) is not None,
            isinstance(effect.get("reactive"), bool),
            isinstance(effect.get("save"), bool),
        ))
        if not confirmed:
            raise KeyboardLightError(
                "unconfirmed-command",
                "keyboard daemon command response lacks complete authoritative read-back",
                outcome_unknown=True,
            )
    return normalized


def keyboard_ready(status: Mapping[str, Any]) -> bool:
    idle = status.get("idle_timer")
    return bool(
        status.get("available") and status.get("connected")
        and status.get("writable") and status.get("hid_effect_readback")
        and status.get("state_authority") in (
            "hid-get-effect-0x88", "software-ripple+hid-user-mode-0x88",
            "hid-get-effect-0x88-off-marker",
        )
        and not (isinstance(idle, Mapping) and idle.get("sleeping"))
    )


class KeyboardLightClient:
    """Versioned status and validated control client; it never opens HID."""

    def __init__(
        self,
        endpoint: str | None = None,
        *,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        transport: Transport = _unix_transport,
    ) -> None:
        self.endpoint = endpoint or default_socket_path()
        self.timeout = timeout
        self._transport = transport

    def _call(self, method: str, params: Mapping[str, Any]) -> Mapping[str, Any]:
        if method == "SetBrightness" or "brightness" in params:
            level = params.get("level" if method == "SetBrightness" else "brightness")
            if not valid_brightness(level):
                raise ValueError(f"brightness must be an integer from 0 to {MAX_BRIGHTNESS}")
        request_id = uuid.uuid4().hex
        command_request = method != "Status"
        encoded = json.dumps(
            {
                "schema_version": SCHEMA_VERSION,
                "id": request_id,
                "method": method,
                "params": dict(params),
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8") + b"\n"
        try:
            timeout = max(self.timeout, 5.0) if method in ("SetWelcomeEffect", "PreviewWelcomeEffect") else self.timeout
            raw = self._transport(self.endpoint, encoded, timeout)
        except KeyboardLightError:
            raise
        except Exception as error:
            raise KeyboardLightError(
                "transport-failed",
                f"keyboard daemon transport failed: {error}",
                outcome_unknown=command_request,
            ) from error
        try:
            response = json.loads(raw.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError) as error:
            raise KeyboardLightError(
                "invalid-response",
                f"invalid keyboard daemon JSON: {error}",
                outcome_unknown=command_request,
            ) from error
        if not isinstance(response, Mapping):
            raise KeyboardLightError(
                "invalid-response",
                "keyboard daemon returned a non-object response",
                outcome_unknown=command_request,
            )
        if response.get("schema_version") != SCHEMA_VERSION:
            raise KeyboardLightError(
                "unsupported-schema",
                "keyboard daemon schema version mismatch",
                outcome_unknown=command_request,
            )
        if response.get("id") != request_id:
            raise KeyboardLightError(
                "response-id-mismatch",
                "keyboard daemon response id does not match",
                outcome_unknown=command_request,
            )
        if response.get("ok") is False:
            error = response.get("error")
            if not isinstance(error, Mapping) or not isinstance(
                error.get("outcome_unknown"), bool
            ):
                raise KeyboardLightError(
                    "invalid-response",
                    "keyboard daemon error response lacks a boolean outcome_unknown",
                    outcome_unknown=command_request,
                )
            raise KeyboardLightError(
                str(error.get("code") or "daemon-error"),
                str(error.get("message") or "keyboard daemon rejected the request"),
                outcome_unknown=error["outcome_unknown"],
            )
        if response.get("ok") is not True:
            raise KeyboardLightError(
                "invalid-response",
                "keyboard daemon response lacks a boolean terminal outcome",
                outcome_unknown=command_request,
            )
        result = response.get("result")
        if not isinstance(result, Mapping):
            raise KeyboardLightError(
                "invalid-response",
                "keyboard daemon result must be an object",
                outcome_unknown=command_request,
            )
        return result

    def get_status(self) -> Mapping[str, Any]:
        try:
            return _normalize(self._call("Status", {}), self.endpoint)
        except (KeyboardLightError, OSError, TimeoutError, ValueError) as error:
            return _unavailable(self.endpoint, f"keyboard daemon unavailable: {error}")

    def set_brightness(self, level: int) -> Mapping[str, Any]:
        return _normalize(
            self._call("SetBrightness", {"level": level}),
            self.endpoint,
            require_command_confirmation=True,
        )

    def set_brightness_step(self, step: int) -> Mapping[str, Any]:
        if _integer(step, 1, MAX_BRIGHTNESS) is None:
            raise ValueError(f"brightness step must be an integer from 1 to {MAX_BRIGHTNESS}")
        status = _normalize(self._call("SetBrightnessStep", {"step": step}), self.endpoint)
        if status["brightness_step"] != step:
            raise KeyboardLightError("unconfirmed-command", "键盘服务未确认 Fn 亮度步进")
        return status

    def set_firmware_effect(
        self,
        *,
        name: str,
        speed: int,
        brightness: int,
        color: str,
        direction: str,
        reactive: bool,
    ) -> Mapping[str, Any]:
        return _normalize(
            self._call(
                "SetFirmwareEffect",
                {
                    "name": name,
                    "speed": speed,
                    "brightness": brightness,
                    "color": color,
                    "direction": direction,
                    "reactive": reactive,
                },
            ),
            self.endpoint,
            require_command_confirmation=True,
        )

    def preview_welcome_effect(
        self, *, name: str, speed: int, brightness: int, direction: str
    ) -> Mapping[str, Any]:
        status = _normalize(self._call("PreviewWelcomeEffect", {
            "name": name, "speed": speed, "brightness": brightness, "direction": direction,
        }), self.endpoint, require_command_confirmation=True)
        effect = status["mode_effect"]
        if (effect.get("active") is not True or effect.get("mode") != "welcome-preview"
                or status["mode"] != "firmware" or status["save"] is not False):
            raise KeyboardLightError("unconfirmed-command", "未确认欢迎灯效试播", outcome_unknown=True)
        return status

    def set_welcome_effect(
        self, *, name: str, speed: int, brightness: int, direction: str, colors: list[str]
    ) -> Mapping[str, Any]:
        result = self._call("SetWelcomeEffect", {
            "name": name, "speed": speed, "brightness": brightness,
            "direction": direction, "colors": colors,
        })
        if result.get("welcome_sent") is not True:
            raise KeyboardLightError("unconfirmed-command", "缺少欢迎灯效发送回执", outcome_unknown=True)
        return _normalize(result, self.endpoint, require_command_confirmation=True)

    def set_custom_ripple(
        self,
        *,
        speed: float,
        brightness: int,
        color: list[int],
        colors: list[list[int]],
        decay: float = 0.0,
        length: int = 0,
    ) -> Mapping[str, Any]:
        """Set ripple controls; decay/length are unused legacy config fields."""

        return _normalize(
            self._call(
                "SetCustomRipple",
                {
                    "speed": speed,
                    "brightness": brightness,
                    "color": color,
                    "colors": colors,
                    "decay": decay,
                    "length": length,
                },
            ),
            self.endpoint,
            require_command_confirmation=True,
        )

    def set_idle_timer(self, seconds: int) -> Mapping[str, Any]:
        if isinstance(seconds, bool) or seconds not in IDLE_TIMEOUT_SECONDS:
            raise ValueError(
                f"idle timeout must be one of {IDLE_TIMEOUT_SECONDS} seconds"
            )
        return _normalize(
            self._call("SetIdleTimer", {"seconds": seconds}),
            self.endpoint,
            require_command_confirmation=True,
        )

    def play_mode_effect(self, mode: str, style: str = "diamond") -> Mapping[str, Any]:
        if mode not in ("office", "balanced", "turbo"):
            raise ValueError("unknown performance mode")
        if style not in ("diamond", "circle", "legacy"):
            raise ValueError("unknown mode effect style")
        params = {"mode": mode}
        if style != "diamond":
            params["style"] = style
        return _normalize(self._call("PlayModeEffect", params), self.endpoint)


def keyboard_light_rows(payload: Mapping[str, Any]) -> list[tuple[str, str]]:
    state = payload.get("keyboard_light")
    state = state if isinstance(state, Mapping) else {}
    brightness = state.get("brightness")
    speed = state.get("speed")
    custom = state.get("custom_ripple")
    custom = custom if isinstance(custom, Mapping) else {}
    idle = state.get("idle_timer")
    idle = idle if isinstance(idle, Mapping) else {}
    if state.get("mode") == "custom" and isinstance(custom.get("speed"), (int, float)):
        speed_text = f"{custom['speed']:.3f} s/frame"
    else:
        speed_text = "Unavailable" if speed is None else f"{speed}/10"
    return [
        ("Service", "Online" if state.get("available") else str(state.get("reason") or "Offline")),
        ("Device", "Connected" if state.get("connected") else "Not connected"),
        ("State source", str(state.get("state_authority") or "Unavailable")),
        ("Mode", str(state.get("mode") or "Unavailable")),
        ("Effect", str(state.get("effect") or "Unavailable")),
        ("Speed", speed_text),
        ("Brightness", f"{brightness}/{MAX_BRIGHTNESS}" if valid_brightness(brightness) else "Unavailable"),
        ("Firmware", str(state.get("fw_version") or "Unavailable")),
        (
            "Idle timer",
            "Off"
            if not idle.get("enabled")
            else (
                f"{idle.get('configured_seconds')} s; "
                f"{'sleeping' if idle.get('sleeping') else 'awake'}; "
                f"{idle.get('input_device_count', 0)} input devices"
            ),
        ),
    ]
