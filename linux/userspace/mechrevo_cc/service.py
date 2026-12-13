"""Gio D-Bus service exposing only the read-only control-center contract."""

from __future__ import annotations

import argparse
import threading
import time
from typing import Any

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib

from .dbus_endpoints import BUS_NAME, OBJECT_PATH
from .readonly_contract import ReadonlyContract, encode_response
from .profile_sync import ProfileSyncWorker
from .performance_evidence import PerformanceEvidence
from .profile_sync_policy import SETTINGS_PATH
from .software_profile import legacy_sync_processes
from .status import collect_status, read_dmi_identity
from .status_cache import StatusCache


INTERFACE_NAME = "org.mechrevo.ControlCenter1"
INTROSPECTION_XML = f"""
<node>
  <interface name="{INTERFACE_NAME}">
    <signal name="PhysicalModeChanged"/>
    <method name="Status">
      <arg name="response_json" type="s" direction="out"/>
    </method>
    <method name="Plan">
      <arg name="operation" type="s" direction="in"/>
      <arg name="arguments_json" type="s" direction="in"/>
      <arg name="response_json" type="s" direction="out"/>
    </method>
    <method name="Preflight">
      <arg name="operation" type="s" direction="in"/>
      <arg name="arguments_json" type="s" direction="in"/>
      <arg name="response_json" type="s" direction="out"/>
    </method>
  </interface>
</node>
"""


