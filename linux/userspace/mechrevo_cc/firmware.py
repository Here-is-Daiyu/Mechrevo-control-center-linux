"""Decoding, dry-run planning and guarded writes for this OEM EFI state."""

from __future__ import annotations

import array
import fcntl
import hashlib
import os
import struct
from pathlib import Path
from typing import Any

from .keyboard_light import valid_brightness

OEM_MAGIC_GUID = "9f33f85c-13ca-4fd1-9c4a-96217722c593"
OEM_MAGIC_PATH = Path(
    "/sys/firmware/efi/efivars/"
    f"OemMagicVariable-{OEM_MAGIC_GUID}"
)
OEM_MAGIC_FILE_SIZE = 184
OEM_MAGIC_PAYLOAD_SIZE = 180
OEM_MAGIC_ATTRIBUTES = 0x00000007
OEM_MAGIC_DOOR_PATH = OEM_MAGIC_PATH.with_name(f"OemMagicDoor-{OEM_MAGIC_GUID}")
OEM_MAGIC_PROJECT_ID_OFFSET = 6
OEM_MAGIC_BATTERY_LIMIT_OFFSET = 48
OEM_MAGIC_CHARGE_MAX_OFFSET = 49
OEM_MAGIC_CHARGE_MIN_OFFSET = 50
OEM_MAGIC_AC_RECOVERY_SUPPORT_OFFSET = 94
OEM_MAGIC_AC_RECOVERY_STATUS_OFFSET = 95
OEM_MAGIC_DISPLAY_MODE_OFFSET = 98
OEM_MAGIC_EFIVAR_HEADER_SIZE = 4
EXPECTED_PROJECT_ID = 0x1A

WELCOME_EFFECTS = {
    0x01: "single", 0x02: "breathing", 0x03: "wave", 0x04: "reactive",
    0x05: "rainbow", 0x06: "ripple", 0x09: "marquee", 0x0A: "raindrop",
    0x0E: "aurora", 0x11: "spark", 0x15: "gaming",
}
WELCOME_DIRECTIONS = ("none", "right", "left", "up", "down")
WELCOME_SPEEDS = (10, 7, 5, 3, 1)
# These presets describe the Windows UI. Keep raw values distinguishable.
OEM_BRIGHTNESS_STEPS = (0, 8, 22, 36, 50)

MUX_MODE_VALUES = {"hybrid": 0, "dgpu": 1}
MUX_MODE_NAMES = {value: name for name, value in MUX_MODE_VALUES.items()}
MUX_ACKNOWLEDGEMENT = "I_ACCEPT_MUX_EFI_WRITE"
MUX_WRITE_BACKEND_ENABLED = False
MUX_WRITE_BACKEND_BLOCKER = (
    "the authorized 2026-08-19 MUX run rebooted without reaching Hybrid, "
    "but its pre-reboot write/read-back confirmation was not captured; the "
    "final UserSetDGgpuDirectConnectionSwitch call and failure handling remain "
    "unresolved"
)

# Linux uapi/linux/fs.h.  efivarfs protects variables with the inode immutable
# flag; the writer owns clearing and restoring that one flag around its exact
# image transaction.
FS_IOC_GETFLAGS = 0x80086601
FS_IOC_SETFLAGS = 0x40086602
FS_IMMUTABLE_FL = 0x00000010

GPU_VENDOR_AMD = "0x1002"
GPU_VENDOR_NVIDIA = "0x10de"


class FirmwareStateError(ValueError):
    """The EFI variable is unavailable or does not match the frozen layout."""


def mux_updated_raw(target: str, raw: bytes) -> bytes:
    if target not in MUX_MODE_VALUES:
        raise FirmwareStateError(f"unknown MUX target: {target}")
    current = decode_oem_magic(raw)
    if not current["layout_matches_machine"]:
        raise FirmwareStateError(
            f"OEM EFI Project ID is {current['project_id_hex']}; expected "
            f"0x{EXPECTED_PROJECT_ID:02x}"
        )
    mux = current["mux"]
    if not mux["known_value"]:
        raise FirmwareStateError(
            f"current OemDisplayMode value {mux['raw']} is unknown"
        )
    updated = bytearray(raw)
    updated[int(mux["efivarfs_file_offset"])] = MUX_MODE_VALUES[target]
    return bytes(updated)


