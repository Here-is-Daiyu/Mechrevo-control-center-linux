from datetime import datetime, timezone, timedelta
import json
from pathlib import Path
import tempfile
import unittest

from mechrevo_cc_gui.mode_effect import ModeEffectObserver
from mechrevo_cc_gui.ui_preferences import UiPreferences


class ModeEffectTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime.now(timezone.utc)
        self.observer = ModeEffectObserver()
        self.payload = {"status_cache": {"stale": False}, "physical_key_profile_sync": {
            "running": True, "baseline_established": True,
            "baseline_established_utc": (self.now-timedelta(seconds=10)).isoformat(),
            "transitions": 0, "last_transition_utc": None, "stable_oem_mode": "office"}}
        self.assertIsNone(self.observe())

    def observe(self, enabled=True):
        return self.observer.observe(self.payload, enabled=enabled, now=self.now)

    def edge(self, mode="balanced"):
        sync = self.payload["physical_key_profile_sync"]
        sync.update(transitions=sync["transitions"]+1, last_transition_utc=self.now.isoformat(),
                    stable_oem_mode=mode, last_transition_reason="physical-key-stable-ec-edge")

    def test_fresh_physical_edges_once_no_enable_replay(self):
        self.edge(); self.assertEqual(self.observe(), "balanced")
        self.assertIsNone(self.observe())
        self.edge("turbo"); self.assertIsNone(self.observe(False))
        self.assertIsNone(self.observe(True))
        self.edge("office"); self.assertEqual(self.observe(), "office")
        self.edge("balanced")
        self.payload["physical_key_profile_sync"]["last_transition_reason"] = "physical-key-stable-ec-edge-profile-already-active"
        self.assertEqual(self.observe(), "balanced")

    def test_restart_stale_manual_pending_and_invalid_edges_do_not_play(self):
        for variant in ("restart", "stale", "error", "manual", "pending", "expired", "future", "naive", "counter", "mode"):
            with self.subTest(variant=variant):
                self.setUp(); self.edge()
                sync = self.payload["physical_key_profile_sync"]
                if variant == "restart": sync["baseline_established_utc"] = self.now.isoformat()
                elif variant == "stale": self.payload["status_cache"]["stale"] = True
                elif variant == "error": self.payload["status_error"] = "offline"
                elif variant == "manual": sync["last_transition_reason"] = "explicit-daily-mode-commit"
                elif variant == "pending": sync["pending_transition"] = True
                elif variant == "expired": sync["last_transition_utc"] = (self.now-timedelta(seconds=6)).isoformat()
                elif variant == "future": sync["last_transition_utc"] = (self.now+timedelta(seconds=2)).isoformat()
                elif variant == "naive": sync["last_transition_utc"] = self.now.replace(tzinfo=None).isoformat()
                elif variant == "counter": sync["transitions"] = True
                elif variant == "mode": sync["stable_oem_mode"] = "custom"
                self.assertIsNone(self.observe())

    def test_legacy_preferences_default_off_and_persist_opt_in(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/"ui.json"
            path.write_text(json.dumps(dict(schema_version=1, state_notifications=True, desktop_notifications=False)))
            prefs = UiPreferences(path)
            self.assertIsNone(prefs.error)
            self.assertFalse(prefs.values["mode_effects"])
            prefs.set("mode_effects", True)
            self.assertTrue(UiPreferences(path).values["mode_effects"])
            stored = json.loads(path.read_text()); stored["mode_effects"] = "true"
            path.write_text(json.dumps(stored))
            self.assertIsNotNone(UiPreferences(path).error)