class ReadonlyDbusService:
    def __init__(
        self,
        contract: ReadonlyContract | None = None,
        *,
        refresh_interval_seconds: float = 1.0,
        stale_after_seconds: float = 5.0,
        profile_sync: ProfileSyncWorker | None = None,
    ) -> None:
        self.profile_sync = profile_sync
        self._dmi_identity = None
        self._legacy_conflicts = []
        self._next_inventory_refresh = 0.0
        self.contract = contract or ReadonlyContract(collector=self._collect_status)
        self.status_cache = StatusCache(
            self.contract.status,
            self.contract.unavailable_status,
            refresh_interval_seconds=refresh_interval_seconds,
            stale_after_seconds=stale_after_seconds,
        )
        if profile_sync is not None:
            profile_sync.on_transition = self.status_cache.request_refresh
            self.status_cache.on_requested_refresh = self._notify_mode_change
        self._node = Gio.DBusNodeInfo.new_for_xml(INTROSPECTION_XML)
        self._lifecycle_lock = threading.Lock()
        self._connection: Gio.DBusConnection | None = None
        self._registration_id: int | None = None
        self._profile_sync_started = False
        self._status_cache_started = False

    def _notify_mode_change(self):
        connection = self._connection
        if connection is not None:
            try:
                connection.emit_signal(None, OBJECT_PATH, INTERFACE_NAME, "PhysicalModeChanged", None)
            except GLib.Error:
                # Clients still poll Status if the bus disconnects during publication.
                pass

    def _collect_status(self):
        # This snapshot is for display. Lease admission performs its own live scan.
        if time.monotonic() >= self._next_inventory_refresh:
            self._dmi_identity = read_dmi_identity()
            self._legacy_conflicts = legacy_sync_processes()
            self._next_inventory_refresh = time.monotonic() + 30
        return collect_status(
            profile_sync_status=self.profile_sync.status() if self.profile_sync else None,
            legacy_conflicts=self._legacy_conflicts,
            dmi_identity=self._dmi_identity,
        )

    def register(self, connection: Gio.DBusConnection) -> None:
        with self._lifecycle_lock:
            if self._registration_id is not None:
                raise RuntimeError("read-only D-Bus service is already registered")

            interface = self._node.interfaces[0]
            registration_id = connection.register_object(
                OBJECT_PATH, interface, self._on_method_call, None, None
            )
            if not registration_id:
                raise RuntimeError("failed to register read-only D-Bus object")
            self._connection = connection
            self._registration_id = registration_id

            try:
                if self.profile_sync is not None:
                    if not self.profile_sync.start():
                        raise RuntimeError("failed to start profile synchronizer")
                    self._profile_sync_started = True
                if not self.status_cache.start():
                    raise RuntimeError("failed to start Status cache")
                self._status_cache_started = True
            except BaseException as error:
                cleanup_errors = self._unregister_locked()
                for action, cleanup_error in cleanup_errors:
                    error.add_note(
                        f"cleanup after service startup failure also failed "
                        f"during {action}: {cleanup_error}"
                    )
                raise

    def unregister(self, connection: Gio.DBusConnection) -> None:
        with self._lifecycle_lock:
            if self._connection is not None and connection is not self._connection:
                raise RuntimeError(
                    "cannot unregister the service through a different D-Bus connection"
                )
            cleanup_errors = self._unregister_locked()
        if cleanup_errors:
            action, first_error = cleanup_errors[0]
            error = RuntimeError(
                f"failed to fully unregister read-only D-Bus service during {action}"
            )
            for later_action, later_error in cleanup_errors[1:]:
                error.add_note(
                    f"additional cleanup failure during {later_action}: {later_error}"
                )
            raise error from first_error

    def _unregister_locked(self) -> list[tuple[str, BaseException]]:
        """Close ingress and stop only components started by this service."""

        cleanup_errors: list[tuple[str, BaseException]] = []
        if self._registration_id is not None and self._connection is not None:
            try:
                unregistered = self._connection.unregister_object(
                    self._registration_id
                )
                if unregistered is False:
                    raise RuntimeError("D-Bus object was not registered")
            except BaseException as error:
                cleanup_errors.append(("D-Bus object removal", error))
            else:
                self._registration_id = None
                self._connection = None

        if self._status_cache_started:
            try:
                self.status_cache.stop()
            except BaseException as error:
                cleanup_errors.append(("Status cache stop", error))
            else:
                self._status_cache_started = False

        if self._profile_sync_started and self.profile_sync is not None:
            try:
                self.profile_sync.stop()
            except BaseException as error:
                cleanup_errors.append(("profile synchronizer stop", error))
            else:
                self._profile_sync_started = False
        return cleanup_errors

    def _on_method_call(
        self,
        _connection: Gio.DBusConnection,
        _sender: str,
        _object_path: str,
        _interface_name: str,
        method_name: str,
        parameters: GLib.Variant,
        invocation: Gio.DBusMethodInvocation,
    ) -> None:
        operation = ""
        try:
            unpacked = parameters.unpack()
            if method_name == "Status":
                encoded = encode_response(self.status_cache.get_status())
            elif method_name in ("Plan", "Preflight"):
                operation, arguments_json = unpacked
                encoded = self.contract.dispatch_json(
                    method_name, operation, arguments_json
                )
            else:  # pragma: no cover - rejected by GDBus introspection
                encoded = self.contract.dispatch_json(method_name)
        except Exception as error:
            encoded = self._encode_internal_error(
                method_name, str(operation), error
            )
        invocation.return_value(GLib.Variant("(s)", (encoded,)))

    def _encode_internal_error(
        self, method: str, operation: str, error: Exception
    ) -> str:
        """Return a minimal terminal reply for an unexpected callback error."""

        message = f"{type(error).__name__}: {error}"
        if method == "Status":
            try:
                payload = dict(
                    self.contract.unavailable_status(
                        "service-internal-error", message
                    )
                )
                payload["read_only"] = True
                payload["status_error"] = {
                    "code": "service-internal-error",
                    "message": message,
                }
                return encode_response(payload)
            except Exception:
                payload = {
                    "machine": {"exact_match": False},
                    "backend": {"available": False, "reason": message},
                    "features": {},
                    "read_only": True,
                    "status_error": {
                        "code": "service-internal-error",
                        "message": message,
                    },
                }
                return encode_response(payload)
        return encode_response({
            "ok": False,
            "read_only": True,
            "method": method,
            "operation": operation,
            "error": {
                "code": "service-internal-error",
                "message": message,
            },
        })


