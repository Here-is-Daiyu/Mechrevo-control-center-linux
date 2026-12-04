"""Read-only colord discovery and OEM display-profile planning."""

from __future__ import annotations

import hashlib
import os
import pwd
import threading
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

from gi.repository import Gio, GLib


BUS_NAME = "org.freedesktop.ColorManager"
MANAGER_PATH = "/org/freedesktop/ColorManager"
MANAGER_INTERFACE = "org.freedesktop.ColorManager"
DEVICE_INTERFACE = "org.freedesktop.ColorManager.Device"
PROFILE_INTERFACE = "org.freedesktop.ColorManager.Profile"
EXPECTED_PANEL_VENDOR = "BOE"
EXPECTED_PANEL_MODEL = "NE160QDM-NZL"
EXPECTED_WINDOWS_PANEL_ID = "BOE0D55"
SOURCE_EVIDENCE_DIR = (
    Path(__file__).resolve().parents[3]
    / "assets"
    / "icc"
)
PROFILE_SPECS = {
    "default": {
        "filename": "Default.icm",
        "title": "Default",
        "sha256": "499534fa99f50d670e0809113c6b74dc589523a7cacec253f74712da6254c28c",
    },
    "srgb": {
        "filename": "sRGB.icm",
        "title": "sRGB",
        "sha256": "46f3338a4f7c8cbc09099b2449736514bf0ad949f42db9d9ee24486a28e18b2f",
    },
}
SESSION_VALIDATION_EVIDENCE = {
    "default": {
        "date": "2026-08-28",
        "state": "temporary-roundtrip-passed",
        "application_readback": "mutter-crtc-gamma",
        "persistent_apply_accepted": False,
    },
    "srgb": {
        "date": "2026-08-28",
        "state": "blocked-mutter-mhc2-unapplied",
        "application_readback": None,
        "persistent_apply_accepted": False,
    },
}
SnapshotReader = Callable[[], Mapping[str, Any]]

_HASH_CACHE: dict[Path, tuple[int, int, str]] = {}
_HASH_LOCK = threading.Lock()


def _proxy(path: str, interface: str) -> Gio.DBusProxy:
    return Gio.DBusProxy.new_for_bus_sync(
        Gio.BusType.SYSTEM,
        Gio.DBusProxyFlags.DO_NOT_AUTO_START,
        None,
        BUS_NAME,
        path,
        interface,
        None,
    )


def _property(proxy: Gio.DBusProxy, name: str, fallback: Any = None) -> Any:
    value = proxy.get_cached_property(name)
    return fallback if value is None else value.unpack()


def _profile_snapshot(path: str) -> dict[str, Any]:
    proxy = _proxy(path, PROFILE_INTERFACE)
    return {
        "object_path": path,
        "profile_id": _property(proxy, "ProfileId", ""),
        "title": _property(proxy, "Title", ""),
        "filename": _property(proxy, "Filename", ""),
        "kind": _property(proxy, "Kind", ""),
        "colorspace": _property(proxy, "Colorspace", ""),
        "scope": _property(proxy, "Scope", ""),
        "owner": _property(proxy, "Owner"),
        "metadata": _property(proxy, "Metadata", {}),
    }


def _colord_snapshot() -> dict[str, Any]:
    manager = _proxy(MANAGER_PATH, MANAGER_INTERFACE)
    reply = manager.call_sync(
        "GetDevicesByKind",
        GLib.Variant("(s)", ("display",)),
        Gio.DBusCallFlags.NO_AUTO_START,
        1500,
        None,
    )
    devices = []
    for path in reply.unpack()[0]:
        proxy = _proxy(path, DEVICE_INTERFACE)
        profile_paths = _property(proxy, "Profiles", [])
        devices.append({
            "object_path": path,
            "device_id": _property(proxy, "DeviceId", ""),
            "vendor": _property(proxy, "Vendor", ""),
            "model": _property(proxy, "Model", ""),
            "serial": _property(proxy, "Serial", ""),
            "kind": _property(proxy, "Kind", ""),
            "embedded": bool(_property(proxy, "Embedded", False)),
            "enabled": bool(_property(proxy, "Enabled", False)),
            "scope": _property(proxy, "Scope", ""),
            "owner": _property(proxy, "Owner"),
            "metadata": _property(proxy, "Metadata", {}),
            # colord orders the default profile first in Device.Profiles.
            "profiles": [_profile_snapshot(item) for item in profile_paths],
        })
    return {
        "available": True,
        "daemon_version": _property(manager, "DaemonVersion", ""),
        "devices": devices,
    }


def _sha256(path: Path) -> str | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    with _HASH_LOCK:
        cached = _HASH_CACHE.get(path)
        if cached and cached[:2] == (stat.st_mtime_ns, stat.st_size):
            return cached[2]
    try:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None
    with _HASH_LOCK:
        _HASH_CACHE[path] = (stat.st_mtime_ns, stat.st_size, digest)
    return digest


