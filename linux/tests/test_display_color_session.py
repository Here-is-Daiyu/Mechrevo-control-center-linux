from __future__ import annotations

import copy
import fcntl
import hashlib
import json
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


USERSPACE = Path(__file__).resolve().parents[1] / "userspace"
sys.path.insert(0, str(USERSPACE))

from mechrevo_cc.display_color import PROFILE_SPECS  # noqa: E402
from mechrevo_cc.display_color_session import (  # noqa: E402
    DisplayColorTransactionError,
    JOURNAL_SCHEMA,
    _write_journal,
    default_journal_path,
    recover_display_color_session,
    validate_display_color_profile,
)


class FakeColorBackend:
    def __init__(
        self,
        *,
        target_digest: str,
        target_preexists: bool = False,
        compositor_changes: bool = True,
    ) -> None:
        self.target_digest = target_digest
        self.compositor_changes = compositor_changes
        self.default_id = "original"
        self.profiles = [{
            "profile_id": "original",
            "object_path": "/profile/original",
            "filename": "/fixture/original.icc",
            "sha256": "1" * 64,
            "owner": os.getuid(),
            "title": "Original EDID",
            "has_vcgt": False,
            "relation": "soft",
            "metadata": {
                "DATA_source": "edid",
                "EDID_md5": "fixture-edid",
                "MAPPING_device_id":
                    "xrandr-BOE-NE160QDM-NZL-0x00000000",
            },
        }]
        self.global_profiles = [dict(self.profiles[0], relation=None)]
        if target_preexists:
            self.global_profiles.append({
                "profile_id": "system-target",
                "object_path": "/profile/system-target",
                "filename": "/fixture/target.icm",
                "sha256": target_digest,
                "owner": 0,
                "title": "OEM",
                "has_vcgt": True,
            })
        self.vendor = "BOE"
        self.model = "NE160QDM-NZL"
        self.owner = os.getuid()
        self.calls: list[tuple[object, ...]] = []
        self.fail_add = False
        self.fail_remove = False
        self.fail_make_target_after_change = False
        self.interrupt_make_target_after_change = False

    def snapshot(self) -> dict[str, object]:
        target_selected = self.default_id != "original"
        gamma = (
            "2" * 64
            if target_selected and self.compositor_changes
            else "0" * 64
        )
        pipeline = 9 if target_selected and self.compositor_changes else 0
        return copy.deepcopy({
            "device": {
                "device_id": "xrandr-BOE-NE160QDM-NZL-0x00000000",
                "object_path": "/device/internal",
                "owner": self.owner,
                "vendor": self.vendor,
                "model": self.model,
                "embedded": True,
                "enabled": True,
                "connector": "eDP-1",
                "metadata": {"XRANDR_name": "eDP-1"},
            },
            "default_profile_id": self.default_id,
            "profiles": self.profiles,
            "global_profiles": self.global_profiles,
            "compositor": {
                "available": True,
                "connector": "eDP-1",
                "gamma": {
                    "sha256": gamma,
                    "lengths": [1024, 1024, 1024],
                },
                "drm": {
                    "available": True,
                    "sha256": hashlib.sha256(
                        f"pipeline={pipeline}".encode()
                    ).hexdigest(),
                    "active_plane_color_pipelines": [pipeline],
                },
            },
        })

    def import_profile(self, source: Path) -> dict[str, object]:
        self.calls.append(("import", str(source)))
        profile = {
            "profile_id": "user-target",
            "object_path": "/profile/user-target",
            "filename": str(source.parent / "imported.icm"),
            "sha256": self.target_digest,
            "owner": os.getuid(),
            "title": "OEM",
            "has_vcgt": True,
        }
        self.global_profiles.append(dict(profile))
        return profile

    def add_profile(self, profile_id: str, relation: str) -> None:
        self.calls.append(("add", profile_id, relation))
        if self.fail_add:
            raise RuntimeError("add failed")
        profile = next(
            item for item in self.global_profiles
            if item["profile_id"] == profile_id
        )
        first = not self.profiles
        self.profiles.append({**profile, "relation": relation})
        if first:
            self.default_id = profile_id

    def make_default(self, profile_id: str) -> None:
        self.calls.append(("default", profile_id))
        self.default_id = profile_id
        self.profiles.sort(
            key=lambda item: item["profile_id"] != profile_id
        )
        # Match colord 1.4.x: explicit MakeProfileDefault promotes the
        # association to HARD, which the recovery code must undo when the
        # original relation was SOFT.
        for item in self.profiles:
            if item["profile_id"] == profile_id:
                item["relation"] = "hard"
        if profile_id != "original" and self.interrupt_make_target_after_change:
            self.interrupt_make_target_after_change = False
            raise KeyboardInterrupt()
        if profile_id != "original" and self.fail_make_target_after_change:
            self.fail_make_target_after_change = False
            raise RuntimeError("make default failed after mutation")

    def remove_profile(self, profile_id: str) -> None:
        self.calls.append(("remove", profile_id))
        if self.fail_remove:
            raise RuntimeError("remove failed")
        self.profiles = [
            item for item in self.profiles if item["profile_id"] != profile_id
        ]

    def delete_profile(self, profile_id: str) -> None:
        self.calls.append(("delete", profile_id))
        self.global_profiles = [
            item for item in self.global_profiles
            if item["profile_id"] != profile_id
        ]