def run(bus_type: Gio.BusType, *, profile_sync_enabled: bool = False, previews_enabled: bool = False,
        daily_controls_enabled: bool = False) -> int:
    if previews_enabled and bus_type != Gio.BusType.SYSTEM:
        raise ValueError("native previews require the system bus")
    if previews_enabled and profile_sync_enabled:
        raise ValueError("short previews require the profile synchronizer to be disabled")
    if daily_controls_enabled and bus_type != Gio.BusType.SYSTEM:
        raise ValueError("native daily controls require the system bus")
    if daily_controls_enabled and previews_enabled:
        raise ValueError("daily controls and experimental previews use separate deployments")
    loop = GLib.MainLoop()
    service = ReadonlyDbusService(
        profile_sync=ProfileSyncWorker(enabled=True, evidence=PerformanceEvidence(), settings_path=SETTINGS_PATH)
        if profile_sync_enabled else None
    )
    registration: dict[str, Any] = {}

    def on_bus_acquired(connection: Gio.DBusConnection, _name: str) -> None:
        registration["connection"] = connection
        try:
            service.register(connection)
            if previews_enabled:
                from .preview_service import PreviewDbusService
                registration["previews"] = PreviewDbusService(connection)
            if daily_controls_enabled:
                from .daily_service import DailyDbusService
                registration["settings"] = DailyDbusService(connection, profile_sync=service.profile_sync)
        except Exception as error:  # GLib callback exceptions are not propagated
            registration["startup_error"] = error
            loop.quit()

    def on_name_lost(_connection: Gio.DBusConnection | None, _name: str) -> None:
        registration.setdefault(
            "name_error",
            RuntimeError(f"lost or failed to acquire D-Bus name {_name}"),
        )
        loop.quit()

    def on_name_acquired(_connection, _name):
        try:
            settings = registration.get("settings")
            if settings is not None:
                settings.start_background_work()
        except Exception as error:
            registration["startup_error"] = error
            loop.quit()

    owner_id = Gio.bus_own_name(
        bus_type,
        BUS_NAME,
        Gio.BusNameOwnerFlags.NONE,
        on_bus_acquired,
        on_name_acquired,
        on_name_lost,
    )
    cleanup_error: Exception | None = None
    signal_sources = []
    if previews_enabled or daily_controls_enabled:
        import signal
        from gi.repository import GLibUnix
        def stop():
            loop.quit()
            return GLib.SOURCE_CONTINUE
        signal_sources = [GLibUnix.signal_add(GLib.PRIORITY_DEFAULT, signum, stop)
                          for signum in (signal.SIGINT, signal.SIGTERM)]
    try:
        loop.run()
    finally:
        connection = registration.get("connection")
        if connection is not None:
            settings = registration.get("settings")
            if settings is not None:
                try:
                    settings.close()
                except Exception as error:
                    cleanup_error = error
            previews = registration.get("previews")
            if previews is not None:
                try:
                    previews.close()
                except Exception as error:
                    cleanup_error = error
            try:
                service.unregister(connection)
            except Exception as error:
                if cleanup_error is None:
                    cleanup_error = error
                else:
                    cleanup_error.add_note(str(error))
        for source in signal_sources:
            GLib.source_remove(source)
        Gio.bus_unown_name(owner_id)
    startup_error = registration.get("startup_error")
    if isinstance(startup_error, Exception):
        if cleanup_error is not None:
            startup_error.add_note(
                f"final service cleanup also failed: {cleanup_error}"
            )
        raise RuntimeError("read-only D-Bus service failed to start") from startup_error
    name_error = registration.get("name_error")
    if isinstance(name_error, Exception):
        if cleanup_error is not None:
            name_error.add_note(
                f"final service cleanup also failed: {cleanup_error}"
            )
        raise RuntimeError("read-only D-Bus service lost its bus name") from name_error
    if cleanup_error is not None:
        raise cleanup_error
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--bus", choices=("system", "session"), default="system"
    )
    parser.add_argument(
        "--profile-sync",
        action="store_true",
        help="synchronize the physical performance key to power-profiles-daemon",
    )
    parser.add_argument("--enable-short-previews", action="store_true",
                        help="explicitly enable the named five-second preview interface; requires independent deployment and policy")
    parser.add_argument("--enable-daily-controls", action="store_true",
                        help="enable committed Fn/Win/Logo settings with independent policy and kernel gate")
    arguments = parser.parse_args()
    return run(
        Gio.BusType.SYSTEM if arguments.bus == "system" else Gio.BusType.SESSION,
        profile_sync_enabled=arguments.profile_sync,
        previews_enabled=arguments.enable_short_previews,
        daily_controls_enabled=arguments.enable_daily_controls,
    )


if __name__ == "__main__":
    raise SystemExit(main())