def decode_oem_magic(raw: bytes) -> dict[str, Any]:
    if len(raw) != OEM_MAGIC_FILE_SIZE:
        raise FirmwareStateError(
            f"OEM EFI variable is {len(raw)} bytes; expected exactly "
            f"{OEM_MAGIC_FILE_SIZE}"
        )
    attributes = struct.unpack_from("<I", raw)[0]
    if attributes != OEM_MAGIC_ATTRIBUTES:
        raise FirmwareStateError(
            f"OEM EFI attributes are 0x{attributes:08x}; expected "
            f"0x{OEM_MAGIC_ATTRIBUTES:08x}"
        )

    payload = raw[OEM_MAGIC_EFIVAR_HEADER_SIZE:]
    if len(payload) != OEM_MAGIC_PAYLOAD_SIZE:
        raise FirmwareStateError("OEM EFI payload length changed unexpectedly")

    project_id = payload[OEM_MAGIC_PROJECT_ID_OFFSET]
    display_mode = payload[OEM_MAGIC_DISPLAY_MODE_OFFSET]
    battery = {
        "limitation_raw": payload[OEM_MAGIC_BATTERY_LIMIT_OFFSET],
        "charge_maximum_raw": payload[OEM_MAGIC_CHARGE_MAX_OFFSET],
        "charge_minimum_raw": payload[OEM_MAGIC_CHARGE_MIN_OFFSET],
    }
    battery["fields_initialized"] = all(value != 0xFF for value in battery.values())

    return {
        "attributes": attributes,
        "file_size": len(raw),
        "payload_size": len(payload),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "project_id": project_id,
        "project_id_hex": f"0x{project_id:02x}",
        "layout_matches_machine": project_id == EXPECTED_PROJECT_ID,
        "mux": {
            "raw": display_mode,
            "mode": MUX_MODE_NAMES.get(display_mode, "unknown"),
            "known_value": display_mode in MUX_MODE_NAMES,
            "payload_offset": OEM_MAGIC_DISPLAY_MODE_OFFSET,
            "efivarfs_file_offset": (
                OEM_MAGIC_EFIVAR_HEADER_SIZE + OEM_MAGIC_DISPLAY_MODE_OFFSET
            ),
        },
        "battery_protection": battery,
        "ac_recovery": {
            "support_raw": payload[OEM_MAGIC_AC_RECOVERY_SUPPORT_OFFSET],
            "status_raw": payload[OEM_MAGIC_AC_RECOVERY_STATUS_OFFSET],
        },
    }


def read_oem_magic(path: Path = OEM_MAGIC_PATH) -> dict[str, Any]:
    return decode_oem_magic(path.read_bytes())


def _keyboard_welcome(payload: bytes) -> dict[str, Any]:
    """Decode the OEM mirror only. It has no palette or USB flash readback."""
    if payload[6] != EXPECTED_PROJECT_ID or payload[7] != 0x18:
        return {"state": "unsupported"}
    timer, effect = payload[15:23], payload[23:31]
    result: dict[str, Any] = {
        "state": "unknown", "rgb_keyboard_1a": timer.hex(), "rgb_keyboard_08": effect.hex(),
    }
    empty = b"\xff" * 8
    if timer == empty and effect == empty:
        return dict(result, state="empty")
    # Power changes may retain a previous effect in timer[1]. The button
    # updates RGBKeyboard08 independently. Never infer an effect from 1A.
    if (timer[0] != 0x1A or timer[2:4] not in (b"\x00\x00", b"\x01\x04")
            or timer[4:] != bytes(4)):
        return result
    result.update(enabled=bool(timer[2]), timeout=timer[3])
    if effect == empty:
        return dict(result, state="empty")
    if effect[:2] != b"\x08\x03" or effect[5] != 8:
        return result
    name = WELCOME_EFFECTS.get(effect[2])
    if (not name or effect[3] not in WELCOME_SPEEDS or not valid_brightness(effect[4])
            or effect[6] >= len(WELCOME_DIRECTIONS) or not valid_brightness(effect[7])):
        return result
    return dict(result, state="recorded", name=name, speed=effect[3], brightness=effect[4],
                direction=WELCOME_DIRECTIONS[effect[6]], battery_brightness=effect[7],
                uses_oem_brightness_steps=effect[4] in OEM_BRIGHTNESS_STEPS and effect[7] in OEM_BRIGHTNESS_STEPS)


