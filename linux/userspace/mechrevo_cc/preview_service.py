"""Optional, finite preview interface hosted by the existing system broker."""
from __future__ import annotations
import json
from pathlib import Path
from gi.repository import Gio, GLib
from .logo_preview import PreviewError
from .preview_authorization import PolkitPreviewAuthorizer
from .preview_native import NativePreview
from .preview_tasks import PreviewTasks, PreviewAudit

INTERFACE = "org.mechrevo.ControlCenter.Preview1"
PATH = "/org/mechrevo/ControlCenter1/Preview"
XML = f"""<node><interface name="{INTERFACE}">
<method name="Status"><arg type="s" direction="out"/></method>
<method name="Start"><arg type="s" direction="in"/><arg type="s" direction="in"/><arg type="s" direction="in"/><arg type="s" direction="out"/></method>
<method name="Get"><arg type="s" direction="in"/><arg type="s" direction="out"/></method>
<method name="Find"><arg type="s" direction="in"/><arg type="s" direction="out"/></method>
<method name="Cancel"><arg type="s" direction="in"/><arg type="s" direction="out"/></method>
<signal name="Changed"><arg type="s"/></signal>
</interface></node>"""


class PreviewDbusService:
    def __init__(self, connection, *, tasks=None, path=PATH, interface=INTERFACE):
        self.connection = connection
        self.path, self.interface = path, interface
        self.tasks = tasks or PreviewTasks(
            authorizer_factory=lambda action: PolkitPreviewAuthorizer(connection, action),
            native=NativePreview(), audit=PreviewAudit(Path("/var/lib/mechrevo-control-center/previews")),
        )
        self.tasks.notify = self._notify
        self.registration = 0
        self.subscription = 0
        try:
            self.subscription = connection.signal_subscribe(
                "org.freedesktop.DBus", "org.freedesktop.DBus", "NameOwnerChanged",
                "/org/freedesktop/DBus", None, Gio.DBusSignalFlags.NONE, self._owner_changed)
            self.registration = connection.register_object(
                self.path, Gio.DBusNodeInfo.new_for_xml(XML.replace(INTERFACE, self.interface)).interfaces[0], self._call, None, None)
            if not self.registration:
                raise RuntimeError("preview D-Bus registration failed")
        except Exception:
            self.close()
            raise

    def _owner_changed(self, _connection, _sender, _path, _interface, _signal, parameters):
        name, old, new = parameters.unpack()
        if name.startswith(":") and old and not new:
            self.tasks.disconnect(name)

    def _notify(self, sender, record):
        def send():
            if self.registration:
                self.connection.emit_signal(sender, self.path, self.interface, "Changed",
                                            GLib.Variant("(s)", (json.dumps(record),)))
            return GLib.SOURCE_REMOVE
        GLib.idle_add(send)

    def _call(self, _connection, sender, _path, _interface, method, parameters, invocation):
        try:
            args = parameters.unpack()
            if method == "Status":
                result = self.tasks.status()
            elif method == "Start":
                result = self.tasks.submit(sender, *args)
            elif method == "Get":
                result = self.tasks.get(sender, *args)
            elif method == "Find":
                result = self.tasks.find(sender, *args)
            elif method == "Cancel":
                result = self.tasks.cancel(sender, *args)
            else:
                raise PreviewError("unknown-method", method)
            payload = {"ok": True, "result": result}
        except Exception as error:
            payload = {"ok": False, "error": {"code": getattr(error, "code", "service-error"), "message": str(error)}}
        invocation.return_value(GLib.Variant("(s)", (json.dumps(payload),)))

    def close(self):
        errors = []
        if self.registration:
            try:
                self.connection.unregister_object(self.registration)
            except Exception as error:
                errors.append(error)
            self.registration = 0
        if self.subscription:
            try:
                self.connection.signal_unsubscribe(self.subscription)
            except Exception as error:
                errors.append(error)
            self.subscription = 0
        try:
            self.tasks.close()
        except Exception as error:
            errors.append(error)
        if errors:
            raise RuntimeError("preview cleanup failed: " + "; ".join(map(str, errors))) from errors[0]
