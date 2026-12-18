"""Play confirmed performance-key effects in the user's graphical session."""
from datetime import datetime, timezone
import json
import logging

from gi.repository import Gio, GLib

from .dbus_endpoints import BUS_NAME, OBJECT_PATH
from .keyboard_light import KeyboardLightError, keyboard_ready
from .ui_preferences import UiPreferences


class ModeEffectObserver:
    def __init__(self):
        self.identity = None

    def observe(self, payload, *, enabled, now=None):
        sync = payload.get("physical_key_profile_sync")
        cache = payload.get("status_cache")
        if not isinstance(sync, dict) or not isinstance(cache, dict):
            return None
        # Only a broker signal calls this method. The first signal after login
        # may already be a valid edge, even when the broker started earlier.
        baseline = sync.get("baseline_established_utc")
        count = sync.get("transitions")
        if not baseline or type(count) is not int or count < 1:
            return None
        if self.identity and self.identity[0] == baseline and count <= self.identity[1]:
            return None
        self.identity = (baseline, count)
        if (not enabled or not sync.get("running") or not sync.get("baseline_established")
                or cache.get("stale") or cache.get("last_error")
                or payload.get("status_error") or sync.get("pending_transition")
                or sync.get("last_transition_reason") not in (
                    "confirmed-hardware-edge-policy-skipped",
                    "physical-key-ec-edge",
                    "physical-key-ec-edge-profile-already-active",
                    "physical-key-ec-edge-sync-failed",
                    "physical-key-stable-ec-edge",
                    "physical-key-stable-ec-edge-profile-already-active",
                    "physical-key-stable-ec-edge-sync-failed")):
            return None
        try:
            edge = datetime.fromisoformat(sync.get("last_transition_utc"))
            age = ((now or datetime.now(timezone.utc)) - edge).total_seconds()
            if edge <= datetime.fromisoformat(baseline) or not 0 <= age <= 5:
                return None
        except (TypeError, ValueError):
            return None
        mode = sync.get("stable_oem_mode")
        return mode if mode in ("office", "balanced", "turbo") else None


def watch_mode_effects(client):
    observer = ModeEffectObserver()

    def changed(proxy, _sender, name, _parameters):
        if name != "PhysicalModeChanged":
            return
        try:
            reply = proxy.call_sync("Status", None, Gio.DBusCallFlags.NO_AUTO_START, 1500, None)
            payload = json.loads(reply.unpack()[0])
            if not isinstance(payload, dict) or payload.get("read_only") is not True:
                return
            prefs = UiPreferences().values
            mode = observer.observe(payload, enabled=prefs["mode_effects"])
            if mode is None:
                return
            status = client.get_status()
            if (keyboard_ready(status) and status.get("mode") in ("firmware", "custom")
                    and status.get("brightness")):
                client.play_mode_effect(mode, prefs["mode_style"])
        except (GLib.Error, KeyboardLightError, ValueError) as error:
            logging.warning("Performance key lighting: %s", error)

    proxy = Gio.DBusProxy.new_for_bus_sync(
        Gio.BusType.SYSTEM,
        Gio.DBusProxyFlags.DO_NOT_AUTO_START | Gio.DBusProxyFlags.DO_NOT_LOAD_PROPERTIES,
        None, BUS_NAME, OBJECT_PATH, BUS_NAME, None,
    )
    proxy.connect("g-signal", changed)
    GLib.MainLoop().run()
