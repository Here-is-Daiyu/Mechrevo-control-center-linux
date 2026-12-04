"""Reversible user-session validation for the two verified OEM ICC profiles.

This module intentionally does not provide a persistent Apply operation.  Its public
validation entry point selects one profile only long enough to prove colord and
Mutter/KMS read-back, then restores the exact pre-operation state.
"""

from __future__ import annotations

import copy
import fcntl
import hashlib
import json
import os
import re
import struct
import time
from collections.abc import Callable, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Protocol

import gi

gi.require_version("Colord", "1.0")
from gi.repository import Colord, Gio, GLib  # noqa: E402

from .display_color import (
    EXPECTED_PANEL_MODEL,
    EXPECTED_PANEL_VENDOR,
    PROFILE_SPECS,
)
from .icc_calibration import IccCalibrationError, inspect_icc_calibration


PROFILE_DIRECTORY = Path("/usr/share/color/icc/mechrevo-control-center")
MUTTER_BUS_NAME = "org.gnome.Mutter.DisplayConfig"
MUTTER_OBJECT_PATH = "/org/gnome/Mutter/DisplayConfig"
MUTTER_INTERFACE = MUTTER_BUS_NAME
JOURNAL_SCHEMA = 1
DEFAULT_SETTLE_SECONDS = 8.0
DEFAULT_POLL_SECONDS = 0.2
MAX_LIFECYCLE_HOLD_SECONDS = 300.0
EventSink = Callable[[str], None]


class DisplayColorTransactionError(RuntimeError):
    """A temporary ICC transaction failed or could not be fully restored."""

    def __init__(self, message: str, *, result: Mapping[str, Any] | None = None):
        super().__init__(message)
        self.result = dict(result or {})


class DisplayColorBackend(Protocol):
    """Small mutation surface used by the transaction and its fake tests."""

    def snapshot(self) -> dict[str, Any]: ...

    def import_profile(self, source: Path) -> dict[str, Any]: ...

    def add_profile(self, profile_id: str, relation: str) -> None: ...

    def make_default(self, profile_id: str) -> None: ...

    def remove_profile(self, profile_id: str) -> None: ...

    def delete_profile(self, profile_id: str) -> None: ...


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _relation_name(value: Colord.DeviceRelation) -> str:
    number = int(value)
    if number == int(Colord.DeviceRelation.HARD):
        return "hard"
    if number == int(Colord.DeviceRelation.SOFT):
        return "soft"
    return "unknown"


def _profile_record(profile: Colord.Profile) -> dict[str, Any]:
    if not profile.get_connected():
        profile.connect_sync(None)
    filename = profile.get_filename()
    path = Path(filename) if filename else None
    digest = None
    if path is not None and path.is_file():
        try:
            digest = _sha256(path)
        except OSError:
            pass
    return {
        "profile_id": str(profile.get_id() or ""),
        "object_path": str(profile.get_object_path() or ""),
        "filename": str(filename or ""),
        "sha256": digest,
        "owner": int(profile.get_owner()),
        "title": str(profile.get_title() or ""),
        "has_vcgt": bool(profile.get_has_vcgt()),
        "metadata": dict(profile.get_metadata() or {}),
    }


def _gamma_digest(channels: tuple[list[int], list[int], list[int]]) -> str:
    packed = bytearray()
    for channel in channels:
        for value in channel:
            packed.extend(struct.pack("<H", int(value)))
    return hashlib.sha256(packed).hexdigest()


def _drm_color_summary(connector: str, crtc_id: int) -> dict[str, Any]:
    override = os.environ.get("MECHREVO_DRM_STATE_PATH")
    paths = [Path(override)] if override else sorted(
        Path("/sys/kernel/debug/dri").glob("*/state")
    )
    crtc_name = f"crtc-{crtc_id}"
    for path in paths:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if not re.search(
            rf"^connector\[\d+\]:\s+{re.escape(connector)}$", text, re.MULTILINE
        ):
            continue
        pipelines: list[dict[str, Any]] = []
        for match in re.finditer(
            r"^plane\[(\d+)\]:\s+(\S+)\n(.*?)(?=^(?:plane|crtc|connector)\[|\Z)",
            text,
            re.MULTILINE | re.DOTALL,
        ):
            block = match.group(3)
            attached = re.search(r"^\s*crtc=(\S+)$", block, re.MULTILINE)
            pipeline = re.search(
                r"^\s*color-pipeline=(\d+)$", block, re.MULTILINE
            )
            if attached and attached.group(1) == crtc_name and pipeline:
                pipelines.append({
                    "plane": match.group(2),
                    "color_pipeline": int(pipeline.group(1)),
                })
        crtc_match = re.search(
            rf"^crtc\[\d+\]:\s+{re.escape(crtc_name)}\n"
            r"(.*?)(?=^(?:plane|crtc|connector)\[|\Z)",
            text,
            re.MULTILINE | re.DOTALL,
        )
        if not crtc_match or not re.search(
            r"^\s*active=1$", crtc_match.group(1), re.MULTILINE
        ):
            continue
        normalized = {
            "crtc": crtc_name,
            "active_plane_color_pipelines": pipelines,
        }
        encoded = json.dumps(normalized, sort_keys=True).encode("utf-8")
        return {
            "available": True,
            "path": str(path),
            **normalized,
            "sha256": hashlib.sha256(encoded).hexdigest(),
        }
    return {
        "available": False,
        "reason": f"no readable DRM state contains active {connector}/{crtc_name}",
    }


