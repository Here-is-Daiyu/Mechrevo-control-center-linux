"""Native adapters for the existing named lease core, with fixed five seconds."""
from __future__ import annotations

from .backend import Backend, INPUT_WIN_KEY_LOCKED, INPUT_FN_KEY_ENABLED, snapshot_dict, lease_restore_view
from .hardware_lease import run_hardware_lease, HardwareTransactionError
from .logo_preview import LogoPreviewRequest
from .profile import LOGO_EFFECT_VALUES, LOGO_BREATHING_COLORS, MODE_VALUES, logo_color_raw
from .preview_requests import PreviewRequest
from .status import machine_status, LEASE_STATE_PATH
from .validation_profiles import load_validation_variant
from . import validation as v


def lease_state():
    try:
        return LEASE_STATE_PATH.read_text().strip()
    except (OSError, UnicodeError):
        return None


class NativePreview:
    def __init__(self, *, backend_factory=None, snapshot_reader=None,
                 machine_reader=machine_status, lease_reader=lease_state,
                 environment=None, monotonic=None):
        self.backend_factory = backend_factory or (lambda writable: Backend(writable=writable))
        self.snapshot_reader = snapshot_reader or (lambda backend: snapshot_dict(backend.snapshot()))
        self.machine_reader = machine_reader
        self.lease_reader = lease_reader
        self.environment = environment or {}
        self.monotonic = monotonic

    def _callbacks(self, request: PreviewRequest):
        args = request.arguments
        op = request.operation
        if op in ("win-lock", "fn-mode"):
            selector, field = ((INPUT_WIN_KEY_LOCKED, "win_key_locked") if op == "win-lock"
                               else (INPUT_FN_KEY_ENABLED, "fn_key_enabled"))
            target = args["enabled"]
            apply = lambda backend, before: backend.set_input_key_state(selector, target)
            preflight = lambda before, **kw: v.input_key_validation_preflight(
                before, field=field, expected_current=not target, **kw)
            monitor = lambda before, active, **kw: v.input_key_runtime_blockers(field, target, before, active, **kw)
        elif op == "logo":
            logo = LogoPreviewRequest.from_json(request.canonical_json)
            enabled = logo.state == "on"
            effect = logo.effect or "single"
            color = LOGO_BREATHING_COLORS[logo.color][0] if enabled and effect == "breathing" else 0
            rgb = logo.rgb if enabled and effect == "single" else (0, 0, 0)
            expected = dict(enabled=enabled, effect=effect, brightness=logo.brightness,
                            breathing_color=color, red_raw=logo_color_raw(rgb[0]),
                            green_raw=logo_color_raw(rgb[1]), blue_raw=logo_color_raw(rgb[2]))
            apply = lambda backend, before: backend.set_lid_logo(
                enabled=enabled, effect=LOGO_EFFECT_VALUES[effect] if enabled else 0,
                brightness=logo.brightness if enabled else 0, breathing_color=color, rgb=rgb)
            preflight = v.logo_validation_preflight
            monitor = lambda before, active, **kw: v.logo_runtime_blockers(expected, before, active, **kw)
        elif op == "fixed-mode":
            apply = lambda backend, before: backend.set_fixed_profile_ec(MODE_VALUES[args["mode"]])
            preflight = v.fixed_mode_validation_preflight
            monitor = lambda before, active, **kw: v.fixed_mode_runtime_blockers(args["mode"], before, active, **kw)
        elif op == "fan-boost":
            apply = lambda backend, before: backend.set_fan_boost(args["enabled"])
            preflight = v.fan_boost_validation_preflight
            monitor = lambda before, active, **kw: v.fan_boost_runtime_blockers(args["enabled"], before, active, **kw)
        elif op == "default-fan":
            apply = lambda backend, before: backend.restore_default_fan()
            preflight = v.default_fan_validation_preflight
            monitor = v.default_fan_runtime_blockers
        elif op == "custom-variant":
            _, profile, _ = load_validation_variant(args["variant"])
            apply = lambda backend, before: backend.set_custom_profile(profile)
            preflight = lambda before, **kw: v.custom_validation_preflight(before, profile, **kw)
            monitor = lambda before, active, **kw: v.custom_runtime_blockers(profile, before, active, **kw)
        else:
            raise ValueError("unsupported preview")
        return apply, preflight, monitor

    def _preflight(self, callback, snapshot):
        result = callback(snapshot, lease_state=self.lease_reader(), **self.environment)
        if self.machine_reader().get("exact_match") is not True:
            result = {**result, "ready": False, "blockers": [*result.get("blockers", []), "exact machine mismatch"]}
        return result

    def preflight(self, request):
        _, callback, _ = self._callbacks(request)
        with self.backend_factory(False) as backend:
            return self._preflight(callback, self.snapshot_reader(backend))

    def execute(self, request, cancel, emit):
        apply, preflight, monitor = self._callbacks(request)
        started = False
        def check(before, active):
            kwargs = {key: value for key, value in self.environment.items() if key in ("hwmon_root", "power_root")}
            blockers, details = monitor(before, active, **kwargs)
            return {"blockers": blockers, "details": details}
        def event(value):
            nonlocal started
            idle_error = False
            if value.get("event") == "lease-start":
                started = True
            if value.get("event") == "lease-end":
                value = {**value, "lease_state": self.lease_reader()}
                if value.get("rollback_confirmed") and value["lease_state"] != "idle":
                    idle_error = True
                    value.update(rollback_confirmed=False, operation_succeeded=False,
                                 rollback_error="lease is not confirmed idle after restoration")
            emit(value)
            if idle_error:
                raise HardwareTransactionError("lease is not confirmed idle after restoration")
        def refuse(message):
            raise HardwareTransactionError(message)
        kwargs = {"monotonic": self.monotonic} if self.monotonic else {}
        try:
            return run_hardware_lease(
                duration_seconds=5, event={"operation": request.operation}, apply=apply,
                backend_factory=lambda: self.backend_factory(True), snapshot_reader=self.snapshot_reader,
                restore_view=lease_restore_view, emit=event, refuse=refuse, cancel=cancel,
                monitor=check, pre_apply=lambda before: self._preflight(preflight, before),
                monitor_interval_seconds=0.2, **kwargs,
            )
        except Exception:
            if not started:
                event(dict(event="lease-end", apply_attempted=False, operation_succeeded=False,
                           rollback_confirmed=False, termination="refused-before-apply"))
            raise
