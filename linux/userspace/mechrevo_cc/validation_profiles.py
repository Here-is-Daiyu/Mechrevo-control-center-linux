"""Deterministic, single-control Custom profiles for hardware validation."""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from typing import Any

from .profile import (
    EncodedCustomProfile,
    ProfileError,
    custom_wire_plan,
    validate_profile,
)


EXAMPLES = Path(__file__).resolve().parents[2] / "examples"
CATALOG_PATH = EXAMPLES / "custom-validation-variants.json"
FORBIDDEN_CUSTOM_OFFSETS = frozenset({0x728})


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _load_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ProfileError(f"cannot read validation profile catalog: {error}") \
            from error
    if not isinstance(value, dict):
        raise ProfileError("validation profile catalog root must be an object")
    return value


def load_validation_catalog() -> dict[str, Any]:
    catalog = _load_json(CATALOG_PATH)
    if set(catalog) != {
        "schema_version", "base_profile", "base_sha256", "notice", "variants"
    }:
        raise ProfileError("validation profile catalog has unexpected keys")
    if catalog["schema_version"] != 1:
        raise ProfileError("validation profile catalog schema_version must be 1")
    if not isinstance(catalog["base_profile"], str) or \
            Path(catalog["base_profile"]).name != catalog["base_profile"]:
        raise ProfileError("validation base_profile must be a local file name")
    variants = catalog["variants"]
    if not isinstance(variants, dict) or not variants:
        raise ProfileError("validation profile catalog variants must be nonempty")
    return catalog


def validation_variant_names() -> tuple[str, ...]:
    return tuple(load_validation_catalog()["variants"])


def _apply_change(profile: dict[str, Any], path: list[object], value: Any) -> None:
    if not path or not all(isinstance(item, (str, int)) for item in path):
        raise ProfileError("validation variant change path is invalid")
    current: Any = profile
    for component in path[:-1]:
        if isinstance(component, int):
            if not isinstance(current, list) or not 0 <= component < len(current):
                raise ProfileError(f"validation change path index is invalid: {path}")
        elif not isinstance(current, dict) or component not in current:
            raise ProfileError(f"validation change path key is invalid: {path}")
        current = current[component]
    final = path[-1]
    if isinstance(final, int):
        if not isinstance(current, list) or not 0 <= final < len(current):
            raise ProfileError(f"validation change final index is invalid: {path}")
    elif not isinstance(current, dict) or final not in current:
        raise ProfileError(f"validation change final key is invalid: {path}")
    current[final] = value


def load_validation_variant(
    name: str,
) -> tuple[dict[str, Any], EncodedCustomProfile, dict[str, Any]]:
    catalog = load_validation_catalog()
    variants = catalog["variants"]
    if name not in variants:
        raise ProfileError(
            "validation variant: expected " + ", ".join(variants)
        )
    base_path = EXAMPLES / catalog["base_profile"]
    actual_hash = _sha256(base_path) if base_path.is_file() else None
    if actual_hash != catalog["base_sha256"]:
        raise ProfileError(
            "validation base profile hash mismatch: "
            f"expected {catalog['base_sha256']}, got {actual_hash or '<missing>'}"
        )
    base = _load_json(base_path)
    profile = copy.deepcopy(base)
    metadata = variants[name]
    if not isinstance(metadata, dict) or set(metadata) != {
        "description", "control_category", "probe_kind", "changes", "evidence"
    }:
        raise ProfileError(f"validation variant metadata is invalid: {name}")
    changes = metadata["changes"]
    if not isinstance(changes, list):
        raise ProfileError(f"validation variant changes must be a list: {name}")
    seen: set[tuple[object, ...]] = set()
    for change in changes:
        if not isinstance(change, dict) or set(change) != {"path", "value"}:
            raise ProfileError(f"validation variant change is invalid: {name}")
        path = change["path"]
        if not isinstance(path, list):
            raise ProfileError(f"validation variant path must be a list: {name}")
        identity = tuple(path)
        if identity in seen:
            raise ProfileError(f"validation variant repeats a path: {name}: {path}")
        seen.add(identity)
        _apply_change(profile, path, copy.deepcopy(change["value"]))
    if name == "runtime-default" and changes:
        raise ProfileError("runtime-default validation variant must have no changes")
    if name != "runtime-default" and not changes:
        raise ProfileError(f"non-default validation variant has no changes: {name}")
    profile["evidence"] = {
        **dict(profile.get("evidence", {})),
        "validation_variant": name,
        "control_category": metadata["control_category"],
        "probe_kind": metadata["probe_kind"],
    }
    encoded = validate_profile(profile)
    forbidden = {
        write.offset for write in custom_wire_plan(encoded)
        if write.offset in FORBIDDEN_CUSTOM_OFFSETS
    }
    if forbidden:
        rendered = ", ".join(f"0x{offset:X}" for offset in sorted(forbidden))
        raise ProfileError(
            "validation variant touches an excluded OEM endpoint: " + rendered
        )
    return profile, encoded, copy.deepcopy(metadata)
