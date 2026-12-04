"""Dedicated sender connection for previews; Start is never automatically retried."""
import threading
from gi.repository import Gio, GLib
from mechrevo_cc.service import BUS_NAME
from mechrevo_cc.preview_service import INTERFACE, PATH
from .preview_protocol import PreviewCallError, PreviewReplyContract

class PreviewClient:
    def __init__(self, *, bus_type=Gio.BusType.SYSTEM, path=PATH, interface=INTERFACE, contract=None):
        self.bus_type = bus_type
        self.path, self.interface = path, interface
        self.contract_factory = type(contract) if contract is not None else PreviewReplyContract
        self.connection = None
        self.owner = None
        self.closed = False
        self.lock = threading.Lock()
        self.call_lock = threading.Lock()
        self.contract = contract if contract is not None else PreviewReplyContract()

    def _connection(self):
        with self.lock:
            if self.closed:
                raise RuntimeError("预览连接已关闭")
            if self.connection is not None:
                return self.connection
        address = Gio.dbus_address_get_for_bus_sync(self.bus_type, None)
        connection = Gio.DBusConnection.new_for_address_sync(
            address, Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT |
            Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION, None, None)
        connection.set_exit_on_close(False)
        try:
            owner = connection.call_sync(
                "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                "GetNameOwner", GLib.Variant("(s)", (BUS_NAME,)), None,
                Gio.DBusCallFlags.NO_AUTO_START, 1500, None).unpack()[0]
            with self.lock:
                if self.closed:
                    raise RuntimeError("预览连接已关闭")
                self.connection, self.owner = connection, owner
            return connection
        except Exception:
            connection.close_sync(None)
            raise

    def call(self, method, *arguments):
        if method not in ("Status", "Start", "Get", "Find", "Cancel"):
            raise PreviewCallError("未知预览方法", outcome_unknown=False)
        with self.call_lock:
            self.contract.check_query(method, arguments)
            try:
                connection = self._connection()
            except Exception as error:
                raise PreviewCallError(str(error), outcome_unknown=self.contract.pending) from error
            if method == "Start":
                try:
                    self.contract.begin(connection.get_unique_name(), *arguments)
                except PreviewCallError:
                    raise
                except Exception as error:
                    raise PreviewCallError(str(error), outcome_unknown=False) from error
            parameters = GLib.Variant("(" + "s" * len(arguments) + ")", arguments) if arguments else None
            try:
                response = connection.call_sync(self.owner, self.path, self.interface, method, parameters,
                                                None, Gio.DBusCallFlags.NO_AUTO_START, 1500, None)
                return self.contract.consume(method, response.unpack()[0])
            except Exception as error:
                # These errors come from bus routing before the unique owner
                # receives Start. NoReply/disconnection remain uncertain.
                if (method == "Start" and isinstance(error, GLib.Error)
                        and Gio.DBusError.get_remote_error(error) in (
                            "org.freedesktop.DBus.Error.ServiceUnknown",
                            "org.freedesktop.DBus.Error.NameHasNoOwner")):
                    self.contract.pending = False
                raise PreviewCallError(str(error), outcome_unknown=self.contract.pending) from error

    def reconnect(self):
        """Only an idle, confirmed client may deliberately acquire a new sender."""
        with self.call_lock:
            if not self.contract.can_reconnect:
                raise PreviewCallError("请求或恢复结果未确认，不能重新连接", outcome_unknown=True)
            with self.lock:
                if self.closed:
                    raise PreviewCallError("预览连接已关闭", outcome_unknown=False)
                connection = self.connection
            if connection is not None and not connection.is_closed():
                connection.close_sync(None)
            with self.lock:
                self.connection = None
                self.owner = None
            self._connection()
            self.contract = self.contract_factory()

    def close(self):
        with self.lock:
            self.closed = True
            connection = self.connection
        if connection is not None and not connection.is_closed():
            connection.close(None, None, None)
