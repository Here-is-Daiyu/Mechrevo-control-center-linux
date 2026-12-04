"""Worker-side polkit adapter bound to the invocation's D-Bus connection."""

from __future__ import annotations

import threading

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib

from .logo_preview import POLKIT_ACTION, PreviewError, require_not_cancelled, require_sender


class PolkitLogoAuthorizer:
    """Use the service connection, never a UID/PID supplied in request JSON.

    Production must pass its system-bus connection. Tests pass a private session
    bus hosting a fake authority; no real policy or authentication agent is used.
    Blocking calls have bounded timeouts and belong on the admission worker.
    """

    def __init__(self, connection: Gio.DBusConnection, *, timeout_ms: int = 15000) -> None:
        if not 1 <= timeout_ms <= 30000:
            raise ValueError("authorization timeout must be between 1 and 30000 ms")
        self._action = POLKIT_ACTION
        self._connection = connection
        self._timeout_ms = timeout_ms

    def _uid(self, sender: str, cancel: threading.Event) -> int:
        require_sender(sender)
        require_not_cancelled(cancel)
        try:
            reply = self._connection.call_sync(
                "org.freedesktop.DBus", "/org/freedesktop/DBus",
                "org.freedesktop.DBus", "GetConnectionUnixUser",
                GLib.Variant("(s)", (sender,)), GLib.VariantType.new("(u)"),
                Gio.DBusCallFlags.NO_AUTO_START, min(self._timeout_ms, 5000), None,
            )
        except GLib.Error as error:
            raise PreviewError("sender-unavailable", "D-Bus sender is no longer available") from error
        require_not_cancelled(cancel)
        return reply.unpack()[0]

    def check_sender(self, sender: str, uid: int, cancel: threading.Event) -> None:
        if self._uid(sender, cancel) != uid:
            raise PreviewError("identity-changed", "D-Bus caller identity changed")

    def authorize(self, sender: str, cancel: threading.Event) -> int:
        uid = self._uid(sender, cancel)
        try:
            reply = self._connection.call_sync(
                "org.freedesktop.PolicyKit1", "/org/freedesktop/PolicyKit1/Authority",
                "org.freedesktop.PolicyKit1.Authority", "CheckAuthorization",
                GLib.Variant("((sa{sv})sa{ss}us)", (
                    ("system-bus-name", {"name": GLib.Variant("s", sender)}),
                    self._action, {}, 1, "",
                )),
                GLib.VariantType.new("((bba{ss}))"),
                Gio.DBusCallFlags.NO_AUTO_START, self._timeout_ms, None,
            )
        except GLib.Error as error:
            raise PreviewError("authorization-unavailable", "polkit authorization failed or timed out") from error
        require_not_cancelled(cancel)
        authorized, _challenge, _details = reply.unpack()[0]
        if authorized is not True:
            raise PreviewError("not-authorized", "Hardware preview authorization was denied")
        self.check_sender(sender, uid, cancel)
        return uid


class PolkitPreviewAuthorizer(PolkitLogoAuthorizer):
    def __init__(self, connection, action, *, timeout_ms=15000):
        from .preview_requests import POLICY_ACTIONS
        if action not in POLICY_ACTIONS.values():
            raise ValueError("unknown preview authorization action")
        super().__init__(connection, timeout_ms=timeout_ms)
        self._action = action


class PolkitDailyAuthorizer(PolkitLogoAuthorizer):
    def __init__(self, connection, action, *, timeout_ms=15000):
        from .daily_controls import POLICY_ACTIONS
        if action not in POLICY_ACTIONS.values():
            raise ValueError("unknown daily-control authorization action")
        super().__init__(connection, timeout_ms=timeout_ms)
        self._action = action