class ColordMutterBackend:
    """Real colord mutation backend with Mutter and optional KMS read-back."""

    def __init__(self) -> None:
        self.client = Colord.Client.new()
        if not self.client.connect_sync(None):
            raise DisplayColorTransactionError("cannot connect to colord")
        self.mutter = Gio.DBusProxy.new_for_bus_sync(
            Gio.BusType.SESSION,
            Gio.DBusProxyFlags.DO_NOT_AUTO_START,
            None,
            MUTTER_BUS_NAME,
            MUTTER_OBJECT_PATH,
            MUTTER_INTERFACE,
            None,
        )

    def _device(self) -> Colord.Device:
        candidates = []
        for device in self.client.get_devices_by_kind_sync(
            Colord.DeviceKind.DISPLAY, None
        ):
            if not device.get_connected():
                device.connect_sync(None)
            metadata = dict(device.get_metadata() or {})
            score = (
                int(bool(device.get_embedded())) * 4
                + int(str(metadata.get("XRANDR_name") or "").startswith("eDP")) * 3
                + int(metadata.get("OutputPriority") == "primary") * 2
            )
            candidates.append((score, str(device.get_id() or ""), device))
        if not candidates:
            raise DisplayColorTransactionError("colord has no display device")
        return max(candidates, key=lambda item: (item[0], item[1]))[2]

    def _find_profile(self, profile_id: str) -> Colord.Profile:
        profile = self.client.find_profile_sync(profile_id, None)
        if not profile.get_connected():
            profile.connect_sync(None)
        return profile

    def _compositor_snapshot(self, connector: str) -> dict[str, Any]:
        resources = self.mutter.call_sync(
            "GetResources",
            None,
            Gio.DBusCallFlags.NO_AUTO_START,
            2500,
            None,
        ).unpack()
        serial, _crtcs, outputs = resources[:3]
        output = next((item for item in outputs if item[4] == connector), None)
        if output is None or int(output[2]) < 0:
            raise DisplayColorTransactionError(
                f"Mutter has no active output for {connector}"
            )
        crtc_id = int(output[2])
        red, green, blue = self.mutter.call_sync(
            "GetCrtcGamma",
            GLib.Variant("(uu)", (int(serial), crtc_id)),
            Gio.DBusCallFlags.NO_AUTO_START,
            2500,
            None,
        ).unpack()
        properties = dict(output[7] or {})
        channels = (list(red), list(green), list(blue))
        return {
            "available": True,
            "backend": "org.gnome.Mutter.DisplayConfig",
            "connector": connector,
            "serial": int(serial),
            "crtc_id": crtc_id,
            "supports_color_transform": bool(
                properties.get("supports-color-transform", False)
            ),
            "gamma": {
                "lengths": [len(channel) for channel in channels],
                "sha256": _gamma_digest(channels),
                "first": [channel[0] if channel else None for channel in channels],
                "middle": [
                    channel[len(channel) // 2] if channel else None
                    for channel in channels
                ],
                "last": [channel[-1] if channel else None for channel in channels],
            },
            "drm": _drm_color_summary(connector, crtc_id),
        }

    def snapshot(self) -> dict[str, Any]:
        device = self._device()
        metadata = dict(device.get_metadata() or {})
        connector = str(metadata.get("XRANDR_name") or "")
        associated = []
        for profile in device.get_profiles():
            record = _profile_record(profile)
            record["relation"] = _relation_name(
                device.get_profile_relation_sync(profile, None)
            )
            associated.append(record)
        default = device.get_default_profile()
        default_id = None
        if default is not None:
            default_id = _profile_record(default)["profile_id"]
        # colord documents Device.Profiles as default-first.  Some 1.4.x GI
        # builds nevertheless return None from get_default_profile() even when
        # that property is populated, so preserve the D-Bus ordering fallback.
        if not default_id and associated:
            default_id = associated[0]["profile_id"]
        global_profiles = [
            _profile_record(profile)
            for profile in self.client.get_profiles_sync(None)
        ]
        return {
            "device": {
                "device_id": str(device.get_id() or ""),
                "object_path": str(device.get_object_path() or ""),
                "owner": int(device.get_owner()),
                "vendor": str(device.get_vendor() or ""),
                "model": str(device.get_model() or ""),
                "embedded": bool(device.get_embedded()),
                "enabled": bool(device.get_enabled()),
                "connector": connector,
                "metadata": metadata,
            },
            "default_profile_id": default_id,
            "profiles": associated,
            "global_profiles": global_profiles,
            "compositor": self._compositor_snapshot(connector),
        }

    def import_profile(self, source: Path) -> dict[str, Any]:
        profile = self.client.import_profile_sync(
            Gio.File.new_for_path(str(source)), None
        )
        return _profile_record(profile)

    def add_profile(self, profile_id: str, relation: str) -> None:
        relations = {
            "hard": Colord.DeviceRelation.HARD,
            "soft": Colord.DeviceRelation.SOFT,
        }
        if relation not in relations:
            raise DisplayColorTransactionError(
                "ICC association relation must be hard or soft"
            )
        self._device().add_profile_sync(
            relations[relation], self._find_profile(profile_id), None
        )

    def make_default(self, profile_id: str) -> None:
        self._device().make_profile_default_sync(
            self._find_profile(profile_id), None
        )

    def remove_profile(self, profile_id: str) -> None:
        self._device().remove_profile_sync(self._find_profile(profile_id), None)

    def delete_profile(self, profile_id: str) -> None:
        self.client.delete_profile_sync(self._find_profile(profile_id), None)


def _runtime_directory() -> Path:
    configured = os.environ.get("XDG_RUNTIME_DIR")
    path = Path(configured) if configured else Path(f"/run/user/{os.getuid()}")
    return path / "mechrevo-control-center"


def _state_directory() -> Path:
    configured = os.environ.get("XDG_STATE_HOME")
    candidate = Path(configured) if configured else None
    root = (
        candidate
        if candidate is not None and candidate.is_absolute()
        else Path.home() / ".local" / "state"
    )
    return root / "mechrevo-control-center"


def default_journal_path() -> Path:
    # A runtime-only journal disappears on reboot exactly when recovery is most
    # important.  Keep the lock ephemeral, but make the 0600 rollback record
    # durable in XDG_STATE_HOME.
    return _state_directory() / "display-color-rollback.json"


def default_lock_path() -> Path:
    return _runtime_directory() / "display-color.lock"


def _prepare_private_parent(path: Path) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    stat = path.parent.stat()
    if stat.st_uid != os.getuid():
        raise DisplayColorTransactionError(
            f"runtime directory is not owned by uid {os.getuid()}: {path.parent}"
        )
    os.chmod(path.parent, 0o700)


@contextmanager
def _transaction_lock(path: Path):
    _prepare_private_parent(path)
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise DisplayColorTransactionError(
                "another display-color transaction owns the session lock"
            ) from error
        yield
    finally:
        os.close(descriptor)


def _write_journal(path: Path, journal: Mapping[str, Any]) -> None:
    _prepare_private_parent(path)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    descriptor = os.open(
        temporary,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC,
        0o600,
    )
    try:
        payload = json.dumps(
            journal, ensure_ascii=False, indent=2, sort_keys=True
        ).encode("utf-8")
        remaining = memoryview(payload)
        while remaining:
            written = os.write(descriptor, remaining)
            if written <= 0:
                raise OSError("short write while saving display-color journal")
            remaining = remaining[written:]
        os.fsync(descriptor)
    except BaseException:
        os.close(descriptor)
        temporary.unlink(missing_ok=True)
        raise
    else:
        os.close(descriptor)
    os.replace(temporary, path)
    os.chmod(path, 0o600)
    parent_descriptor = os.open(
        path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC
    )
    try:
        os.fsync(parent_descriptor)
    finally:
        os.close(parent_descriptor)


def _read_journal(path: Path) -> dict[str, Any]:
    try:
        journal = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise DisplayColorTransactionError(
            f"cannot read recovery journal {path}: {error}"
        ) from error
    if not isinstance(journal, dict) or journal.get("schema") != JOURNAL_SCHEMA:
        raise DisplayColorTransactionError(
            f"unsupported display-color recovery journal: {path}"
        )
    if journal.get("uid") != os.getuid():
        raise DisplayColorTransactionError(
            f"display-color recovery journal is not for uid {os.getuid()}: {path}"
        )
    return journal


def _boot_id() -> str | None:
    try:
        value = Path("/proc/sys/kernel/random/boot_id").read_text(
            encoding="ascii"
        ).strip()
    except OSError:
        return None
    return value or None


def _resolve_source(profile: str, profile_directory: Path | None) -> Path:
    if profile not in PROFILE_SPECS:
        raise DisplayColorTransactionError("profile must be default or srgb")
    root = profile_directory or PROFILE_DIRECTORY
    source = root / str(PROFILE_SPECS[profile]["filename"])
    if not source.is_file():
        raise DisplayColorTransactionError(f"OEM ICC file is missing: {source}")
    actual = _sha256(source)
    expected = str(PROFILE_SPECS[profile]["sha256"])
    if actual != expected:
        raise DisplayColorTransactionError(
            f"OEM ICC SHA-256 mismatch for {source}: {actual} != {expected}"
        )
    return source


def _validate_panel(snapshot: Mapping[str, Any]) -> None:
    device = snapshot.get("device")
    if not isinstance(device, Mapping):
        raise DisplayColorTransactionError("colord device snapshot is missing")
    if device.get("owner") != os.getuid():
        raise DisplayColorTransactionError(
            f"colord display owner {device.get('owner')} is not uid {os.getuid()}"
        )
    if (
        device.get("vendor") != EXPECTED_PANEL_VENDOR
        or device.get("model") != EXPECTED_PANEL_MODEL
        or device.get("embedded") is not True
        or not str(device.get("connector") or "").startswith("eDP")
    ):
        raise DisplayColorTransactionError(
            "active internal display is not the verified BOE0D55 / NE160QDM-NZL panel"
        )
    if not snapshot.get("default_profile_id"):
        raise DisplayColorTransactionError(
            "current colord default profile cannot be snapshotted"
        )
    compositor = snapshot.get("compositor")
    if not isinstance(compositor, Mapping) or compositor.get("available") is not True:
        raise DisplayColorTransactionError("Mutter gamma read-back is unavailable")
    gamma = compositor.get("gamma")
    if not isinstance(gamma, Mapping) or not gamma.get("sha256"):
        raise DisplayColorTransactionError("Mutter gamma digest is unavailable")


def _profile_by_hash(
    snapshot: Mapping[str, Any], digest: str
) -> Mapping[str, Any] | None:
    matches = [
        profile
        for profile in snapshot.get("global_profiles") or []
        if isinstance(profile, Mapping) and profile.get("sha256") == digest
    ]
    if not matches:
        return None
    matches.sort(
        key=lambda item: (
            item.get("owner") != os.getuid(),
            str(item.get("profile_id") or ""),
        )
    )
    return matches[0]


def _associated_profile(
    snapshot: Mapping[str, Any], profile_id: str
) -> Mapping[str, Any] | None:
    return next(
        (
            item
            for item in snapshot.get("profiles") or []
            if isinstance(item, Mapping) and item.get("profile_id") == profile_id
        ),
        None,
    )


def _global_profile(
    snapshot: Mapping[str, Any], profile_id: str
) -> Mapping[str, Any] | None:
    return next(
        (
            item
            for item in snapshot.get("global_profiles") or []
            if isinstance(item, Mapping) and item.get("profile_id") == profile_id
        ),
        None,
    )


def _resolve_original_profile_id(
    original: Mapping[str, Any], current: Mapping[str, Any]
) -> str | None:
    original_id = str(original.get("profile_id") or "")
    if original_id and _global_profile(current, original_id) is not None:
        return original_id

    # Mutter can regenerate its per-EDID ICC during a reboot, changing both the
    # colord profile ID and file digest while retaining the exact panel mapping.
    # Only accept that narrow identity change; never substitute a generic ICC.
    original_metadata = original.get("metadata")
    if not isinstance(original_metadata, Mapping):
        return None
    identity_keys = ("DATA_source", "EDID_md5", "MAPPING_device_id")
    if original_metadata.get("DATA_source") != "edid" or not all(
        original_metadata.get(key) for key in identity_keys[1:]
    ):
        return None
    matches = []
    for candidate in current.get("global_profiles") or []:
        if not isinstance(candidate, Mapping):
            continue
        metadata = candidate.get("metadata")
        if not isinstance(metadata, Mapping):
            continue
        if (
            candidate.get("owner") == original.get("owner")
            and candidate.get("filename") == original.get("filename")
            and all(
                metadata.get(key) == original_metadata.get(key)
                for key in identity_keys
            )
        ):
            matches.append(str(candidate.get("profile_id") or ""))
    matches = [item for item in matches if item]
    return matches[0] if len(matches) == 1 else None


def _resolved_original_associations(
    before: Mapping[str, Any], current: Mapping[str, Any]
) -> list[tuple[str, str]] | None:
    resolved = []
    for item in before.get("profiles") or []:
        if not isinstance(item, Mapping):
            return None
        relation = str(item.get("relation") or "")
        profile_id = _resolve_original_profile_id(item, current)
        if profile_id is None or relation not in ("soft", "hard"):
            return None
        resolved.append((profile_id, relation))
    return resolved or None


def _same_resolved_associations(
    before: Mapping[str, Any], current: Mapping[str, Any]
) -> bool:
    expected = _resolved_original_associations(before, current)
    actual = [
        (str(item.get("profile_id") or ""), str(item.get("relation") or ""))
        for item in current.get("profiles") or []
        if isinstance(item, Mapping)
    ]
    return expected is not None and expected == actual


def _concurrent_restore_changes(
    before: Mapping[str, Any],
    current: Mapping[str, Any],
    expected_associations: list[tuple[str, str]],
    *,
    original_default: str,
    target_id: str,
    cross_boot_recovery: bool,
) -> dict[str, Any]:
    """Describe colord changes that were not made by this transaction."""

    raw_profiles = list(current.get("profiles") or [])
    records = [
        item
        for item in raw_profiles
        if isinstance(item, Mapping) and item.get("profile_id")
    ]
    current_ids = [str(item["profile_id"]) for item in records]
    saved_associations = [
        (str(item.get("profile_id") or ""), str(item.get("relation") or ""))
        for item in before.get("profiles") or []
        if isinstance(item, Mapping)
    ]
    original_aliases: dict[str, set[str]] = {}
    known_relations = dict(expected_associations)
    for saved, resolved in zip(saved_associations, expected_associations):
        resolved_id, relation = resolved
        aliases = {resolved_id}
        if cross_boot_recovery and saved[0]:
            aliases.add(saved[0])
            known_relations[saved[0]] = relation
        original_aliases[resolved_id] = aliases
    if target_id and target_id not in known_relations:
        known_relations[target_id] = "hard"

    relation_mismatches = {
        profile_id: {
            "expected": known_relations[profile_id],
            "current": str(item.get("relation") or ""),
        }
        for item in records
        for profile_id in [str(item["profile_id"])]
        if (
            profile_id in known_relations
            and str(item.get("relation") or "")
            != known_relations[profile_id]
        )
    }
    allowed_defaults = {original_default}
    if target_id:
        allowed_defaults.add(target_id)
    current_default = str(current.get("default_profile_id") or "")
    return {
        "invalid_association_records": len(raw_profiles) - len(records),
        "duplicate_associations": sorted({
            profile_id
            for profile_id in current_ids
            if current_ids.count(profile_id) > 1
        }),
        "unexpected_associations": sorted(
            set(current_ids) - set(known_relations)
        ),
        "missing_original_associations": sorted(
            profile_id
            for profile_id, aliases in original_aliases.items()
            if not aliases.intersection(current_ids)
        ),
        "relation_mismatches": relation_mismatches,
        "unexpected_default_profile_id": (
            current_default if current_default not in allowed_defaults else None
        ),
    }


def _has_concurrent_restore_changes(changes: Mapping[str, Any]) -> bool:
    return any(
        value not in (None, 0, [], {})
        for value in changes.values()
    )


def _compositor_changed(
    before: Mapping[str, Any], after: Mapping[str, Any]
) -> tuple[bool, list[str]]:
    evidence = []
    before_gamma = (before.get("gamma") or {}).get("sha256")
    after_gamma = (after.get("gamma") or {}).get("sha256")
    if before_gamma and after_gamma and before_gamma != after_gamma:
        evidence.append("mutter-crtc-gamma")
    before_drm = before.get("drm") or {}
    after_drm = after.get("drm") or {}
    if (
        before_drm.get("available") is True
        and after_drm.get("available") is True
        and before_drm.get("sha256") != after_drm.get("sha256")
    ):
        evidence.append("drm-active-plane-color-pipeline")
    return bool(evidence), evidence


def _same_associations(
    before: Mapping[str, Any], after: Mapping[str, Any]
) -> bool:
    def normalized(snapshot: Mapping[str, Any]) -> list[tuple[str, str]]:
        return [
            (str(item.get("profile_id") or ""), str(item.get("relation") or ""))
            for item in snapshot.get("profiles") or []
            if isinstance(item, Mapping)
        ]

    return normalized(before) == normalized(after)


def _snapshot_summary(snapshot: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if snapshot is None:
        return None
    return {
        "device": copy.deepcopy(snapshot.get("device")),
        "default_profile_id": snapshot.get("default_profile_id"),
        "profiles": copy.deepcopy(list(snapshot.get("profiles") or [])),
        "global_profile_count": len(snapshot.get("global_profiles") or []),
        "compositor": copy.deepcopy(snapshot.get("compositor")),
    }


def _restored(before: Mapping[str, Any], after: Mapping[str, Any]) -> bool:
    before_compositor = before.get("compositor") or {}
    after_compositor = after.get("compositor") or {}
    before_drm = before_compositor.get("drm") or {}
    after_drm = after_compositor.get("drm") or {}
    drm_same = (
        before_drm.get("available") is not True
        or after_drm.get("available") is not True
        or before_drm.get("sha256") == after_drm.get("sha256")
    )
    return bool(
        before.get("default_profile_id") == after.get("default_profile_id")
        and _same_associations(before, after)
        and (before_compositor.get("gamma") or {}).get("sha256")
        == (after_compositor.get("gamma") or {}).get("sha256")
        and drm_same
    )


def _wait_snapshot(
    backend: DisplayColorBackend,
    predicate: Callable[[Mapping[str, Any]], bool],
    *,
    timeout: float,
    poll: float,
) -> dict[str, Any]:
    deadline = time.monotonic() + max(0.0, timeout)
    latest = backend.snapshot()
    while not predicate(latest) and time.monotonic() < deadline:
        time.sleep(max(0.01, poll))
        latest = backend.snapshot()
    return latest


def _restore_locked(
    backend: DisplayColorBackend,
    journal: Mapping[str, Any],
    *,
    timeout: float,
    poll: float,
    event_sink: EventSink | None = None,
) -> dict[str, Any]:
    emit = event_sink or (lambda _message: None)
    before = journal.get("before")
    target = journal.get("target")
    if not isinstance(before, Mapping) or not isinstance(target, Mapping):
        raise DisplayColorTransactionError("recovery journal has no valid snapshot")
    _validate_panel(before)
    current = backend.snapshot()
    _validate_panel(current)
    if (current.get("device") or {}).get("device_id") != (
        before.get("device") or {}
    ).get("device_id"):
        raise DisplayColorTransactionError(
            "recovery refused because the colord display device changed"
        )

    journal_boot_id = str(journal.get("boot_id") or "")
    current_boot_id = str(_boot_id() or "")
    cross_boot_recovery = bool(
        journal_boot_id and current_boot_id and journal_boot_id != current_boot_id
    )
    before_default_id = str(before.get("default_profile_id") or "")
    before_default = _associated_profile(before, before_default_id)
    original_default = (
        _resolve_original_profile_id(before_default, current)
        if before_default is not None
        else None
    )
    expected_associations = _resolved_original_associations(before, current)
    target_digest = str(target.get("sha256") or "")
    target_id = str(target.get("profile_id") or "")
    target_profile = _global_profile(current, target_id) if target_id else None
    target_identity_error = None
    if target_profile is not None:
        if target_profile.get("sha256") != target_digest:
            target_identity_error = (
                "journal target profile ID now refers to a different ICC"
            )
    else:
        matching_targets = [
            item
            for item in current.get("global_profiles") or []
            if isinstance(item, Mapping) and item.get("sha256") == target_digest
        ]
        if len(matching_targets) == 1:
            target_profile = matching_targets[0]
            target_id = str(target_profile.get("profile_id") or target_id)
        elif len(matching_targets) > 1:
            target_identity_error = (
                "journal target profile is missing and its ICC hash is ambiguous"
            )

    if original_default is None or expected_associations is None:
        # Do not partially dismantle the currently selected profile when the
        # saved EDID identity cannot be matched exactly.  Keep the durable
        # journal for diagnosis or a later recovery attempt and perform no
        # colord mutations at all.
        return {
            "ok": False,
            "errors": [
                "original colord profile identity cannot be resolved on the "
                "current boot"
            ],
            "default_profile_id": current.get("default_profile_id"),
            "associations_restored": False,
            "compositor_restored": None if cross_boot_recovery else False,
            "cross_boot_recovery": cross_boot_recovery,
            "journal_boot_id": journal_boot_id or None,
            "current_boot_id": current_boot_id or None,
            "snapshot": _snapshot_summary(current),
        }

    if target_identity_error is not None:
        return {
            "ok": False,
            "errors": [
                f"{target_identity_error}; recovery performed no mutations"
            ],
            "concurrent_change_detected": True,
            "target_identity_ambiguous": True,
            "default_profile_id": current.get("default_profile_id"),
            "associations_restored": False,
            "compositor_restored": None if cross_boot_recovery else False,
            "cross_boot_recovery": cross_boot_recovery,
            "journal_boot_id": journal_boot_id or None,
            "current_boot_id": current_boot_id or None,
            "snapshot": _snapshot_summary(current),
        }

    concurrent_changes = _concurrent_restore_changes(
        before,
        current,
        expected_associations,
        original_default=original_default,
        target_id=target_id,
        cross_boot_recovery=cross_boot_recovery,
    )
    if _has_concurrent_restore_changes(concurrent_changes):
        # The session lock only excludes this application's transactions.
        # Never rebuild the association list over a concurrent colord client;
        # retain the journal so recovery can be retried after the conflict is
        # understood or the external operation has completed.
        return {
            "ok": False,
            "errors": [
                "concurrent colord state change detected; recovery performed "
                "no mutations"
            ],
            "concurrent_change_detected": True,
            "concurrent_changes": concurrent_changes,
            "default_profile_id": current.get("default_profile_id"),
            "associations_restored": False,
            "compositor_restored": None if cross_boot_recovery else False,
            "cross_boot_recovery": cross_boot_recovery,
            "journal_boot_id": journal_boot_id or None,
            "current_boot_id": current_boot_id or None,
            "snapshot": _snapshot_summary(current),
        }

    errors = []
    if (
        not cross_boot_recovery
        and original_default is not None
        and current.get("default_profile_id") != original_default
    ):
        emit("恢复原 colord 默认配置")
        try:
            backend.make_default(original_default)
        except Exception as error:  # recovery must continue through independent steps
            errors.append(f"make original default: {error}")

    original_ids = {
        profile_id for profile_id, _relation in (expected_associations or [])
    }
    current = backend.snapshot()
    if target_id and target_id not in original_ids and _associated_profile(
        current, target_id
    ) is not None:
        emit("移除本次新增的 ICC 关联")
        try:
            backend.remove_profile(target_id)
        except Exception as error:
            errors.append(f"remove added association: {error}")

    # MakeProfileDefault promotes a SOFT profile to HARD on colord 1.4.x.
    # Rebuild the original list in its original order so relation metadata is
    # restored too; the first re-added profile becomes the default without a
    # second promotion.
    current = backend.snapshot()
    needs_rebuild = bool(
        original_default is not None
        and (
            current.get("default_profile_id") != original_default
            or not _same_resolved_associations(before, current)
        )
    )
    if not errors and needs_rebuild:
        emit("重建原 ICC 关联顺序和 SOFT/HARD 关系")
        try:
            for item in reversed(list(current.get("profiles") or [])):
                if isinstance(item, Mapping) and item.get("profile_id"):
                    backend.remove_profile(str(item["profile_id"]))
            for profile_id, relation in expected_associations or []:
                backend.add_profile(profile_id, relation)
            rebuilt = backend.snapshot()
            if rebuilt.get("default_profile_id") != original_default:
                original_relation = next(
                    (
                        relation
                        for profile_id, relation in expected_associations or []
                        if profile_id == original_default
                    ),
                    None,
                )
                if original_relation == "hard":
                    backend.make_default(original_default)
                else:
                    raise DisplayColorTransactionError(
                        "SOFT default was not restored by ordered association rebuild"
                    )
        except Exception as error:
            errors.append(f"rebuild original associations: {error}")

    original_global_ids = {
        str(item.get("profile_id") or "")
        for item in before.get("global_profiles") or []
        if isinstance(item, Mapping)
    }
    current = backend.snapshot()
    target_profile = _global_profile(current, target_id) if target_id else None
    if target_profile is not None:
        candidate_id = str(target_profile.get("profile_id") or "")
        candidate_owner = target_profile.get("owner")
        candidate_digest = target_profile.get("sha256")
        if (
            candidate_id not in original_global_ids
            and candidate_owner == os.getuid()
            and candidate_digest == target_digest
        ):
            if _associated_profile(current, candidate_id) is None:
                emit("删除本次导入且已解除关联的用户 ICC 副本")
                try:
                    backend.delete_profile(candidate_id)
                except Exception as error:
                    errors.append(f"delete imported profile: {error}")
            else:
                errors.append("refused to delete imported profile while still associated")

    def restored_predicate(snapshot: Mapping[str, Any]) -> bool:
        resolved_default_record = _associated_profile(before, before_default_id)
        resolved_default = (
            _resolve_original_profile_id(resolved_default_record, snapshot)
            if resolved_default_record is not None
            else None
        )
        target_associated = bool(
            target_id and _associated_profile(snapshot, target_id) is not None
        )
        logical = bool(
            resolved_default
            and snapshot.get("default_profile_id") == resolved_default
            and _same_resolved_associations(before, snapshot)
            and not target_associated
        )
        return logical if cross_boot_recovery else logical and _restored(before, snapshot)

    restored = _wait_snapshot(
        backend,
        restored_predicate,
        timeout=timeout,
        poll=poll,
    )
    if not restored_predicate(restored):
        errors.append(
            "authoritative colord restore read-back did not converge after reboot"
            if cross_boot_recovery
            else "authoritative colord/Mutter/KMS restore read-back did not converge"
        )
    return {
        "ok": not errors,
        "errors": errors,
        "default_profile_id": restored.get("default_profile_id"),
        "associations_restored": _same_resolved_associations(before, restored),
        "compositor_restored": None if cross_boot_recovery else (
            (before.get("compositor") or {}).get("gamma") or {}
        ).get("sha256")
        == ((restored.get("compositor") or {}).get("gamma") or {}).get("sha256"),
        "cross_boot_recovery": cross_boot_recovery,
        "journal_boot_id": journal_boot_id or None,
        "current_boot_id": current_boot_id or None,
        "snapshot": _snapshot_summary(restored),
    }


def recover_display_color_session(
    *,
    backend: DisplayColorBackend | None = None,
    journal_path: Path | None = None,
    lock_path: Path | None = None,
    settle_seconds: float = DEFAULT_SETTLE_SECONDS,
    poll_seconds: float = DEFAULT_POLL_SECONDS,
    event_sink: EventSink | None = None,
) -> dict[str, Any]:
    journal_file = journal_path or default_journal_path()
    lock_file = lock_path or default_lock_path()
    if not journal_file.exists():
        return {"needed": False, "restored": True, "journal": str(journal_file)}
    with _transaction_lock(lock_file):
        if not journal_file.exists():
            return {"needed": False, "restored": True, "journal": str(journal_file)}
        real_backend = backend or ColordMutterBackend()
        journal = _read_journal(journal_file)
        result = _restore_locked(
            real_backend,
            journal,
            timeout=settle_seconds,
            poll=poll_seconds,
            event_sink=event_sink,
        )
        if result["ok"]:
            journal_file.unlink()
        return {
            "needed": True,
            "restored": bool(result["ok"]),
            "journal": str(journal_file),
            "restore": result,
        }


def validate_display_color_profile(
    profile: str,
    *,
    backend: DisplayColorBackend | None = None,
    profile_directory: Path | None = None,
    journal_path: Path | None = None,
    lock_path: Path | None = None,
    settle_seconds: float = DEFAULT_SETTLE_SECONDS,
    poll_seconds: float = DEFAULT_POLL_SECONDS,
    lifecycle_hold_seconds: float = 0.0,
    event_sink: EventSink | None = None,
) -> dict[str, Any]:
    """Temporarily select an OEM profile, prove application, and always restore."""

    if not 0.0 <= lifecycle_hold_seconds <= MAX_LIFECYCLE_HOLD_SECONDS:
        raise DisplayColorTransactionError(
            "display-color lifecycle hold must be between 0 and "
            f"{MAX_LIFECYCLE_HOLD_SECONDS:g} seconds"
        )
    emit = event_sink or (lambda _message: None)
    source = _resolve_source(profile, profile_directory)
    try:
        target_calibration = inspect_icc_calibration(source)
    except (OSError, IccCalibrationError) as error:
        raise DisplayColorTransactionError(
            f"cannot inspect OEM ICC calibration tags: {error}"
        ) from error
    journal_file = journal_path or default_journal_path()
    lock_file = lock_path or default_lock_path()
    real_backend = backend or ColordMutterBackend()

    with _transaction_lock(lock_file):
        recovery = None
        if journal_file.exists():
            emit("发现上次未完成事务，先执行离线恢复")
            recovery_journal = _read_journal(journal_file)
            recovery = _restore_locked(
                real_backend,
                recovery_journal,
                timeout=settle_seconds,
                poll=poll_seconds,
                event_sink=event_sink,
            )
            if not recovery["ok"]:
                raise DisplayColorTransactionError(
                    "previous display-color journal could not be restored",
                    result={"recovery": recovery, "journal": str(journal_file)},
                )
            journal_file.unlink()

        emit("读取并核对内屏、colord 与 Mutter 写前快照")
        before = real_backend.snapshot()
        _validate_panel(before)
        spec = PROFILE_SPECS[profile]
        journal: dict[str, Any] = {
            "schema": JOURNAL_SCHEMA,
            "uid": os.getuid(),
            "boot_id": _boot_id(),
            "created_unix": int(time.time()),
            "state": "prepared",
            "target": {
                "name": profile,
                "source": str(source),
                "sha256": str(spec["sha256"]),
                "profile_id": None,
            },
            "before": copy.deepcopy(before),
            "mutations": {
                "imported": False,
                "association_added": False,
                "default_changed": False,
            },
        }
        _write_journal(journal_file, journal)

        operation_error: BaseException | None = None
        selected: dict[str, Any] | None = None
        evidence: list[str] = []
        try:
            target = _profile_by_hash(before, str(spec["sha256"]))
            if target is None:
                emit("通过 colord 导入固定哈希的 OEM ICC")
                imported = real_backend.import_profile(source)
                if imported.get("sha256") != spec["sha256"]:
                    raise DisplayColorTransactionError(
                        "colord imported profile copy has an unexpected SHA-256"
                    )
                if imported.get("owner") != os.getuid():
                    raise DisplayColorTransactionError(
                        "colord imported profile is not owned by the current session uid"
                    )
                target = imported
                journal["mutations"]["imported"] = True
            else:
                emit("复用 colord 已登记且哈希一致的 OEM ICC")
            target_id = str(target.get("profile_id") or "")
            if not target_id:
                raise DisplayColorTransactionError("target colord profile has no id")
            journal["target"]["profile_id"] = target_id
            journal["state"] = "profile-ready"
            _write_journal(journal_file, journal)

            associated = _associated_profile(before, target_id)
            if associated is None:
                emit("以 HARD 关系临时关联精确内屏")
                real_backend.add_profile(target_id, "hard")
                journal["mutations"]["association_added"] = True
                journal["state"] = "associated"
                _write_journal(journal_file, journal)
            elif associated.get("relation") != "hard":
                raise DisplayColorTransactionError(
                    "target profile already has a non-HARD relation; validation will not overwrite it"
                )

            if before.get("default_profile_id") != target_id:
                emit("临时切换 colord 默认配置并等待合成器权威回读")
                real_backend.make_default(target_id)
                journal["mutations"]["default_changed"] = True
                journal["state"] = "selected"
                _write_journal(journal_file, journal)

            before_compositor = before.get("compositor") or {}

            def applied(snapshot: Mapping[str, Any]) -> bool:
                item = _associated_profile(snapshot, target_id)
                changed, _items = _compositor_changed(
                    before_compositor, snapshot.get("compositor") or {}
                )
                return bool(
                    snapshot.get("default_profile_id") == target_id
                    and item is not None
                    and item.get("sha256") == spec["sha256"]
                    and item.get("relation") == "hard"
                    and changed
                )

            selected = _wait_snapshot(
                real_backend,
                applied,
                timeout=settle_seconds,
                poll=poll_seconds,
            )
            if not applied(selected):
                raise DisplayColorTransactionError(
                    "colord selected the profile but Mutter gamma/KMS application did not converge; "
                    "an MHC2 matrix/LUT cannot be treated as a vcgt-only calibration"
                    if target_calibration.get("mhc2")
                    else "colord selected the profile but Mutter gamma/KMS application did not converge"
                )
            _changed, evidence = _compositor_changed(
                before_compositor, selected.get("compositor") or {}
            )
            journal["state"] = "validated"
            _write_journal(journal_file, journal)
            if lifecycle_hold_seconds:
                journal["state"] = "lifecycle-hold"
                journal["lifecycle_hold_seconds"] = lifecycle_hold_seconds
                _write_journal(journal_file, journal)
                hold_deadline = time.monotonic() + lifecycle_hold_seconds
                emit(
                    "实际应用证据已取得；临时保持 "
                    f"{lifecycle_hold_seconds:g} 秒供生命周期验收"
                )
                remaining_hold = max(0.0, hold_deadline - time.monotonic())
                if remaining_hold:
                    time.sleep(remaining_hold)
            else:
                emit("实际应用证据已取得，立即恢复原配置")
        except BaseException as error:  # includes Ctrl+C; restore still runs below
            operation_error = error

        restore = _restore_locked(
            real_backend,
            journal,
            timeout=settle_seconds,
            poll=poll_seconds,
            event_sink=event_sink,
        )
        result = {
            "profile": profile,
            "temporary_validation_only": True,
            "validated": operation_error is None and bool(evidence),
            "application_evidence": evidence,
            "source": str(source),
            "source_sha256": str(spec["sha256"]),
            "target_calibration": target_calibration,
            "before": _snapshot_summary(before),
            "selected": _snapshot_summary(selected),
            "restore": restore,
            "recovered_previous_journal": recovery,
            "journal": str(journal_file),
            "lifecycle_hold_seconds": lifecycle_hold_seconds,
            "persistent_apply_exposed": False,
        }
        if restore["ok"]:
            journal_file.unlink()
        if operation_error is not None or not restore["ok"]:
            if operation_error is None:
                message = "display-color validation succeeded but restoration failed"
            elif isinstance(operation_error, KeyboardInterrupt):
                message = "display-color validation was interrupted after synchronous restore"
                result["interrupted"] = True
            else:
                message = str(operation_error)
            result["error"] = message
            raise DisplayColorTransactionError(message, result=result)
        return result
