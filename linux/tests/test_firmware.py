from __future__ import annotations

import hashlib
import io
import sys
import tempfile
import unittest
from argparse import Namespace
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock


USERSPACE = Path(__file__).resolve().parents[1] / "userspace"
sys.path.insert(0, str(USERSPACE))

from mechrevo_cc.firmware import (  # noqa: E402
    FS_IMMUTABLE_FL,
    FirmwareStateError,
    MUX_WRITE_BACKEND_BLOCKER,
    OEM_MAGIC_ATTRIBUTES,
    OEM_MAGIC_DISPLAY_MODE_OFFSET,
    OEM_MAGIC_EFIVAR_HEADER_SIZE,
    OEM_MAGIC_FILE_SIZE,
    OEM_MAGIC_PAYLOAD_SIZE,
    decode_oem_magic,
    mux_firmware_plan,
    mux_preflight,
    verify_mux_post_reboot,
    write_mux_firmware,
    mux_door_status,
    unlock_mux_door,
)
from mechrevo_cc import firmware as firmware_module  # noqa: E402
from mechrevo_cc.__main__ import command_apply_mux  # noqa: E402


def synthetic_oem_magic(display_mode: int = 1) -> bytes:
    payload = bytearray([0xFF] * OEM_MAGIC_PAYLOAD_SIZE)
    payload[6] = 0x1A
    payload[OEM_MAGIC_DISPLAY_MODE_OFFSET] = display_mode
    return OEM_MAGIC_ATTRIBUTES.to_bytes(4, "little") + payload


class FakeInodeFlags:
    def __init__(self, flags: int = FS_IMMUTABLE_FL) -> None:
        self.flags = flags
        self.writes: list[int] = []

    def read(self, _path: Path) -> int:
        return self.flags

    def write(self, _path: Path, flags: int) -> None:
        self.writes.append(flags)
        self.flags = flags