def oem_magic_status(path: Path = OEM_MAGIC_PATH) -> dict[str, Any]:
    try:
        raw = path.read_bytes()
        decoded = decode_oem_magic(raw)
    except (OSError, FirmwareStateError) as error:
        return {
            "available": False,
            "path": str(path),
            "error": str(error),
        }
    return {"available": True, "path": str(path), **decoded,
            "keyboard_welcome": _keyboard_welcome(raw[OEM_MAGIC_EFIVAR_HEADER_SIZE:])}


def _read_inode_flags(path: Path) -> int:
    flags = array.array("L", [0])
    try:
        with path.open("rb", buffering=0) as handle:
            fcntl.ioctl(handle.fileno(), FS_IOC_GETFLAGS, flags, True)
    except OSError as error:
        raise FirmwareStateError(
            f"cannot query inode flags for {path}: {error}"
        ) from error
    return int(flags[0])


def _write_inode_flags(path: Path, flags: int) -> None:
    value = array.array("L", [flags])
    try:
        with path.open("rb", buffering=0) as handle:
            fcntl.ioctl(handle.fileno(), FS_IOC_SETFLAGS, value, True)
    except OSError as error:
        raise FirmwareStateError(
            f"cannot set inode flags 0x{flags:x} for {path}: {error}"
        ) from error


def oem_magic_inode_flags_status(
    path: Path = OEM_MAGIC_PATH,
) -> dict[str, Any]:
    try:
        flags = _read_inode_flags(path)
    except FirmwareStateError as error:
        return {
            "available": False,
            "path": str(path),
            "error": str(error),
        }
    return {
        "available": True,
        "path": str(path),
        "flags": flags,
        "flags_hex": f"0x{flags:x}",
        "immutable": bool(flags & FS_IMMUTABLE_FL),
    }


def mux_firmware_plan(target: str, raw: bytes) -> dict[str, Any]:
    current = decode_oem_magic(raw)
    mux = current["mux"]
    updated = mux_updated_raw(target, raw)
    target_value = MUX_MODE_VALUES[target]
    changed_offsets = [
        index for index, (before, after) in enumerate(zip(raw, updated))
        if before != after
    ]
    return {
        "target": target,
        "target_raw": target_value,
        "current": mux["mode"],
        "current_raw": mux["raw"],
        "change_required": bool(changed_offsets),
        "write_backend_enabled": MUX_WRITE_BACKEND_ENABLED,
        "validation_result": "failed-post-reboot-20260819",
        "efivarfs_path": str(OEM_MAGIC_PATH),
        "input_sha256": current["sha256"],
        "output_sha256": hashlib.sha256(updated).hexdigest(),
        "changed_file_offsets": changed_offsets,
        "changed_payload_offsets": [
            offset - OEM_MAGIC_EFIVAR_HEADER_SIZE for offset in changed_offsets
        ],
        "write_shape": (
            "read and validate the complete 184-byte efivarfs file; preserve "
            "the 4-byte attributes header and every payload byte except "
            "OemDisplayMode; write the complete variable; read back and "
            "compare before reboot"
        ),
        "oem_commit_semantics": (
            "same-source DefaultTool IL shows that OemDisplayMode is handled "
            "by the normal byte SetFwVars overload, which locks, serializes "
            "the complete NVRAM_STRUCT, and synchronously calls WriteUefi; "
            "the mode-switch dirty setters exclude OemDisplayMode, and the "
            "3000 ms value belongs to SetFwBufferTesting rather than a commit "
            "timer; the final protected UserSetDGgpuDirectConnectionSwitch "
            "call remains unobserved"
        ),
        "blocked_apply_reasons": [
            "the OEM UserSetDGgpuDirectConnectionSwitch method was not JIT-"
            "captured, so its final setter call and failure/restart handling "
            "are not directly proven",
            MUX_WRITE_BACKEND_BLOCKER,
        ],
        "inode_flag_contract": (
            "query exact inode flags; clear only FS_IMMUTABLE_FL while the "
            "complete-image write/read-back/rollback transaction is active; "
            "restore and verify the original flags before returning"
        ),
        "notice": "dry-run only; no EFI, ACPI, EC, NVIDIA, or MUX write was executed",
    }