class DisplayColorSessionTests(unittest.TestCase):
    def fixture(self, directory: Path) -> tuple[dict[str, dict[str, str]], str]:
        source = directory / "Default.icm"
        header = bytearray(128)
        header[36:40] = b"acsp"
        vcgt = (
            b"vcgt" + b"\0" * 4 + struct.pack(">IHHH", 0, 3, 2, 2)
            + struct.pack(">HHHHHH", 0, 65535, 0, 65535, 0, 65535)
        )
        offset = 144
        profile = (
            bytes(header)
            + struct.pack(">I4sII", 1, b"vcgt", offset, len(vcgt))
            + vcgt
        )
        profile = struct.pack(">I", len(profile)) + profile[4:]
        source.write_bytes(profile)
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        specs = {
            "default": {
                "filename": "Default.icm",
                "title": "Default",
                "sha256": digest,
            },
            "srgb": {
                "filename": "sRGB.icm",
                "title": "sRGB",
                "sha256": "f" * 64,
            },
        }
        return specs, digest

    def paths(self, directory: Path) -> tuple[Path, Path]:
        return directory / "rollback.json", directory / "transaction.lock"

    def test_default_journal_is_persistent_but_lock_remains_runtime(self) -> None:
        with tempfile.TemporaryDirectory() as temporary, patch.dict(
            os.environ, {"XDG_STATE_HOME": temporary}
        ):
            self.assertEqual(
                default_journal_path(),
                Path(temporary)
                / "mechrevo-control-center"
                / "display-color-rollback.json",
            )

    def test_imports_selects_proves_and_restores_without_persistent_apply(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            specs, digest = self.fixture(root)
            backend = FakeColorBackend(target_digest=digest)
            journal, lock = self.paths(root)
            with patch.dict(PROFILE_SPECS, specs, clear=True):
                result = validate_display_color_profile(
                    "default",
                    backend=backend,
                    profile_directory=root,
                    journal_path=journal,
                    lock_path=lock,
                    settle_seconds=0,
                )

        self.assertTrue(result["validated"])
        self.assertEqual(
            result["application_evidence"],
            ["mutter-crtc-gamma", "drm-active-plane-color-pipeline"],
        )
        self.assertTrue(result["restore"]["ok"])
        self.assertFalse(result["persistent_apply_exposed"])
        self.assertFalse(journal.exists())
        self.assertEqual(backend.default_id, "original")
        self.assertEqual([item["profile_id"] for item in backend.profiles], ["original"])
        self.assertEqual(backend.profiles[0]["relation"], "soft")
        self.assertEqual(
            [item["profile_id"] for item in backend.global_profiles], ["original"]
        )
        self.assertIn(("add", "user-target", "hard"), backend.calls)
        self.assertIn(("remove", "user-target"), backend.calls)
        self.assertIn(("delete", "user-target"), backend.calls)

    def test_reuses_existing_verified_system_profile_and_never_deletes_it(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            specs, digest = self.fixture(root)
            backend = FakeColorBackend(
                target_digest=digest, target_preexists=True
            )
            journal, lock = self.paths(root)
            with patch.dict(PROFILE_SPECS, specs, clear=True):
                result = validate_display_color_profile(
                    "default",
                    backend=backend,
                    profile_directory=root,
                    journal_path=journal,
                    lock_path=lock,
                    settle_seconds=0,
                )

        self.assertTrue(result["validated"])
        self.assertNotIn("import", [item[0] for item in backend.calls])
        self.assertNotIn("delete", [item[0] for item in backend.calls])
        self.assertIn(
            "system-target",
            [item["profile_id"] for item in backend.global_profiles],
        )

    def test_source_hash_mismatch_stops_before_backend_or_journal(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            specs, digest = self.fixture(root)
            specs["default"]["sha256"] = "a" * 64
            backend = FakeColorBackend(target_digest=digest)
            journal, lock = self.paths(root)
            with patch.dict(PROFILE_SPECS, specs, clear=True), self.assertRaisesRegex(
                DisplayColorTransactionError, "SHA-256 mismatch"
            ):
                validate_display_color_profile(
                    "default",
                    backend=backend,
                    profile_directory=root,
                    journal_path=journal,
                    lock_path=lock,
                    settle_seconds=0,
                )
            self.assertFalse(journal.exists())
            self.assertEqual(backend.calls, [])

    def test_wrong_panel_or_owner_stops_before_first_mutation(self) -> None:
        for field in ("model", "owner"):
            with self.subTest(field=field), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                specs, digest = self.fixture(root)
                backend = FakeColorBackend(target_digest=digest)
                if field == "model":
                    backend.model = "unexpected"
                else:
                    backend.owner = os.getuid() + 1
                journal, lock = self.paths(root)
                with patch.dict(PROFILE_SPECS, specs, clear=True), self.assertRaises(
                    DisplayColorTransactionError
                ):
                    validate_display_color_profile(
                        "default",
                        backend=backend,
                        profile_directory=root,
                        journal_path=journal,
                        lock_path=lock,
                        settle_seconds=0,
                    )
                self.assertEqual(backend.calls, [])
                self.assertFalse(journal.exists())

    def test_add_failure_deletes_only_the_new_unassociated_import(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            specs, digest = self.fixture(root)
            backend = FakeColorBackend(target_digest=digest)
            backend.fail_add = True
            journal, lock = self.paths(root)
            with patch.dict(PROFILE_SPECS, specs, clear=True), self.assertRaises(
                DisplayColorTransactionError
            ) as caught:
                validate_display_color_profile(
                    "default",
                    backend=backend,
                    profile_directory=root,
                    journal_path=journal,
                    lock_path=lock,
                    settle_seconds=0,
                )

        self.assertTrue(caught.exception.result["restore"]["ok"])
        self.assertFalse(journal.exists())
        self.assertIn(("delete", "user-target"), backend.calls)
        self.assertEqual(backend.default_id, "original")

    def test_make_default_failure_after_mutation_is_inferred_and_restored(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            specs, digest = self.fixture(root)
            backend = FakeColorBackend(target_digest=digest)
            backend.fail_make_target_after_change = True
            journal, lock = self.paths(root)
            with patch.dict(PROFILE_SPECS, specs, clear=True), self.assertRaises(
                DisplayColorTransactionError
            ) as caught:
                validate_display_color_profile(
                    "default",
                    backend=backend,
                    profile_directory=root,
                    journal_path=journal,
                    lock_path=lock,
                    settle_seconds=0,
                )

        self.assertTrue(caught.exception.result["restore"]["ok"])
        self.assertEqual(backend.default_id, "original")
        self.assertEqual([item["profile_id"] for item in backend.profiles], ["original"])

    def test_unchanged_compositor_is_a_failed_validation_and_is_restored(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            specs, digest = self.fixture(root)
            backend = FakeColorBackend(
                target_digest=digest, compositor_changes=False
            )
            journal, lock = self.paths(root)
            with patch.dict(PROFILE_SPECS, specs, clear=True), self.assertRaisesRegex(
                DisplayColorTransactionError, "Mutter gamma/KMS application"
            ) as caught:
                validate_display_color_profile(
                    "default",
                    backend=backend,
                    profile_directory=root,
                    journal_path=journal,
                    lock_path=lock,
                    settle_seconds=0,
                )

        self.assertTrue(caught.exception.result["restore"]["ok"])
        self.assertEqual(backend.default_id, "original")
        self.assertFalse(journal.exists())

    def test_keyboard_interrupt_after_mutation_still_restores(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            specs, digest = self.fixture(root)
            backend = FakeColorBackend(target_digest=digest)
            backend.interrupt_make_target_after_change = True
            journal, lock = self.paths(root)
            with patch.dict(PROFILE_SPECS, specs, clear=True), self.assertRaisesRegex(
                DisplayColorTransactionError, "interrupted after synchronous restore"
            ) as caught:
                validate_display_color_profile(
                    "default",
                    backend=backend,
                    profile_directory=root,
                    journal_path=journal,
                    lock_path=lock,
                    settle_seconds=0,
                )

        self.assertTrue(caught.exception.result["interrupted"])
        self.assertTrue(caught.exception.result["restore"]["ok"])
        self.assertFalse(journal.exists())
        self.assertEqual(backend.default_id, "original")

    def test_lifecycle_hold_is_bounded_and_restores_after_sleep(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            specs, digest = self.fixture(root)
            backend = FakeColorBackend(target_digest=digest)
            journal, lock = self.paths(root)
            events: list[str] = []
            now = 100.0

            def monotonic() -> float:
                return now

            def emit(message: str) -> None:
                nonlocal now
                events.append(message)
                if "供生命周期验收" in message:
                    now = 106.0

            with (
                patch.dict(PROFILE_SPECS, specs, clear=True),
                patch(
                    "mechrevo_cc.display_color_session.time.monotonic",
                    side_effect=monotonic,
                ),
                patch(
                    "mechrevo_cc.display_color_session.time.sleep"
                ) as sleep,
            ):
                result = validate_display_color_profile(
                    "default",
                    backend=backend,
                    profile_directory=root,
                    journal_path=journal,
                    lock_path=lock,
                    settle_seconds=0,
                    lifecycle_hold_seconds=30,
                    event_sink=emit,
                )

        sleep.assert_called_once_with(24.0)
        self.assertEqual(result["lifecycle_hold_seconds"], 30)
        self.assertTrue(any("供生命周期验收" in item for item in events))
        self.assertTrue(result["restore"]["ok"])
        self.assertEqual(backend.default_id, "original")
        self.assertFalse(journal.exists())

    def test_lifecycle_hold_rejects_out_of_range_before_mutation(self) -> None:
        backend = FakeColorBackend(target_digest="a" * 64)
        for seconds in (-1, 301):
            with self.subTest(seconds=seconds), self.assertRaisesRegex(
                DisplayColorTransactionError, "between 0 and 300 seconds"
            ):
                validate_display_color_profile(
                    "default",
                    backend=backend,
                    lifecycle_hold_seconds=seconds,
                )
        self.assertEqual(backend.calls, [])

    def test_failed_partial_restore_keeps_journal_and_never_deletes_associated_profile(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            specs, digest = self.fixture(root)
            backend = FakeColorBackend(target_digest=digest)
            backend.compositor_changes = False
            backend.fail_remove = True
            journal, lock = self.paths(root)
            with patch.dict(PROFILE_SPECS, specs, clear=True), self.assertRaises(
                DisplayColorTransactionError
            ) as caught:
                validate_display_color_profile(
                    "default",
                    backend=backend,
                    profile_directory=root,
                    journal_path=journal,
                    lock_path=lock,
                    settle_seconds=0,
                )

            self.assertFalse(caught.exception.result["restore"]["ok"])
            self.assertTrue(journal.exists())
            self.assertNotIn(("delete", "user-target"), backend.calls)

    def test_startup_journal_recovery_restores_before_new_work(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            specs, digest = self.fixture(root)
            backend = FakeColorBackend(
                target_digest=digest, target_preexists=True
            )
            before = backend.snapshot()
            backend.add_profile("system-target", "hard")
            backend.make_default("system-target")
            journal, lock = self.paths(root)
            _write_journal(journal, {
                "schema": JOURNAL_SCHEMA,
                "uid": os.getuid(),
                "state": "selected",
                "target": {
                    "name": "default",
                    "source": str(root / "Default.icm"),
                    "sha256": digest,
                    "profile_id": "system-target",
                },
                "before": before,
                "mutations": {
                    "imported": False,
                    "association_added": True,
                    "default_changed": True,
                },
            })
            with patch.dict(PROFILE_SPECS, specs, clear=True):
                result = recover_display_color_session(
                    backend=backend,
                    journal_path=journal,
                    lock_path=lock,
                    settle_seconds=0,
                )

        self.assertTrue(result["needed"])
        self.assertTrue(result["restored"])
        self.assertFalse(journal.exists())
        self.assertEqual(backend.default_id, "original")
        self.assertIn(
            "system-target",
            [item["profile_id"] for item in backend.global_profiles],
        )

    def test_cross_boot_recovery_accepts_only_regenerated_matching_edid(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            specs, digest = self.fixture(root)
            backend = FakeColorBackend(
                target_digest=digest, target_preexists=True
            )
            before = backend.snapshot()
            backend.add_profile("system-target", "hard")
            backend.make_default("system-target")
            original = next(
                item
                for item in backend.global_profiles
                if item["profile_id"] == "original"
            )
            regenerated = {
                **original,
                "profile_id": "regenerated-edid",
                "object_path": "/profile/regenerated-edid",
                "sha256": "3" * 64,
            }
            backend.global_profiles = [
                item
                for item in backend.global_profiles
                if item["profile_id"] != "original"
            ] + [regenerated]
            journal, lock = self.paths(root)
            _write_journal(journal, {
                "schema": JOURNAL_SCHEMA,
                "uid": os.getuid(),
                "boot_id": "previous-boot",
                "state": "lifecycle-hold",
                "target": {
                    "name": "default",
                    "source": str(root / "Default.icm"),
                    "sha256": digest,
                    "profile_id": "system-target",
                },
                "before": before,
                "mutations": {
                    "imported": False,
                    "association_added": True,
                    "default_changed": True,
                },
            })
            with (
                patch.dict(PROFILE_SPECS, specs, clear=True),
                patch(
                    "mechrevo_cc.display_color_session._boot_id",
                    return_value="current-boot",
                ),
            ):
                result = recover_display_color_session(
                    backend=backend,
                    journal_path=journal,
                    lock_path=lock,
                    settle_seconds=0,
                )

        self.assertTrue(result["restored"])
        self.assertTrue(result["restore"]["cross_boot_recovery"])
        self.assertIsNone(result["restore"]["compositor_restored"])
        self.assertEqual(backend.default_id, "regenerated-edid")
        self.assertEqual(
            [(item["profile_id"], item["relation"]) for item in backend.profiles],
            [("regenerated-edid", "soft")],
        )
        self.assertFalse(journal.exists())

    def test_cross_boot_recovery_refuses_mismatched_edid_without_mutation(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            specs, digest = self.fixture(root)
            backend = FakeColorBackend(
                target_digest=digest, target_preexists=True
            )
            before = backend.snapshot()
            backend.add_profile("system-target", "hard")
            backend.make_default("system-target")
            original = next(
                item
                for item in backend.global_profiles
                if item["profile_id"] == "original"
            )
            mismatched = {
                **original,
                "profile_id": "different-edid",
                "object_path": "/profile/different-edid",
                "sha256": "4" * 64,
                "metadata": {
                    **original["metadata"],
                    "EDID_md5": "different-panel",
                },
            }
            backend.global_profiles = [
                item
                for item in backend.global_profiles
                if item["profile_id"] != "original"
            ] + [mismatched]
            journal, lock = self.paths(root)
            _write_journal(journal, {
                "schema": JOURNAL_SCHEMA,
                "uid": os.getuid(),
                "boot_id": "previous-boot",
                "state": "lifecycle-hold",
                "target": {
                    "name": "default",
                    "source": str(root / "Default.icm"),
                    "sha256": digest,
                    "profile_id": "system-target",
                },
                "before": before,
                "mutations": {
                    "imported": False,
                    "association_added": True,
                    "default_changed": True,
                },
            })
            calls_before_recovery = list(backend.calls)
            with (
                patch.dict(PROFILE_SPECS, specs, clear=True),
                patch(
                    "mechrevo_cc.display_color_session._boot_id",
                    return_value="current-boot",
                ),
            ):
                result = recover_display_color_session(
                    backend=backend,
                    journal_path=journal,
                    lock_path=lock,
                    settle_seconds=0,
                )
            journal_retained = journal.exists()

        self.assertFalse(result["restored"])
        self.assertTrue(result["restore"]["cross_boot_recovery"])
        self.assertIn(
            "identity cannot be resolved",
            result["restore"]["errors"][0],
        )
        self.assertEqual(backend.calls, calls_before_recovery)
        self.assertEqual(backend.default_id, "system-target")
        self.assertTrue(journal_retained)

    def test_recovery_refuses_concurrent_colord_change_without_mutation(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            specs, digest = self.fixture(root)
            backend = FakeColorBackend(
                target_digest=digest, target_preexists=True
            )
            before = backend.snapshot()
            backend.add_profile("system-target", "hard")
            backend.make_default("system-target")
            external = {
                "profile_id": "external-profile",
                "object_path": "/profile/external",
                "filename": "/fixture/external.icc",
                "sha256": "4" * 64,
                "owner": os.getuid(),
                "title": "Concurrent user profile",
                "has_vcgt": True,
            }
            backend.global_profiles.append(dict(external))
            backend.profiles.append({**external, "relation": "hard"})
            backend.make_default("external-profile")
            journal, lock = self.paths(root)
            _write_journal(journal, {
                "schema": JOURNAL_SCHEMA,
                "uid": os.getuid(),
                "state": "lifecycle-hold",
                "target": {
                    "name": "default",
                    "source": str(root / "Default.icm"),
                    "sha256": digest,
                    "profile_id": "system-target",
                },
                "before": before,
                "mutations": {
                    "imported": False,
                    "association_added": True,
                    "default_changed": True,
                },
            })
            calls_before_recovery = list(backend.calls)
            with patch.dict(PROFILE_SPECS, specs, clear=True):
                result = recover_display_color_session(
                    backend=backend,
                    journal_path=journal,
                    lock_path=lock,
                    settle_seconds=0,
                )
            journal_retained = journal.exists()

        self.assertFalse(result["restored"])
        self.assertTrue(result["restore"]["concurrent_change_detected"])
        self.assertEqual(
            result["restore"]["concurrent_changes"][
                "unexpected_associations"
            ],
            ["external-profile"],
        )
        self.assertEqual(
            result["restore"]["concurrent_changes"][
                "unexpected_default_profile_id"
            ],
            "external-profile",
        )
        self.assertEqual(backend.calls, calls_before_recovery)
        self.assertEqual(backend.default_id, "external-profile")
        self.assertTrue(journal_retained)

    def test_recovery_deletes_exact_target_not_same_hash_concurrent_copy(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            _specs, digest = self.fixture(root)
            backend = FakeColorBackend(target_digest=digest)
            before = backend.snapshot()
            imported = backend.import_profile(root / "Default.icm")
            backend.add_profile("user-target", "hard")
            backend.make_default("user-target")
            concurrent = {
                **imported,
                "profile_id": "a-concurrent-copy",
                "object_path": "/profile/a-concurrent-copy",
                "filename": "/fixture/a-concurrent-copy.icm",
            }
            backend.global_profiles.append(concurrent)
            journal, lock = self.paths(root)
            _write_journal(journal, {
                "schema": JOURNAL_SCHEMA,
                "uid": os.getuid(),
                "state": "lifecycle-hold",
                "target": {
                    "name": "default",
                    "source": str(root / "Default.icm"),
                    "sha256": digest,
                    "profile_id": "user-target",
                },
                "before": before,
                "mutations": {
                    "imported": True,
                    "association_added": True,
                    "default_changed": True,
                },
            })

            result = recover_display_color_session(
                backend=backend,
                journal_path=journal,
                lock_path=lock,
                settle_seconds=0,
            )
            journal_retained = journal.exists()

        self.assertTrue(result["restored"])
        self.assertIn(("delete", "user-target"), backend.calls)
        self.assertNotIn(("delete", "a-concurrent-copy"), backend.calls)
        self.assertEqual(
            sorted(item["profile_id"] for item in backend.global_profiles),
            ["a-concurrent-copy", "original"],
        )
        self.assertFalse(journal_retained)

    def test_recovery_refuses_ambiguous_hash_when_exact_target_is_missing(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            _specs, digest = self.fixture(root)
            backend = FakeColorBackend(
                target_digest=digest, target_preexists=True
            )
            before = backend.snapshot()
            duplicate = {
                **backend.global_profiles[-1],
                "profile_id": "second-target-copy",
                "object_path": "/profile/second-target-copy",
            }
            backend.global_profiles.append(duplicate)
            journal, lock = self.paths(root)
            _write_journal(journal, {
                "schema": JOURNAL_SCHEMA,
                "uid": os.getuid(),
                "state": "profile-ready",
                "target": {
                    "name": "default",
                    "source": str(root / "Default.icm"),
                    "sha256": digest,
                    "profile_id": "missing-target-id",
                },
                "before": before,
                "mutations": {
                    "imported": False,
                    "association_added": False,
                    "default_changed": False,
                },
            })
            calls_before_recovery = list(backend.calls)

            result = recover_display_color_session(
                backend=backend,
                journal_path=journal,
                lock_path=lock,
                settle_seconds=0,
            )
            journal_retained = journal.exists()

        self.assertFalse(result["restored"])
        self.assertTrue(result["restore"]["concurrent_change_detected"])
        self.assertTrue(result["restore"]["target_identity_ambiguous"])
        self.assertEqual(backend.calls, calls_before_recovery)
        self.assertTrue(journal_retained)

    def test_nonblocking_session_lock_rejects_concurrent_transaction(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            specs, digest = self.fixture(root)
            backend = FakeColorBackend(target_digest=digest)
            journal, lock = self.paths(root)
            descriptor = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                with patch.dict(PROFILE_SPECS, specs, clear=True), self.assertRaisesRegex(
                    DisplayColorTransactionError, "owns the session lock"
                ):
                    validate_display_color_profile(
                        "default",
                        backend=backend,
                        profile_directory=root,
                        journal_path=journal,
                        lock_path=lock,
                        settle_seconds=0,
                    )
            finally:
                os.close(descriptor)

    def test_journal_is_written_as_private_file(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "private" / "journal.json"
            _write_journal(path, {"schema": JOURNAL_SCHEMA})
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
            self.assertEqual(json.loads(path.read_text())["schema"], JOURNAL_SCHEMA)


if __name__ == "__main__":
    unittest.main()
