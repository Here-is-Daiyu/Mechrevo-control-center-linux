"""Read-only Gio D-Bus adapter for the GTK process."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from typing import Any, Protocol

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib

from mechrevo_cc.service import BUS_NAME, INTERFACE_NAME, OBJECT_PATH


class StatusFallback(Protocol):
    def get_status(self) -> Mapping[str, Any]: ...


class DbusReadonlyAdapter:
    def __init__(
        self,
        fallback: StatusFallback,
        *,
        bus_type: Gio.BusType | None = None,
        proxy: Any | None = None,
        timeout_msec: int = 1500,
    ) -> None:
        self.on_mode_change = None
        self._fallback = fallback
        self._bus_type = (
            bus_type if bus_type is not None else self._configured_bus_type()
        )
        self._proxy = proxy
        self._timeout_msec = timeout_msec

    @staticmethod
    def _configured_bus_type() -> Gio.BusType:
        configured = os.environ.get("MECHREVO_DBUS_BUS", "system").lower()
        return Gio.BusType.SESSION if configured == "session" else Gio.BusType.SYSTEM

    def _get_proxy(self) -> Any:
        if self._proxy is None:
            self._proxy = Gio.DBusProxy.new_for_bus_sync(
                self._bus_type,
                Gio.DBusProxyFlags.DO_NOT_AUTO_START,
                None,
                BUS_NAME,
                OBJECT_PATH,
                INTERFACE_NAME,
                None,
            )
            self._proxy.connect("g-signal", self._on_signal)
        return self._proxy

    def _on_signal(self, _proxy, _sender, name, _parameters):
        if name == "PhysicalModeChanged" and self.on_mode_change is not None:
            self.on_mode_change()

    def _call(self, method: str, operation: str = "", arguments: Mapping[str, Any] | None = None) -> Mapping[str, Any]:
        parameters = None
        if method in ("Plan", "Preflight"):
            parameters = GLib.Variant(
                "(ss)",
                (
                    operation,
                    json.dumps(arguments or {}, ensure_ascii=False, sort_keys=True),
                ),
            )
        reply = self._get_proxy().call_sync(
            method,
            parameters,
            Gio.DBusCallFlags.NO_AUTO_START,
            self._timeout_msec,
            None,
        )
        encoded = reply.unpack()[0]
        payload = json.loads(encoded)
        if not isinstance(payload, dict) or payload.get("read_only") is not True:
            raise ValueError("D-Bus service returned an invalid read-only payload")
        return payload

    def get_status(self) -> Mapping[str, Any]:
        try:
            payload = dict(self._call("Status"))
            payload["status_source"] = "dbus"
            payload["dbus"] = {
                "available": True,
                "read_only": True,
                "fallback": False,
            }
            return payload
        except Exception as error:
            payload = dict(self._fallback.get_status())
            payload["read_only"] = True
            payload["status_source"] = "local-readonly-recovery"
            payload["status_cache"] = {
                "enabled": False,
                "cached": False,
                "generation": 0,
                "refreshing": False,
                "stale": False,
                "age_ms": 0,
                "stale_after_ms": None,
                "last_success_utc": None,
                "last_attempt_utc": None,
                "last_error": None,
            }
            payload["dbus"] = {
                "available": False,
                "read_only": True,
                "fallback": True,
                "reason": str(error),
            }
            return payload

    def plan(self, operation: str, arguments: Mapping[str, Any]) -> Mapping[str, Any]:
        try:
            return self._call("Plan", operation, arguments)
        except Exception as error:
            return self._unavailable("Plan", operation, error)

    def preflight(self, operation: str, arguments: Mapping[str, Any]) -> Mapping[str, Any]:
        try:
            return self._call("Preflight", operation, arguments)
        except Exception as error:
            return self._unavailable("Preflight", operation, error)

    @staticmethod
    def _unavailable(method: str, operation: str, error: Exception) -> Mapping[str, Any]:
        return {
            "ok": False,
            "read_only": True,
            "method": method,
            "operation": operation,
            "error": {"code": "dbus-unavailable", "message": str(error)},
        }