def mux_preflight(
    target: str,
    raw: bytes,
    *,
    machine_exact_match: bool,
    ac_online: bool | None,
    euid: int | None = None,
    drm_users: list[dict[str, Any]] | None = None,
    graphical_sessions: list[dict[str, Any]] | None = None,
    connected_connectors: list[str] | None = None,
    inode_flags: int | None = None,
    reboot_available: bool = True,
    host_scan_complete: bool | None = None,
    host_scan_errors: list[str] | None = None,
) -> dict[str, Any]:
    """Validate the host state before a persistent MUX EFI write.

    This is deliberately stricter than the file-image writer.  A correct EFI
    byte is not enough: changing the display owner while a compositor or
    NVIDIA client still holds DRM devices can leave the current session
    unusable.  Physical connector presence is topology information, not proof
    of an active graphical session.  The caller must run this as root and
    provide a complete device-user scan before the write gate can open.
    """
    if target not in MUX_MODE_VALUES:
        raise FirmwareStateError(f"unknown MUX target: {target}")
    current = decode_oem_magic(raw)
    change_required = current["mux"]["mode"] != target
    users = list(drm_users or [])
    sessions = list(graphical_sessions or [])
    informational_users = []
    blocking_users = []
    for user in users:
        nodes = [str(node) for node in user.get("device_nodes", [])]
        passive_seat_manager = (
            user.get("comm") in ("systemd", "systemd-logind")
            and bool(nodes)
            and all(
                node.startswith("/dev/dri/card")
                and node.removeprefix("/dev/dri/card").isdigit()
                for node in nodes
            )
        )
        (informational_users if passive_seat_manager else blocking_users).append(user)
    connectors = list(connected_connectors or [])
    blockers: list[str] = []
    if not machine_exact_match:
        blockers.append("exact DMI/BIOS match failed")
    if (euid if euid is not None else os.geteuid()) != 0:
        blockers.append("MUX EFI writes require root")
    if ac_online is not True:
        blockers.append("AC power is not confirmed online")
    if not reboot_available:
        blockers.append("a system reboot mechanism is unavailable")
    if not current["layout_matches_machine"]:
        blockers.append("OEM EFI Project ID/layout does not match this machine")
    if not current["mux"]["known_value"]:
        blockers.append("current OemDisplayMode value is unknown")
    if change_required and not MUX_WRITE_BACKEND_ENABLED:
        blockers.append(MUX_WRITE_BACKEND_BLOCKER)
    if inode_flags is None:
        blockers.append("OEM EFI inode flags could not be queried")
    if change_required:
        if host_scan_complete is not True or host_scan_errors:
            blockers.append("complete process/session scan is not confirmed")
        if sessions:
            blockers.append("graphical login sessions are still active")
        if blocking_users:
            blockers.append("DRM/NVIDIA device nodes still have open users")
    return {
        "ready": not blockers,
        "target": target,
        "current": current["mux"]["mode"],
        "current_raw": current["mux"]["raw"],
        "change_required": change_required,
        "write_backend_enabled": MUX_WRITE_BACKEND_ENABLED,
        "machine_exact_match": machine_exact_match,
        "ac_online": ac_online,
        "drm_users": users,
        "blocking_drm_users": blocking_users,
        "informational_drm_users": informational_users,
        "graphical_sessions": sessions,
        "host_scan_complete": host_scan_complete is True and not host_scan_errors,
        "host_scan_errors": list(host_scan_errors or []),
        "connected_connectors": connectors,
        "connected_connectors_informational": True,
        "inode_flags": inode_flags,
        "inode_flags_hex": f"0x{inode_flags:x}" if inode_flags is not None else None,
        "inode_immutable": (
            bool(inode_flags & FS_IMMUTABLE_FL)
            if inode_flags is not None else None
        ),
        "writer_owns_immutable_transition": True,
        "reboot_available": reboot_available,
        "blockers": blockers,
        "notice": (
            "read-only MUX preflight; no EFI write or reboot was executed"
        ),
    }


