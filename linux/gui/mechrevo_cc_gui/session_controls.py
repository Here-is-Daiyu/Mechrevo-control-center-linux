"""User-session radio controls through NetworkManager and BlueZ; no EC access."""
from gi.repository import Gio, GLib

NM = "org.freedesktop.NetworkManager"
NM_PATH = "/org/freedesktop/NetworkManager"
BLUEZ = "org.bluez"
PROPERTIES = "org.freedesktop.DBus.Properties"
WIFI_PERMISSION = NM + ".enable-disable-wifi"


class SessionRadios:
    def __init__(self, connection=None):
        self.connection = connection

    def _call(self, destination, path, interface, method, arguments=None, *, write=False):
        if self.connection is None:
            self.connection = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        flags = Gio.DBusCallFlags.NO_AUTO_START
        if write:
            flags |= Gio.DBusCallFlags.ALLOW_INTERACTIVE_AUTHORIZATION
        return self.connection.call_sync(destination, path, interface, method, arguments, None,
                                         flags, 30000 if write else 2000, None).unpack()

    def _properties(self, destination, path, interface):
        return self._call(destination, path, PROPERTIES, "GetAll", GLib.Variant("(s)", (interface,)))[0]

    def status(self, kind):
        if kind not in ("wifi", "bluetooth"):
            raise ValueError("未知无线控制项")
        try:
            if kind == "wifi":
                properties = self._properties(NM, NM_PATH, NM)
                devices = self._call(NM, NM_PATH, NM, "GetDevices")[0]
                if not any(self._properties(NM, path, NM + ".Device").get("DeviceType") == 2 for path in devices):
                    raise RuntimeError("NetworkManager 没有检测到 Wi-Fi 设备")
                permission = self._call(NM, NM_PATH, NM, "GetPermissions")[0].get(WIFI_PERMISSION)
                enabled = properties.get("WirelessEnabled")
                hardware = properties.get("WirelessHardwareEnabled")
                if type(enabled) is not bool or type(hardware) is not bool:
                    raise RuntimeError("NetworkManager 无线状态不完整")
                return {"available": True, "enabled": enabled, "writable": permission in ("yes", "auth"),
                        "hardware_blocked": not hardware, "authorization_required": permission == "auth",
                        "reason": "硬件无线开关已关闭" if not hardware else
                                  "系统需要管理员认证" if permission == "auth" else
                                  "当前会话没有修改权限" if permission != "yes" else "",
                        "source": "NetworkManager", "target": NM_PATH}
            objects = self._call(BLUEZ, "/", "org.freedesktop.DBus.ObjectManager", "GetManagedObjects")[0]
            adapters = [(path, interfaces[BLUEZ + ".Adapter1"]) for path, interfaces in objects.items()
                        if BLUEZ + ".Adapter1" in interfaces]
            if not adapters:
                raise RuntimeError("BlueZ 没有检测到蓝牙控制器")
            if len(adapters) != 1:
                raise RuntimeError("检测到多个蓝牙控制器，请先在系统设置中选择；此入口不会批量切换")
            path, properties = adapters[0]
            if type(properties.get("Powered")) is not bool or not isinstance(properties.get("Address"), str) or not properties["Address"]:
                raise RuntimeError("BlueZ 电源状态不完整")
            return {"available": True, "enabled": properties["Powered"], "writable": True,
                    "source": "BlueZ", "target": path, "identity": properties["Address"],
                    "reason": "由系统校验当前会话的切换权限"}
        except (GLib.Error, RuntimeError) as error:
            return {"available": False, "writable": False, "reason": str(error)}

    def apply(self, kind, enabled, *, expected_target, expected_identity=None):
        if type(enabled) is not bool:
            raise ValueError("目标必须为布尔值")
        before = self.status(kind)
        if not before.get("available") or not before.get("writable"):
            raise RuntimeError(before.get("reason") or "当前会话不允许修改")
        if before["target"] != expected_target or (kind == "bluetooth" and before["identity"] != expected_identity):
            raise RuntimeError("无线设备已变化，请刷新后重新选择")
        if kind == "wifi" and enabled and before.get("hardware_blocked"):
            raise RuntimeError("硬件无线开关已关闭，无法通过软件启用")
        if before["enabled"] == enabled:
            return before
        destination, interface, property_name = ((NM, NM, "WirelessEnabled") if kind == "wifi" else
                                                (BLUEZ, BLUEZ + ".Adapter1", "Powered"))
        self._call(destination, expected_target, PROPERTIES, "Set",
                   GLib.Variant("(ssv)", (interface, property_name, GLib.Variant("b", enabled))), write=True)
        after = self.status(kind)
        if (not after.get("available") or after.get("target") != expected_target or after.get("enabled") != enabled
                or (kind == "bluetooth" and after.get("identity") != expected_identity)):
            raise RuntimeError("请求已发送，但最终状态未确认；请检查系统设置，不会自动重复或回滚")
        return after
