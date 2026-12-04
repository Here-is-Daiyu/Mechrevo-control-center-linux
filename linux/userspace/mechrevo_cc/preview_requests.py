"""Finite five-second preview requests; no arbitrary profiles or hardware data."""
from __future__ import annotations

import json
from dataclasses import dataclass

from .logo_preview import LogoPreviewRequest, PreviewError, _object, _invalid_constant, MAX_ARGUMENT_BYTES
from .validation_profiles import validation_variant_names

OPERATIONS = {
    "logo": "Logo 灯光",
    "win-lock": "Windows 键锁",
    "fn-mode": "Fn 优先模式（enabled 为原始 bit4）",
    "fixed-mode": "固定性能模式",
    "fan-boost": "风扇强冷",
    "default-fan": "恢复当前模式默认风扇",
    "custom-variant": "冻结 Custom 参数",
}
POLICY_ACTIONS = {name: "org.mechrevo.controlcenter.preview-" + name for name in OPERATIONS}


def parse_argument_object(raw: str) -> dict:
    """Shared strict JSON envelope for named previews and committed settings."""
    try:
        if not isinstance(raw, str) or len(raw.encode("utf-8")) > MAX_ARGUMENT_BYTES:
            raise PreviewError("invalid-argument", "arguments exceed the request limit")
        args = json.loads(raw, object_pairs_hook=_object, parse_constant=_invalid_constant)
    except (ValueError, RecursionError) as error:
        raise PreviewError("invalid-argument", str(error)) from error
    if not isinstance(args, dict):
        raise PreviewError("invalid-argument", "arguments must be an object")
    return args


@dataclass(frozen=True)
class PreviewRequest:
    operation: str
    canonical_json: str

    @property
    def arguments(self) -> dict:
        return json.loads(self.canonical_json)

    @property
    def policy_action(self) -> str:
        return POLICY_ACTIONS[self.operation]

    @classmethod
    def parse(cls, operation: str, raw: str) -> "PreviewRequest":
        if operation not in OPERATIONS:
            raise PreviewError("unsupported-operation", "operation has no preview implementation")
        args = parse_argument_object(raw)
        if operation == "logo":
            args = LogoPreviewRequest.from_json(raw).arguments()
        else:
            fields = {
                "win-lock": {"enabled"}, "fn-mode": {"enabled"},
                "fixed-mode": {"mode"}, "fan-boost": {"enabled"},
                "default-fan": set(), "custom-variant": {"variant"},
            }[operation]
            if set(args) != fields:
                raise PreviewError("invalid-argument", "expected exactly: " + ", ".join(sorted(fields)))
            if "enabled" in fields and type(args["enabled"]) is not bool:
                raise PreviewError("invalid-argument", "enabled must be a boolean")
            if operation == "fixed-mode" and args["mode"] not in ("office", "balanced", "turbo"):
                raise PreviewError("invalid-argument", "unknown fixed mode")
            if operation == "custom-variant" and args["variant"] not in validation_variant_names():
                raise PreviewError("invalid-argument", "unknown frozen variant")
        return cls(operation, json.dumps(args, sort_keys=True, separators=(",", ":")))