def write_mux_firmware(
    target: str,
    *,
    path: Path = OEM_MAGIC_PATH,
    expected_input_sha256: str,
) -> dict[str, Any]:
    try:
        before = path.read_bytes()
    except OSError as error:
        raise FirmwareStateError(f"cannot read {path}: {error}") from error
    actual_digest = hashlib.sha256(before).hexdigest()
    if actual_digest != expected_input_sha256.lower():
        raise FirmwareStateError(
            f"OEM EFI input SHA-256 changed: expected {expected_input_sha256}, "
            f"got {actual_digest}"
        )
    updated = mux_updated_raw(target, before)
    if updated == before:
        decoded = decode_oem_magic(before)
        return {
            "changed": False,
            "target": target,
            "before_sha256": actual_digest,
            "after_sha256": actual_digest,
            "verified_mode": decoded["mux"]["mode"],
            "reboot_required": False,
        }

    original_inode_flags = _read_inode_flags(path)
    writable_inode_flags = original_inode_flags & ~FS_IMMUTABLE_FL
    immutable_cleared = writable_inode_flags != original_inode_flags
    if immutable_cleared:
        clear_error = _set_and_verify_inode_flags(path, writable_inode_flags)
        if clear_error is not None:
            restore_error = _set_and_verify_inode_flags(path, original_inode_flags)
            detail = f"cannot clear only FS_IMMUTABLE_FL: {clear_error}"
            if restore_error is not None:
                detail += f"; original inode flags could not be restored: {restore_error}"
            raise FirmwareStateError(detail)

    write_attempted = False
    transaction_error: BaseException | None = None
    result: dict[str, Any] | None = None
    try:
        try:
            with path.open("r+b", buffering=0) as handle:
                write_attempted = True
                written = handle.write(updated)
                if written != len(updated):
                    raise FirmwareStateError(
                        f"short efivarfs write: wrote {written} of {len(updated)} bytes"
                    )
        except (OSError, FirmwareStateError) as error:
            failure = (
                error if isinstance(error, FirmwareStateError) else
                FirmwareStateError(f"cannot write {path}: {error}")
            )
            if not write_attempted:
                raise failure
            rollback_error = _restore_exact_image(path, before)
            if rollback_error is not None:
                raise FirmwareStateError(
                    f"{failure}; rollback to the original 184-byte image also "
                    f"failed: {rollback_error}"
                )
            raise FirmwareStateError(
                f"{failure}; original 184-byte image was restored and verified"
            )

        try:
            after = path.read_bytes()
        except OSError as error:
            verification_error: Exception = FirmwareStateError(
                f"cannot read back {path} after write: {error}"
            )
        else:
            try:
                if after != updated:
                    raise FirmwareStateError(
                        "OEM EFI read-back differs from the exact planned "
                        "184-byte image"
                    )
                decoded = decode_oem_magic(after)
                if decoded["mux"]["mode"] != target:
                    raise FirmwareStateError(
                        f"OEM EFI read-back mode is {decoded['mux']['mode']!r}; "
                        f"expected {target!r}"
                    )
            except FirmwareStateError as error:
                verification_error = error
            else:
                verification_error = None

        if verification_error is not None:
            rollback_error = _restore_exact_image(path, before)
            if rollback_error is not None:
                raise FirmwareStateError(
                    f"{verification_error}; rollback to the original 184-byte "
                    f"image also failed: {rollback_error}"
                )
            raise FirmwareStateError(
                f"{verification_error}; original 184-byte image was restored "
                "and verified"
            )

        result = {
            "changed": True,
            "target": target,
            "before_sha256": actual_digest,
            "after_sha256": hashlib.sha256(after).hexdigest(),
            "verified_mode": decoded["mux"]["mode"],
            "reboot_required": True,
            "inode_flags_before": original_inode_flags,
            "immutable_cleared_for_transaction": immutable_cleared,
            "rollback_boundary": (
                "the variable is verified before reboot; automatic rollback after a "
                "successful firmware commit is not available"
            ),
        }
    except BaseException as error:
        transaction_error = error

    if transaction_error is not None:
        emergency_rollback_error = _restore_exact_image_if_needed(path, before)
        if emergency_rollback_error is not None:
            transaction_error = FirmwareStateError(
                f"{transaction_error}; emergency rollback to the original "
                f"184-byte image failed: {emergency_rollback_error}"
            )

    flag_restore_error = (
        _set_and_verify_inode_flags(path, original_inode_flags)
        if immutable_cleared else None
    )
    if flag_restore_error is not None:
        prefix = f"{transaction_error}; " if transaction_error is not None else ""
        raise FirmwareStateError(
            f"{prefix}CRITICAL: original inode flags 0x{original_inode_flags:x} "
            f"could not be restored and verified: {flag_restore_error}"
        )
    if transaction_error is not None:
        raise transaction_error
    if result is None:
        raise FirmwareStateError("MUX EFI transaction ended without a result")
    result["inode_flags_restored"] = True
    return result