class FirmwareTests(unittest.TestCase):
    def test_welcome_mirror_never_substitutes_timer_effect_or_color_for_direction(self):
        raw = bytearray(synthetic_oem_magic())
        raw[4 + 7] = 0x18
        raw[4 + 15:4 + 31] = bytes.fromhex("1a00010400000000 0803150532080000")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "efivar"

            def read():
                path.write_bytes(raw)
                return firmware_module.oem_magic_status(path)["keyboard_welcome"]

            actual = read()
            self.assertTrue(actual["enabled"])
            self.assertTrue(actual["uses_oem_brightness_steps"])
            self.assertEqual((actual["name"], actual["speed"], actual["brightness"],
                              actual["direction"], actual["battery_brightness"]),
                             ("gaming", 5, 50, "none", 0))
            raw[4 + 27], raw[4 + 30] = 100, 79
            actual = read()
            self.assertEqual((actual["brightness"], actual["battery_brightness"]), (100, 79))
            self.assertFalse(actual["uses_oem_brightness_steps"])
            raw[4 + 27] = 101
            self.assertEqual(read()["state"], "unknown")
            raw[4 + 15:4 + 31] = bytes.fromhex("1a15000000000000 0803030524080216")
            actual = read()
            self.assertFalse(actual["enabled"])
            self.assertEqual((actual["name"], actual["direction"], actual["battery_brightness"]),
                             ("wave", "left", 22))
            raw[4 + 23:4 + 31] = b"\xff" * 8
            self.assertEqual(read()["state"], "empty")
            raw[4 + 23:4 + 31] = bytes.fromhex("0802030524080201")
            self.assertEqual(read()["state"], "unknown")
            raw[4 + 7] = 7  # Application enumeration, not this EFI keyboard type.
            self.assertEqual(read()["state"], "unsupported")

    def test_door_existing_and_new_exact_key_and_original_flags(self):
        for before in (None, b"\x07\0\0\0\0", b"\x07\0\0\0\1"):
            with self.subTest(before=before), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "door"
                flags = FakeInodeFlags(FS_IMMUTABLE_FL | 0x20)
                if before is not None:
                    path.write_bytes(before)
                with mock.patch.object(firmware_module, "_read_inode_flags", flags.read), \
                        mock.patch.object(firmware_module, "_write_inode_flags", flags.write):
                    result = unlock_mux_door(path=path,
                        expected_input_sha256=hashlib.sha256(before).hexdigest() if before else None)
                    self.assertEqual(path.read_bytes(), b"\x07\0\0\0\1")
                    self.assertEqual(result["created"], before is None)
                    self.assertTrue(result["readback_verified"])
                    self.assertEqual(flags.flags, FS_IMMUTABLE_FL | 0x20)
                    self.assertEqual(flags.writes, [] if before is None else [0x20, FS_IMMUTABLE_FL | 0x20])

    def test_door_stale_and_unknown_contract_never_open_for_writing(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "door"
            for raw in (b"\x07\0\0\0\0", b"\x07\0\0\0\2", b"\x03\0\0\0\1", b"bad"):
                path.write_bytes(raw)
                with mock.patch.object(firmware_module, "_read_inode_flags", return_value=0), \
                        mock.patch.object(firmware_module, "_write_inode_flags") as flags:
                    with self.assertRaises(FirmwareStateError):
                        unlock_mux_door(path=path, expected_input_sha256=None)
                    self.assertEqual(path.read_bytes(), raw)
                    flags.assert_not_called()

    def test_door_interrupt_or_readback_failure_restores_existing_image_and_flags(self):
        real_read = Path.read_bytes
        before = b"\x07\0\0\0\0"
        for fault in (OSError("unreadable"), KeyboardInterrupt(), b"corrupt"):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "door"
                path.write_bytes(before)
                flags = FakeInodeFlags()
                calls = 0
                def read(candidate):
                    nonlocal calls
                    calls += 1
                    if calls == 2:
                        if isinstance(fault, BaseException):
                            raise fault
                        return fault
                    return real_read(candidate)
                with mock.patch.object(firmware_module, "_read_inode_flags", flags.read), \
                        mock.patch.object(firmware_module, "_write_inode_flags", flags.write), \
                        mock.patch.object(Path, "read_bytes", read):
                    with self.assertRaises((OSError, FirmwareStateError, KeyboardInterrupt)):
                        unlock_mux_door(path=path, expected_input_sha256=hashlib.sha256(before).hexdigest())
                self.assertEqual(path.read_bytes(), before)
                self.assertEqual(flags.flags, FS_IMMUTABLE_FL)

    def test_door_short_write_and_new_image_uncertainty_are_reported(self):
        real_open = Path.open
        for existing in (True, False):
            with self.subTest(existing=existing), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "door"
                before = b"\x07\0\0\0\0"
                if existing:
                    path.write_bytes(before)
                flags = FakeInodeFlags()
                writes = 0
                class ShortWriter:
                    def __init__(self, handle): self.handle = handle
                    def __enter__(self): return self
                    def __exit__(self, *args): self.handle.close()
                    def write(self, data): return self.handle.write(data[:2])
                def opened(candidate, mode="r", **kwargs):
                    nonlocal writes
                    handle = real_open(candidate, mode, **kwargs)
                    if mode in ("r+b", "xb"):
                        writes += 1
                        if writes == 1:
                            return ShortWriter(handle)
                    return handle
                with mock.patch.object(firmware_module, "_read_inode_flags", flags.read), \
                        mock.patch.object(firmware_module, "_write_inode_flags", flags.write), \
                        mock.patch.object(Path, "open", opened):
                    with self.assertRaisesRegex(FirmwareStateError, "short OemMagicDoor") as caught:
                        unlock_mux_door(path=path, expected_input_sha256=hashlib.sha256(before).hexdigest() if existing else None)
                if existing:
                    self.assertEqual(path.read_bytes(), before)
                    self.assertEqual(flags.flags, FS_IMMUTABLE_FL)
                else:
                    self.assertIn("recovery unconfirmed", str(caught.exception))
                    self.assertTrue(path.exists())  # Do not delete an unconfirmed new variable.

    def test_door_new_confirmed_key_is_removed_on_verification_interrupt(self):
        real_read = Path.read_bytes
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "door"
            flags = FakeInodeFlags()
            calls = 0
            def read(candidate):
                nonlocal calls
                calls += 1
                if calls == 2: raise KeyboardInterrupt()
                return real_read(candidate)
            with mock.patch.object(firmware_module, "_read_inode_flags", flags.read), \
                    mock.patch.object(firmware_module, "_write_inode_flags", flags.write), \
                    mock.patch.object(Path, "read_bytes", read):
                with self.assertRaises(KeyboardInterrupt):
                    unlock_mux_door(path=path, expected_input_sha256=None)
            self.assertFalse(path.exists())

    def test_door_flags_failure_never_claims_success(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "door"
            raw = b"\x07\0\0\0\0"
            path.write_bytes(raw)
            flags = FakeInodeFlags()
            def write(candidate, value):
                if value != FS_IMMUTABLE_FL:
                    flags.write(candidate, value)
            with mock.patch.object(firmware_module, "_read_inode_flags", flags.read), \
                    mock.patch.object(firmware_module, "_write_inode_flags", write):
                with self.assertRaisesRegex(FirmwareStateError, "original flags recovery failed"):
                    unlock_mux_door(path=path, expected_input_sha256=hashlib.sha256(raw).hexdigest())

    def test_mux_cli_writer_is_hard_disabled_after_reboot_failure(self) -> None:
        stderr = io.StringIO()
        with redirect_stderr(stderr), mock.patch(
            "mechrevo_cc.__main__.oem_magic_status"
        ) as read_firmware, mock.patch(
            "mechrevo_cc.__main__.os.geteuid"
        ) as read_euid:
            result = command_apply_mux(Namespace(
                target="hybrid",
                acknowledge="I_ACCEPT_MUX_EFI_WRITE",
            ))
        self.assertEqual(result, 2)
        self.assertIn("pre-reboot write/read-back confirmation was not captured", stderr.getvalue())
        read_firmware.assert_not_called()
        read_euid.assert_not_called()

    def test_decode_freezes_current_machine_layout(self) -> None:
        decoded = decode_oem_magic(synthetic_oem_magic())
        self.assertEqual(decoded["file_size"], OEM_MAGIC_FILE_SIZE)
        self.assertEqual(decoded["project_id_hex"], "0x1a")
        self.assertTrue(decoded["layout_matches_machine"])
        self.assertEqual(decoded["mux"]["mode"], "dgpu")
        self.assertFalse(decoded["battery_protection"]["fields_initialized"])

    def test_mux_plan_changes_only_oem_display_mode(self) -> None:
        plan = mux_firmware_plan("hybrid", synthetic_oem_magic(display_mode=1))
        expected_file_offset = (
            OEM_MAGIC_EFIVAR_HEADER_SIZE + OEM_MAGIC_DISPLAY_MODE_OFFSET
        )
        self.assertTrue(plan["change_required"])
        self.assertEqual(plan["current"], "dgpu")
        self.assertEqual(plan["target"], "hybrid")
        self.assertEqual(plan["changed_file_offsets"], [expected_file_offset])
        self.assertEqual(
            plan["changed_payload_offsets"], [OEM_MAGIC_DISPLAY_MODE_OFFSET]
        )
        self.assertFalse(plan["write_backend_enabled"])
        self.assertEqual(plan["validation_result"], "failed-post-reboot-20260819")
        self.assertIn(MUX_WRITE_BACKEND_BLOCKER, plan["blocked_apply_reasons"])
        self.assertEqual(len(plan["blocked_apply_reasons"]), 2)

    def test_mux_plan_reports_noop_without_inventing_a_write(self) -> None:
        plan = mux_firmware_plan("dgpu", synthetic_oem_magic(display_mode=1))
        self.assertFalse(plan["change_required"])
        self.assertEqual(plan["changed_file_offsets"], [])
        self.assertEqual(plan["input_sha256"], plan["output_sha256"])

    def test_mux_preflight_blocks_users_but_connectors_are_informational(self) -> None:
        result = mux_preflight(
            "hybrid",
            synthetic_oem_magic(display_mode=1),
            machine_exact_match=True,
            ac_online=True,
            euid=0,
            drm_users=[{"pid": 1, "comm": "gnome-shell"}],
            host_scan_complete=True,
            connected_connectors=["card1-eDP-1"],
            inode_flags=FS_IMMUTABLE_FL,
            reboot_available=True,
        )
        self.assertFalse(result["ready"])
        self.assertIn("DRM/NVIDIA device nodes still have open users", result["blockers"])
        self.assertIn(MUX_WRITE_BACKEND_BLOCKER, result["blockers"])
        self.assertEqual(len(result["blockers"]), 2)
        self.assertTrue(result["connected_connectors_informational"])
        self.assertTrue(result["inode_immutable"])

    def test_mux_preflight_blocks_failed_write_backend_without_device_users(self) -> None:
        result = mux_preflight(
            "hybrid",
            synthetic_oem_magic(display_mode=1),
            machine_exact_match=True,
            ac_online=True,
            euid=0,
            host_scan_complete=True,
            connected_connectors=["card1-eDP-1"],
            inode_flags=FS_IMMUTABLE_FL,
            reboot_available=True,
        )
        self.assertFalse(result["ready"])
        self.assertFalse(result["write_backend_enabled"])
        self.assertEqual(result["blockers"], [MUX_WRITE_BACKEND_BLOCKER])

    def test_mux_preflight_blocks_graphical_session(self) -> None:
        result = mux_preflight(
            "hybrid",
            synthetic_oem_magic(display_mode=1),
            machine_exact_match=True,
            ac_online=True,
            euid=0,
            host_scan_complete=True,
            graphical_sessions=[{"id": "2", "type": "wayland", "state": "active"}],
            inode_flags=FS_IMMUTABLE_FL,
            reboot_available=True,
        )
        self.assertFalse(result["ready"])
        self.assertIn(
            "graphical login sessions are still active", result["blockers"]
        )

    def test_mux_preflight_treats_passive_seat_card_fds_as_information(self) -> None:
        passive = [
            {"pid": 1, "comm": "systemd", "device_nodes": ["/dev/dri/card1"]},
            {
                "pid": 969,
                "comm": "systemd-logind",
                "device_nodes": ["/dev/dri/card1"],
            },
        ]
        result = mux_preflight(
            "hybrid",
            synthetic_oem_magic(display_mode=1),
            machine_exact_match=True,
            ac_online=True,
            euid=0,
            drm_users=passive,
            host_scan_complete=True,
            inode_flags=FS_IMMUTABLE_FL,
            reboot_available=True,
        )
        self.assertFalse(result["ready"])
        self.assertEqual(result["blocking_drm_users"], [])
        self.assertEqual(result["informational_drm_users"], passive)
        self.assertEqual(result["blockers"], [MUX_WRITE_BACKEND_BLOCKER])

    def test_mux_preflight_never_accepts_incomplete_scan_as_idle_gpu(self) -> None:
        with mock.patch.object(firmware_module, "MUX_WRITE_BACKEND_ENABLED", True):
            for complete, errors in ((None, []), (False, []), (True, ["permission denied"])):
                result = mux_preflight("hybrid", synthetic_oem_magic(),
                    machine_exact_match=True, ac_online=True, euid=0,
                    inode_flags=0, host_scan_complete=complete, host_scan_errors=errors)
                self.assertFalse(result["ready"])
                self.assertIn("complete process/session scan is not confirmed", result["blockers"])

    def test_mux_preflight_allows_noop_without_graphics_blocker(self) -> None:
        result = mux_preflight(
            "dgpu",
            synthetic_oem_magic(display_mode=1),
            machine_exact_match=True,
            ac_online=True,
            euid=0,
            inode_flags=0,
            reboot_available=True,
        )
        self.assertTrue(result["ready"])
        self.assertFalse(result["change_required"])

    def test_decode_rejects_layout_or_unknown_mode(self) -> None:
        with self.assertRaisesRegex(FirmwareStateError, "expected exactly"):
            decode_oem_magic(synthetic_oem_magic()[:-1])
        with self.assertRaisesRegex(FirmwareStateError, "unknown"):
            mux_firmware_plan("hybrid", synthetic_oem_magic(display_mode=2))

    def test_mux_writer_changes_and_verifies_only_the_named_byte(self) -> None:
        before = synthetic_oem_magic(display_mode=1)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "OemMagicVariable"
            path.write_bytes(before)
            result = write_mux_firmware(
                "hybrid",
                path=path,
                expected_input_sha256=hashlib.sha256(before).hexdigest(),
            )
            after = path.read_bytes()

        changed = [
            index for index, (old, new) in enumerate(zip(before, after))
            if old != new
        ]
        self.assertEqual(changed, [
            OEM_MAGIC_EFIVAR_HEADER_SIZE + OEM_MAGIC_DISPLAY_MODE_OFFSET
        ])
        self.assertTrue(result["changed"])
        self.assertEqual(result["verified_mode"], "hybrid")
        self.assertTrue(result["reboot_required"])

    def test_mux_writer_clears_and_restores_only_immutable_flag(self) -> None:
        before = synthetic_oem_magic(display_mode=1)
        flags = FakeInodeFlags(FS_IMMUTABLE_FL | 0x20)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "OemMagicVariable"
            path.write_bytes(before)
            with mock.patch.object(
                firmware_module, "_read_inode_flags", flags.read
            ), mock.patch.object(
                firmware_module, "_write_inode_flags", flags.write
            ):
                result = write_mux_firmware(
                    "hybrid",
                    path=path,
                    expected_input_sha256=hashlib.sha256(before).hexdigest(),
                )

        self.assertEqual(flags.writes, [0x20, FS_IMMUTABLE_FL | 0x20])
        self.assertEqual(flags.flags, FS_IMMUTABLE_FL | 0x20)
        self.assertTrue(result["immutable_cleared_for_transaction"])
        self.assertTrue(result["inode_flags_restored"])

    def test_mux_writer_noop_does_not_rewrite_or_require_reboot(self) -> None:
        before = synthetic_oem_magic(display_mode=1)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "OemMagicVariable"
            path.write_bytes(before)
            result = write_mux_firmware(
                "dgpu",
                path=path,
                expected_input_sha256=hashlib.sha256(before).hexdigest(),
            )
            self.assertEqual(path.read_bytes(), before)

        self.assertFalse(result["changed"])
        self.assertFalse(result["reboot_required"])

    def test_mux_writer_rejects_stale_sha_before_write(self) -> None:
        before = synthetic_oem_magic(display_mode=1)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "OemMagicVariable"
            path.write_bytes(before)
            with self.assertRaisesRegex(FirmwareStateError, "input SHA-256 changed"):
                write_mux_firmware(
                    "hybrid",
                    path=path,
                    expected_input_sha256="00" * 32,
                )
            self.assertEqual(path.read_bytes(), before)

    def test_mux_writer_restores_original_image_after_bad_readback(self) -> None:
        before = synthetic_oem_magic(display_mode=1)
        expected = hashlib.sha256(before).hexdigest()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "OemMagicVariable"
            path.write_bytes(before)
            flags = FakeInodeFlags()
            real_read_bytes = Path.read_bytes
            calls = 0

            def corrupt_first_readback(candidate: Path) -> bytes:
                nonlocal calls
                data = real_read_bytes(candidate)
                calls += 1
                if calls == 2:
                    damaged = bytearray(data)
                    damaged[-1] ^= 0x01
                    return bytes(damaged)
                return data

            with mock.patch.object(
                firmware_module, "_read_inode_flags", flags.read
            ), mock.patch.object(
                firmware_module, "_write_inode_flags", flags.write
            ), mock.patch.object(Path, "read_bytes", corrupt_first_readback):
                with self.assertRaisesRegex(
                    FirmwareStateError, "original 184-byte image was restored"
                ):
                    write_mux_firmware(
                        "hybrid", path=path, expected_input_sha256=expected
                    )
            self.assertEqual(real_read_bytes(path), before)
            self.assertEqual(flags.flags, FS_IMMUTABLE_FL)
            self.assertEqual(flags.writes, [0, FS_IMMUTABLE_FL])

    def test_mux_writer_restores_after_partial_write_error(self) -> None:
        before = synthetic_oem_magic(display_mode=1)
        expected = hashlib.sha256(before).hexdigest()
        real_open = Path.open

        class PartialWriter:
            def __init__(self, handle: object) -> None:
                self.handle = handle

            def __enter__(self) -> "PartialWriter":
                return self

            def __exit__(self, *_arguments: object) -> None:
                self.handle.close()

            def write(self, data: bytes) -> int:
                self.handle.write(data[:64])
                self.handle.flush()
                raise OSError("injected partial write failure")

        write_opens = 0

        def fail_first_write_open(candidate: Path, *args: object,
                                  **kwargs: object) -> object:
            nonlocal write_opens
            handle = real_open(candidate, *args, **kwargs)
            mode = str(args[0]) if args else str(kwargs.get("mode", "r"))
            if mode == "r+b":
                write_opens += 1
                if write_opens == 1:
                    return PartialWriter(handle)
            return handle

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "OemMagicVariable"
            path.write_bytes(before)
            flags = FakeInodeFlags()
            with mock.patch.object(
                firmware_module, "_read_inode_flags", flags.read
            ), mock.patch.object(
                firmware_module, "_write_inode_flags", flags.write
            ), mock.patch.object(Path, "open", fail_first_write_open):
                with self.assertRaisesRegex(
                    FirmwareStateError, "original 184-byte image was restored"
                ):
                    write_mux_firmware(
                        "hybrid", path=path, expected_input_sha256=expected
                    )
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual(flags.flags, FS_IMMUTABLE_FL)
            self.assertEqual(flags.writes, [0, FS_IMMUTABLE_FL])

    def test_mux_writer_reports_critical_inode_flag_restore_failure(self) -> None:
        before = synthetic_oem_magic(display_mode=1)
        flags = FakeInodeFlags()

        def fail_restore(_path: Path, value: int) -> None:
            flags.writes.append(value)
            if value != FS_IMMUTABLE_FL:
                flags.flags = value

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "OemMagicVariable"
            path.write_bytes(before)
            with mock.patch.object(
                firmware_module, "_read_inode_flags", flags.read
            ), mock.patch.object(
                firmware_module, "_write_inode_flags", fail_restore
            ):
                with self.assertRaisesRegex(FirmwareStateError, "CRITICAL"):
                    write_mux_firmware(
                        "hybrid",
                        path=path,
                        expected_input_sha256=hashlib.sha256(before).hexdigest(),
                    )
        self.assertEqual(flags.writes, [0, FS_IMMUTABLE_FL])
        self.assertEqual(flags.flags, 0)

    def test_mux_writer_emergency_rollback_after_unexpected_exception(self) -> None:
        before = synthetic_oem_magic(display_mode=1)
        expected = hashlib.sha256(before).hexdigest()
        flags = FakeInodeFlags()
        real_read_bytes = Path.read_bytes
        calls = 0

        def interrupt_first_readback(candidate: Path) -> bytes:
            nonlocal calls
            calls += 1
            if calls == 2:
                raise RuntimeError("injected unexpected verification failure")
            return real_read_bytes(candidate)

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "OemMagicVariable"
            path.write_bytes(before)
            with mock.patch.object(
                firmware_module, "_read_inode_flags", flags.read
            ), mock.patch.object(
                firmware_module, "_write_inode_flags", flags.write
            ), mock.patch.object(Path, "read_bytes", interrupt_first_readback):
                with self.assertRaisesRegex(
                    RuntimeError, "unexpected verification failure"
                ):
                    write_mux_firmware(
                        "hybrid", path=path, expected_input_sha256=expected
                    )
            self.assertEqual(real_read_bytes(path), before)
            self.assertEqual(flags.flags, FS_IMMUTABLE_FL)
            self.assertEqual(flags.writes, [0, FS_IMMUTABLE_FL])

    def test_post_reboot_verifier_accepts_hybrid_amd_panel_owner(self) -> None:
        topology = {
            "available": True,
            "cards": [
                {
                    "name": "card1", "vendor": "0x10de", "boot_vga": "0",
                    "pci_address": "0000:01:00.0", "connectors": [],
                },
                {
                    "name": "card2", "vendor": "0x1002", "boot_vga": "1",
                    "pci_address": "0000:04:00.0",
                    "connectors": [
                        {"name": "card2-eDP-1", "status": "connected"}
                    ],
                },
            ],
        }
        result = verify_mux_post_reboot(
            "hybrid",
            synthetic_oem_magic(display_mode=0),
            topology,
            machine_exact_match=True,
        )
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["failed_count"], 0)

    def test_post_reboot_verifier_rejects_wrong_panel_owner(self) -> None:
        topology = {
            "available": True,
            "cards": [
                {
                    "name": "card1", "vendor": "0x10de", "boot_vga": "1",
                    "pci_address": "0000:01:00.0",
                    "connectors": [
                        {"name": "card1-eDP-2", "status": "connected"}
                    ],
                },
                {
                    "name": "card2", "vendor": "0x1002", "boot_vga": "0",
                    "pci_address": "0000:04:00.0", "connectors": [],
                },
            ],
        }
        result = verify_mux_post_reboot(
            "hybrid",
            synthetic_oem_magic(display_mode=0),
            topology,
            machine_exact_match=True,
        )
        self.assertEqual(result["status"], "FAIL")
        self.assertIn("boot-vga-owner", result["failed_checks"])
        self.assertIn("connected-internal-panel-owner", result["failed_checks"])


if __name__ == "__main__":
    unittest.main()
