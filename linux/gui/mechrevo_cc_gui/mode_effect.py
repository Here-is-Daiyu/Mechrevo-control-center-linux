"""Select fresh physical performance-key edges for optional lighting."""
from datetime import datetime, timezone


class ModeEffectObserver:
    def __init__(self):
        self.identity = None

    def observe(self, payload, *, enabled, now=None):
        sync = payload.get("physical_key_profile_sync") or {}
        identity = (sync.get("baseline_established_utc"), sync.get("transitions"),
                    sync.get("last_transition_utc"))
        previous, self.identity = self.identity, identity
        if previous is None or identity == previous or not enabled:
            return None
        cache = payload.get("status_cache") or {}
        if (not sync.get("running") or not sync.get("baseline_established")
                or not identity[0] or previous[0] != identity[0]
                or type(identity[1]) is not int or type(previous[1]) is not int
                or identity[1] <= previous[1] or cache.get("stale") or cache.get("last_error")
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
            age = ((now or datetime.now(timezone.utc)) - datetime.fromisoformat(identity[2])).total_seconds()
            if not 0 <= age <= 5:
                return None
        except (TypeError, ValueError):
            return None
        mode = sync.get("stable_oem_mode")
        return mode if mode in ("office", "balanced", "turbo") else None