def _set_and_verify_inode_flags(path: Path, flags: int) -> str | None:
    try:
        _write_inode_flags(path, flags)
        actual = _read_inode_flags(path)
    except FirmwareStateError as error:
        return str(error)
    if actual != flags:
        return f"read back 0x{actual:x}; expected exactly 0x{flags:x}"
    return None


def mux_door_status(path: Path = OEM_MAGIC_DOOR_PATH) -> dict[str, Any]:
    """Only the fixed OemMagicDoor companion; never search other variables."""
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return {"exists": False, "sha256": None, "raw_hex": None, "inode_flags": None}
    if len(raw) != 5 or raw[:4] != OEM_MAGIC_ATTRIBUTES.to_bytes(4, "little") or raw[4] not in (0, 1):
        raise FirmwareStateError("OemMagicDoor layout/attributes/value are outside the frozen 4+1 byte contract")
    return {"exists": True, "sha256": hashlib.sha256(raw).hexdigest(),
            "raw_hex": raw.hex(), "inode_flags": _read_inode_flags(path)}


def unlock_mux_door(*, expected_input_sha256: str | None,
                    path: Path = OEM_MAGIC_DOOR_PATH) -> dict[str, Any]:
    """open-revo's fixed key=1 handshake, with exact readback and flag recovery.

    Win32's non-Ex firmware API uses NV|BS|RT attributes; efivarfs requires that
    four-byte header explicitly, including when creating the companion variable.
    The successful key is left at 1, as upstream does. No platform/ROMID write.
    """
    state = mux_door_status(path)
    if state["sha256"] != expected_input_sha256:
        raise FirmwareStateError("OemMagicDoor changed since its saved baseline")
    before = bytes.fromhex(state["raw_hex"]) if state["exists"] else None
    updated = OEM_MAGIC_ATTRIBUTES.to_bytes(4, "little") + b"\x01"
    flags = state["inode_flags"]
    attempted = False
    error: BaseException | None = None
    try:
        if flags is not None and flags & FS_IMMUTABLE_FL:
            failure = _set_and_verify_inode_flags(path, flags & ~FS_IMMUTABLE_FL)
            if failure:
                raise FirmwareStateError(f"cannot unlock OemMagicDoor inode: {failure}")
        with path.open("r+b" if before is not None else "xb", buffering=0) as handle:
            attempted = True
            if handle.write(updated) != len(updated):
                raise FirmwareStateError("short OemMagicDoor write")
        if path.read_bytes() != updated:
            raise FirmwareStateError("OemMagicDoor readback differs from the exact key image")
    except BaseException as caught:
        error = caught
        if attempted:
            if before is not None:
                recovery = _restore_exact_image_if_needed(path, before)
            else:
                try:
                    # Only remove the variable created by this transaction.
                    if path.read_bytes() != updated:
                        raise FirmwareStateError("new door image is unconfirmed; retain it for recovery")
                    current_flags = _read_inode_flags(path)
                    failure = _set_and_verify_inode_flags(path, current_flags & ~FS_IMMUTABLE_FL)
                    if failure:
                        raise FirmwareStateError(failure)
                    path.unlink()
                    if path.exists():
                        raise FirmwareStateError("new OemMagicDoor was not removed")
                    recovery = None
                except (OSError, FirmwareStateError) as failed:
                    recovery = str(failed)
            if recovery:
                error = FirmwareStateError(f"{caught}; OemMagicDoor recovery unconfirmed: {recovery}")
    finally:
        if flags is not None and flags & FS_IMMUTABLE_FL:
            failure = _set_and_verify_inode_flags(path, flags)
            if failure:
                error = FirmwareStateError(f"{error or ''}; OemMagicDoor original flags recovery failed: {failure}")
    if error is not None:
        raise error
    return {"before": state, "after_sha256": hashlib.sha256(updated).hexdigest(),
            "created": before is None, "key": 1, "readback_verified": True,
            "original_inode_flags_restored": True, "left_unlocked_as_upstream": True}