def _profile_roots(owner: int | None) -> tuple[tuple[Path, str], ...]:
    roots: list[tuple[Path, str]] = []
    configured = os.environ.get("MECHREVO_COLOR_PROFILE_DIR")
    if configured:
        roots.append((Path(configured), "explicit-local"))
    if isinstance(owner, int):
        try:
            home = Path(pwd.getpwuid(owner).pw_dir)
        except KeyError:
            home = None
        if home is not None:
            roots.extend((
                (home / ".local/share/icc", "user-import"),
                (home / ".local/share/color/icc", "user-import"),
            ))
    roots.extend((
        (Path("/usr/local/share/color/icc"), "system-import"),
        (Path("/usr/share/color/icc"), "system-import"),
        (Path("/var/lib/colord/icc"), "system-import"),
    ))
    if SOURCE_EVIDENCE_DIR.is_dir():
        roots.append((SOURCE_EVIDENCE_DIR, "machine-evidence"))
    return tuple(dict.fromkeys(roots))


def _candidate_files(
    roots: Iterable[tuple[Path, str]],
) -> dict[str, list[dict[str, str]]]:
    expected = {value["sha256"]: name for name, value in PROFILE_SPECS.items()}
    result: dict[str, list[dict[str, str]]] = {name: [] for name in PROFILE_SPECS}
    seen: set[Path] = set()
    for root, source in roots:
        if not root.is_dir():
            continue
        try:
            candidates = sorted(
                path for path in root.rglob("*")
                if path.is_file() and path.suffix.casefold() in (".icc", ".icm")
            )
        except OSError:
            continue
        for path in candidates:
            if path in seen:
                continue
            seen.add(path)
            digest = _sha256(path)
            profile = expected.get(digest or "")
            if profile:
                result[profile].append({
                    "path": str(path),
                    "source": source,
                    "sha256": digest or "",
                })
    return result


def _select_internal_device(devices: Iterable[Mapping[str, Any]]) -> Mapping[str, Any] | None:
    ranked = []
    for device in devices:
        metadata = device.get("metadata")
        metadata = metadata if isinstance(metadata, Mapping) else {}
        connector = str(metadata.get("XRANDR_name") or "")
        score = 0
        if device.get("embedded") is True:
            score += 4
        if connector.startswith("eDP"):
            score += 3
        if metadata.get("OutputPriority") == "primary":
            score += 2
        if device.get("vendor") == EXPECTED_PANEL_VENDOR:
            score += 1
        ranked.append((score, str(device.get("device_id") or ""), device))
    if not ranked:
        return None
    return max(ranked, key=lambda item: (item[0], item[1]))[2]


def _normalized_profile(profile: Mapping[str, Any]) -> dict[str, Any]:
    filename = Path(str(profile.get("filename") or ""))
    digest = _sha256(filename) if filename.is_file() else None
    oem_name = next(
        (
            name for name, spec in PROFILE_SPECS.items()
            if digest == spec["sha256"]
        ),
        None,
    )
    return {
        **dict(profile),
        "sha256": digest,
        "oem_profile": oem_name,
    }


def collect_display_color_status(
    *, snapshot_reader: SnapshotReader = _colord_snapshot
) -> dict[str, Any]:
    try:
        snapshot = snapshot_reader()
        if snapshot.get("available") is not True:
            raise RuntimeError(str(snapshot.get("reason") or "colord is unavailable"))
    except Exception as error:
        return {
            "available": False,
            "read_only": True,
            "backend": {
                "available": False,
                "bus_name": BUS_NAME,
                "reason": str(error),
            },
            "expected_panel": {
                "windows_id": EXPECTED_WINDOWS_PANEL_ID,
                "vendor": EXPECTED_PANEL_VENDOR,
                "model": EXPECTED_PANEL_MODEL,
            },
            "device": None,
            "active_profile": None,
            "active_profile_readback": False,
            "active_oem_profile": None,
            "oem_profiles": {
                name: {
                    **spec,
                    "session_validation": dict(SESSION_VALIDATION_EVIDENCE[name]),
                    "local_files": [],
                    "associated": False,
                }
                for name, spec in PROFILE_SPECS.items()
            },
            "blockers": [f"colord read-only query failed: {error}"],
        }

    device = _select_internal_device(snapshot.get("devices") or [])
    profiles = []
    if device is not None:
        profiles = [
            _normalized_profile(item)
            for item in device.get("profiles") or []
            if isinstance(item, Mapping)
        ]
    active = profiles[0] if profiles else None
    owner = device.get("owner") if device is not None else None
    resources = _candidate_files(_profile_roots(owner if isinstance(owner, int) else None))
    panel_matches = bool(
        device
        and device.get("vendor") == EXPECTED_PANEL_VENDOR
        and device.get("model") == EXPECTED_PANEL_MODEL
        and device.get("embedded") is True
    )
    oem_profiles = {}
    for name, spec in PROFILE_SPECS.items():
        associated = [
            item for item in profiles if item.get("oem_profile") == name
        ]
        oem_profiles[name] = {
            **spec,
            "session_validation": dict(SESSION_VALIDATION_EVIDENCE[name]),
            "local_files": resources[name],
            "associated": bool(associated),
            "associated_profiles": associated,
            "active": bool(active and active.get("oem_profile") == name),
        }

    blockers = []
    if device is None:
        blockers.append("colord has no internal display device")
    elif not panel_matches:
        blockers.append(
            "internal display does not match BOE0D55 / NE160QDM-NZL evidence"
        )
    if active is None:
        blockers.append("colord default profile read-back is unavailable")
    for name, profile in oem_profiles.items():
        if not profile["local_files"]:
            blockers.append(f"verified OEM {name} ICC file is not available for explicit local import")
        if not profile["associated"]:
            blockers.append(f"verified OEM {name} ICC profile is not associated with the internal display")
    blockers.extend((
        "compositor-applied profile read-back is not exposed to the system service",
        "Default passed a temporary Mutter gamma round-trip; persistent lifecycle is not accepted",
        "sRGB MHC2 matrix/LUT was not applied by the current Mutter compositor",
        "read-only control-center D-Bus contract exposes no Apply method",
    ))
    return {
        "available": bool(device),
        "read_only": True,
        "backend": {
            "available": True,
            "bus_name": BUS_NAME,
            "daemon_version": str(snapshot.get("daemon_version") or ""),
        },
        "expected_panel": {
            "windows_id": EXPECTED_WINDOWS_PANEL_ID,
            "vendor": EXPECTED_PANEL_VENDOR,
            "model": EXPECTED_PANEL_MODEL,
        },
        "device": {
            **dict(device or {}),
            "matches_oem_panel": panel_matches,
            "profiles": profiles,
        } if device is not None else None,
        "active_profile": active,
        "active_profile_readback": active is not None,
        "active_oem_profile": active.get("oem_profile") if active else None,
        "oem_profiles": oem_profiles,
        "blockers": blockers,
    }


