"""Read-only Status/Plan/Preflight contract shared by D-Bus and tests."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .capabilities import capability_catalog
from .profile import LOGO_BREATHING_COLORS
from .status import collect_status
from .validation_profiles import validation_variant_names


SCHEMA_VERSION = 1
METHODS = ("Status", "Plan", "Preflight")
LINUX_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CLI = LINUX_ROOT / "mechrevo-cc"
NVIDIA_DEFERRED_BLOCKER = (
    "all Xorg/Coolbits NVIDIA offset stages are deferred by the user"
)
NVIDIA_PSTATE_SCOPE_BLOCKER = (
    "OEM NVAPI offsets target P0 only, while the Linux NV-CONTROL candidates "
    "target all performance levels; equivalence is not validated"
)
NVIDIA_MEMORY_UNITS_BLOCKER = (
    "OEM memory-clock MHz to NV-CONTROL transfer-rate MHz conversion is not validated"
)


class ContractError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Operation:
    plan: Callable[[Mapping[str, Any]], list[str]]
    preflight: Callable[[Mapping[str, Any]], list[str]] | None


def _keys(
    arguments: Mapping[str, Any],
    *,
    required: set[str],
    optional: set[str] | None = None,
) -> None:
    optional = optional or set()
    actual = set(arguments)
    missing = required - actual
    unexpected = actual - required - optional
    if missing:
        raise ContractError(
            "missing-argument", f"missing required arguments: {', '.join(sorted(missing))}"
        )
    if unexpected:
        raise ContractError(
            "unexpected-argument", f"unexpected arguments: {', '.join(sorted(unexpected))}"
        )


def _choice(arguments: Mapping[str, Any], key: str, choices: tuple[str, ...]) -> str:
    value = arguments.get(key)
    if not isinstance(value, str) or value not in choices:
        raise ContractError(
            "invalid-argument", f"{key} must be one of: {', '.join(choices)}"
        )
    return value


def _integer(
    arguments: Mapping[str, Any], key: str, minimum: int, maximum: int
) -> int:
    value = arguments.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ContractError("invalid-argument", f"{key} must be an integer")
    if value < minimum or value > maximum:
        raise ContractError(
            "invalid-argument", f"{key} must be between {minimum} and {maximum}"
        )
    return value


def _state(arguments: Mapping[str, Any]) -> str:
    return _choice(arguments, "state", ("on", "off"))


def _fixed_mode(arguments: Mapping[str, Any], command: str) -> list[str]:
    _keys(arguments, required={"mode"})
    return [command, _choice(arguments, "mode", ("office", "balanced", "turbo"))]


def _custom_variant(arguments: Mapping[str, Any], command: str) -> list[str]:
    _keys(arguments, required={"variant"})
    return [command, _choice(arguments, "variant", tuple(validation_variant_names()))]


def _fan_boost_plan(arguments: Mapping[str, Any]) -> list[str]:
    _keys(arguments, required={"state", "current_mode"})
    return [
        "plan-fan-boost",
        _state(arguments),
        "--current-mode",
        _choice(arguments, "current_mode", ("office", "balanced", "turbo", "custom")),
    ]


def _fan_boost_preflight(arguments: Mapping[str, Any]) -> list[str]:
    _keys(arguments, required={"state", "current_mode"})
    _choice(arguments, "current_mode", ("office", "balanced", "turbo", "custom"))
    return ["preflight-fan-boost-validation", _state(arguments)]


def _restore_fan_plan(arguments: Mapping[str, Any]) -> list[str]:
    _keys(arguments, required={"current_mode"})
    return [
        "plan-restore-default-fan",
        "--current-mode",
        _choice(arguments, "current_mode", ("office", "balanced", "turbo", "custom")),
    ]


def _restore_fan_preflight(arguments: Mapping[str, Any]) -> list[str]:
    _keys(arguments, required={"current_mode"})
    _choice(arguments, "current_mode", ("office", "balanced", "turbo", "custom"))
    return ["preflight-default-fan-validation"]


def _logo(arguments: Mapping[str, Any], command: str) -> list[str]:
    _keys(
        arguments,
        required={"state"},
        optional={"effect", "brightness", "rgb", "color"},
    )
    result = [command, _state(arguments)]
    if "effect" in arguments:
        result.extend([
            "--effect",
            _choice(arguments, "effect", ("off", "single", "breathing", "mix")),
        ])
    if "brightness" in arguments:
        result.extend(["--brightness", str(_integer(arguments, "brightness", 0, 4))])
    if "rgb" in arguments:
        rgb = arguments["rgb"]
        if not isinstance(rgb, list) or len(rgb) != 3:
            raise ContractError("invalid-argument", "rgb must contain three integers")
        channels = []
        for value in rgb:
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 255:
                raise ContractError("invalid-argument", "rgb channels must be integers from 0 to 255")
            channels.append(str(value))
        result.extend(["--rgb", ",".join(channels)])
    if "color" in arguments:
        result.extend([
            "--color",
            _choice(arguments, "color", tuple(LOGO_BREATHING_COLORS)),
        ])
    return result


def _input_key(arguments: Mapping[str, Any], command: str) -> list[str]:
    _keys(arguments, required={"target", "state"})
    return [
        command,
        _choice(arguments, "target", ("win-lock", "fn-enable", "copilot-lock")),
        _state(arguments),
    ]


def _mux(arguments: Mapping[str, Any], command: str) -> list[str]:
    _keys(arguments, required={"target"})
    return [command, _choice(arguments, "target", ("hybrid", "dgpu"))]


def _igpu_eco(arguments: Mapping[str, Any], command: str) -> list[str]:
    _keys(arguments, required={"target"}, optional={"power_source"})
    result = [command, _choice(arguments, "target", ("on", "off", "auto"))]
    power_source = arguments.get("power_source", "current")
    if not isinstance(power_source, str) or power_source not in ("current", "ac", "dc"):
        raise ContractError("invalid-argument", "power_source must be current, ac, or dc")
    result.extend(["--power-source", power_source])
    return result


def _nvidia_plan(arguments: Mapping[str, Any]) -> list[str]:
    _keys(arguments, required={"core_mhz", "memory_mhz"})
    return [
        "plan-nvidia-oc",
        "--core-mhz",
        str(_integer(arguments, "core_mhz", 0, 250)),
        "--memory-mhz",
        str(_integer(arguments, "memory_mhz", -1000, 1000)),
    ]


def _nvidia_preflight(arguments: Mapping[str, Any]) -> list[str]:
    _nvidia_plan(arguments)
    return ["preflight-nvidia-validation"]


def _state_plan(arguments: Mapping[str, Any], command: str) -> list[str]:
    _keys(arguments, required={"state"})
    return [command, _state(arguments)]


def _turbo_preflight(arguments: Mapping[str, Any]) -> list[str]:
    _state_plan(arguments, "plan-turbo-gpu-oc")
    return ["preflight-nvidia-validation"]


def _software_profile(arguments: Mapping[str, Any]) -> list[str]:
    _keys(arguments, required={"profile"})
    return [
        "plan-software-profile",
        _choice(arguments, "profile", ("office", "balanced", "turbo")),
    ]


def _display_color_profile(
    arguments: Mapping[str, Any], command: str
) -> list[str]:
    _keys(arguments, required={"profile"})
    return [
        command,
        _choice(arguments, "profile", ("default", "srgb")),
    ]


OPERATIONS = {
    "set-fixed-mode": Operation(
        lambda args: _fixed_mode(args, "plan-mode"),
        lambda args: _fixed_mode(args, "preflight-mode-validation"),
    ),
    "set-custom-variant": Operation(
        lambda args: _custom_variant(args, "plan-custom-variant"),
        lambda args: _custom_variant(args, "preflight-custom-variant-validation"),
    ),
    "set-fan-boost": Operation(_fan_boost_plan, _fan_boost_preflight),
    "restore-default-fan": Operation(_restore_fan_plan, _restore_fan_preflight),
    "set-logo": Operation(
        lambda args: _logo(args, "plan-logo"),
        lambda args: _logo(args, "preflight-logo-validation"),
    ),
    "set-input-key": Operation(
        lambda args: _input_key(args, "plan-input-key"),
        lambda args: _input_key(args, "preflight-input-key-validation"),
    ),
    "set-mux": Operation(
        lambda args: _mux(args, "plan-mux"),
        lambda args: _mux(args, "preflight-mux"),
    ),
    "set-igpu-eco": Operation(
        lambda args: _igpu_eco(args, "plan-igpu-eco"),
        lambda args: _igpu_eco(args, "preflight-igpu-eco"),
    ),
    "set-nvidia-offset": Operation(_nvidia_plan, _nvidia_preflight),
    "set-turbo-gpu-oc": Operation(
        lambda args: _state_plan(args, "plan-turbo-gpu-oc"),
        _turbo_preflight,
    ),
    "set-software-profile": Operation(_software_profile, None),
    "set-display-color-profile": Operation(
        lambda args: _display_color_profile(args, "plan-display-color-profile"),
        lambda args: _display_color_profile(
            args, "preflight-display-color-profile"
        ),
    ),
}


def decode_arguments(raw: str) -> Mapping[str, Any]:
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as error:
        raise ContractError("invalid-json", f"arguments_json is invalid: {error.msg}") from error
    if not isinstance(value, dict):
        raise ContractError("invalid-argument", "arguments_json must encode an object")
    return value


def encode_response(value: Mapping[str, Any]) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


class ReadonlyContract:
    def __init__(
        self,
        *,
        collector: Callable[[], Mapping[str, Any]] = collect_status,
        cli_path: Path = DEFAULT_CLI,
        runner: Callable[[list[str]], subprocess.CompletedProcess[str]] | None = None,
    ) -> None:
        self._collector = collector
        self._cli_path = cli_path
        self._runner = runner or self._default_runner

    @staticmethod
    def _default_runner(command: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            command,
            check=False,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=30,
        )

    @staticmethod
    def metadata() -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "read_only": True,
            "methods": list(METHODS),
            "operations": sorted(OPERATIONS),
            "apply_exposed": False,
        }

    def unavailable_status(self, code: str, message: str) -> dict[str, Any]:
        return {
            "machine": {"exact_match": False},
            "backend": {"available": False, "reason": message},
            "features": {},
            "capability_catalog": capability_catalog(),
            "read_only": True,
            "contract": self.metadata(),
            "status_error": {"code": code, "message": message},
        }

    def status(self) -> dict[str, Any]:
        try:
            payload = self._collector()
            if not isinstance(payload, Mapping):
                raise TypeError("status collector returned a non-mapping payload")
            result = dict(payload)
        except Exception as error:  # pragma: no cover - defensive service boundary
            return self.unavailable_status(
                "status-collection-failed", f"status collection failed: {error}"
            )
        if "capability_catalog" not in result:
            result["capability_catalog"] = capability_catalog()
        result["read_only"] = True
        result["contract"] = self.metadata()
        return result

    def _invoke(self, method: str, operation: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
        spec = OPERATIONS.get(operation)
        if spec is None:
            raise ContractError("unknown-operation", f"unknown read-only operation: {operation}")
        builder = spec.plan if method == "Plan" else spec.preflight
        if builder is None:
            return {
                "ok": True,
                "read_only": True,
                "method": method,
                "operation": operation,
                "arguments": dict(arguments),
                "result": {
                    "ready": False,
                    "blockers": ["no read-only preflight is defined for this operation"],
                    "notice": "read-only contract; no state change was attempted",
                },
            }
        command = [str(self._cli_path), *builder(arguments)]
        subcommand = command[1]
        if not subcommand.startswith(("plan-", "preflight-")):
            raise ContractError("unsafe-command", f"refusing non-read-only subcommand: {subcommand}")
        try:
            completed = self._runner(command)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise ContractError("backend-unavailable", str(error)) from error
        accepted = (0,) if method == "Plan" else (0, 2)
        if completed.returncode not in accepted:
            detail = completed.stderr.strip() or f"exit status {completed.returncode}"
            raise ContractError("backend-error", detail)
        try:
            result = json.loads(completed.stdout)
        except json.JSONDecodeError as error:
            raise ContractError("invalid-backend-response", error.msg) from error
        if not isinstance(result, dict):
            raise ContractError("invalid-backend-response", "CLI response must be an object")
        if method == "Preflight" and operation in (
            "set-nvidia-offset", "set-turbo-gpu-oc"
        ):
            blockers = list(result.get("blockers") or [])
            if NVIDIA_DEFERRED_BLOCKER not in blockers:
                blockers.append(NVIDIA_DEFERRED_BLOCKER)
            if NVIDIA_PSTATE_SCOPE_BLOCKER not in blockers:
                blockers.append(NVIDIA_PSTATE_SCOPE_BLOCKER)
            if (
                operation == "set-nvidia-offset"
                and arguments.get("memory_mhz") != 0
                and NVIDIA_MEMORY_UNITS_BLOCKER not in blockers
            ):
                blockers.append(NVIDIA_MEMORY_UNITS_BLOCKER)
            result = dict(result)
            result["ready"] = False
            result["blockers"] = blockers
        return {
            "ok": True,
            "read_only": True,
            "method": method,
            "operation": operation,
            "arguments": dict(arguments),
            "result": result,
        }

    def plan(self, operation: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
        return self._invoke("Plan", operation, arguments)

    def preflight(self, operation: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
        return self._invoke("Preflight", operation, arguments)

    def dispatch_json(self, method: str, operation: str = "", arguments_json: str = "{}") -> str:
        try:
            if method == "Status":
                response = self.status()
            elif method == "Plan":
                response = self.plan(operation, decode_arguments(arguments_json))
            elif method == "Preflight":
                response = self.preflight(operation, decode_arguments(arguments_json))
            else:
                raise ContractError("unknown-method", f"unknown method: {method}")
        except ContractError as error:
            response = {
                "ok": False,
                "read_only": True,
                "method": method,
                "operation": operation,
                "error": {"code": error.code, "message": str(error)},
            }
        return encode_response(response)