def _restore_exact_image(path: Path, original: bytes) -> str | None:
    try:
        with path.open("r+b", buffering=0) as handle:
            written = handle.write(original)
            if written != len(original):
                return (
                    f"short rollback write: wrote {written} of "
                    f"{len(original)} bytes"
                )
        restored = path.read_bytes()
    except OSError as error:
        return str(error)
    if restored != original:
        return "rollback read-back differs from the original image"
    return None


def _restore_exact_image_if_needed(path: Path, original: bytes) -> str | None:
    try:
        current = path.read_bytes()
    except OSError:
        current = None
    if current == original:
        return None
    return _restore_exact_image(path, original)


def verify_mux_post_reboot(
    target: str,
    raw: bytes,
    drm_topology: dict[str, Any],
    *,
    machine_exact_match: bool,
) -> dict[str, Any]:
    """Corroborate the persistent MUX result after the required reboot."""
    if target not in MUX_MODE_VALUES:
        raise FirmwareStateError(f"unknown MUX target: {target}")
    firmware = decode_oem_magic(raw)
    cards = list(drm_topology.get("cards", []))
    expected_owner = GPU_VENDOR_AMD if target == "hybrid" else GPU_VENDOR_NVIDIA
    vendors = {str(card.get("vendor", "")).lower() for card in cards}
    boot_cards = [card for card in cards if card.get("boot_vga") == "1"]
    connected_internal = []
    for card in cards:
        for connector in card.get("connectors", []):
            name = str(connector.get("name", ""))
            if connector.get("status") == "connected" and "-edp-" in name.lower():
                connected_internal.append({
                    "connector": name,
                    "card": card.get("name"),
                    "vendor": card.get("vendor"),
                    "pci_address": card.get("pci_address"),
                })

    checks = [
        {
            "name": "exact-machine",
            "passed": machine_exact_match,
            "actual": machine_exact_match,
            "expected": True,
        },
        {
            "name": "efi-mode",
            "passed": firmware["mux"]["mode"] == target,
            "actual": firmware["mux"]["mode"],
            "expected": target,
        },
        {
            "name": "amd-drm-enumerated",
            "passed": GPU_VENDOR_AMD in vendors,
            "actual": sorted(vendors),
            "expected": GPU_VENDOR_AMD,
        },
        {
            "name": "nvidia-drm-enumerated",
            "passed": GPU_VENDOR_NVIDIA in vendors,
            "actual": sorted(vendors),
            "expected": GPU_VENDOR_NVIDIA,
        },
        {
            "name": "boot-vga-owner",
            "passed": (
                len(boot_cards) == 1
                and str(boot_cards[0].get("vendor", "")).lower() == expected_owner
            ),
            "actual": [
                {"card": card.get("name"), "vendor": card.get("vendor")}
                for card in boot_cards
            ],
            "expected": expected_owner,
        },
        {
            "name": "connected-internal-panel-owner",
            "passed": (
                bool(connected_internal)
                and all(
                    str(item.get("vendor", "")).lower() == expected_owner
                    for item in connected_internal
                )
            ),
            "actual": connected_internal,
            "expected": expected_owner,
        },
    ]
    failed = [check["name"] for check in checks if not check["passed"]]
    return {
        "status": "PASS" if not failed else "FAIL",
        "target": target,
        "expected_display_owner_vendor": expected_owner,
        "check_count": len(checks),
        "failed_count": len(failed),
        "failed_checks": failed,
        "checks": checks,
        "firmware": firmware,
        "drm_topology": drm_topology,
        "notice": "read-only post-reboot verification; no EFI or MUX write occurred",
    }