def display_color_plan(
    profile: str, *, status: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    if profile not in PROFILE_SPECS:
        raise ValueError("profile must be default or srgb")
    current = dict(status or collect_display_color_status())
    target = PROFILE_SPECS[profile]
    resource = current.get("oem_profiles", {}).get(profile, {})
    return {
        "profile": profile,
        "target": target,
        "target_panel": {
            "windows_id": EXPECTED_WINDOWS_PANEL_ID,
            "vendor": EXPECTED_PANEL_VENDOR,
            "model": EXPECTED_PANEL_MODEL,
        },
        "current_profile": current.get("active_profile"),
        "verified_local_files": list(resource.get("local_files") or []),
        "steps": [
            {"index": 1, "operation": "verify exact internal panel", "state_change": False},
            {"index": 2, "operation": "snapshot current colord association and default profile", "state_change": False},
            {"index": 3, "operation": "reuse a registered exact-hash ICC or explicitly import a verified user copy", "state_change": True, "executed": False},
            {"index": 4, "operation": "associate the imported profile with the internal display", "state_change": True, "executed": False},
            {"index": 5, "operation": "make the selected profile default and verify colord read-back", "state_change": True, "executed": False},
            {"index": 6, "operation": "verify compositor application or restore the snapshot", "state_change": True, "executed": False},
        ],
        "restore": "restore the exact pre-operation colord association/default snapshot",
        "write_count": 0,
        "read_only": True,
        "notice": "dry-run only; no profile was imported, associated, selected, or removed",
    }


def display_color_preflight(
    profile: str, *, status: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    if profile not in PROFILE_SPECS:
        raise ValueError("profile must be default or srgb")
    current = dict(status or collect_display_color_status())
    resource = current.get("oem_profiles", {}).get(profile, {})
    blockers = []
    backend = current.get("backend")
    backend = backend if isinstance(backend, Mapping) else {}
    device = current.get("device")
    device = device if isinstance(device, Mapping) else {}
    if backend.get("available") is not True:
        blockers.append(str(backend.get("reason") or "colord is unavailable"))
    if device.get("matches_oem_panel") is not True:
        blockers.append("the active internal display is not the verified BOE0D55 panel")
    if current.get("active_profile_readback") is not True:
        blockers.append("the current colord default profile cannot be snapshotted")
    if not resource.get("local_files"):
        blockers.append("the selected OEM ICC file is not available by its verified SHA-256")
    if not resource.get("associated"):
        blockers.append("the selected OEM ICC profile is not associated with the internal display")
    if profile == "default":
        blockers.append(
            "temporary Mutter gamma application and exact restore passed; persistent login/suspend lifecycle is not accepted"
        )
    else:
        blockers.append(
            "the current Mutter compositor did not apply the OEM sRGB MHC2 matrix/LUT during temporary validation"
        )
    blockers.append(
        "the control-center system D-Bus contract intentionally has no Apply method"
    )
    read_only_backend_ready = (
        backend.get("available") is True
        and device.get("matches_oem_panel") is True
        and current.get("active_profile_readback") is True
        and bool(resource.get("local_files"))
    )
    return {
        "profile": profile,
        "ready": False,
        "read_only_backend_ready": read_only_backend_ready,
        "blockers": blockers,
        "current_profile": current.get("active_profile"),
        "notice": "read-only preflight; no colord or compositor state was changed",
    }
