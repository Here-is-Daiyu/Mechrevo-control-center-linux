"""Persist an authorized policy; act on logind's real local session lock state.

Restore only this observer's verified off transaction on the same session's unlock.
No key interception, arbitrary EC access, or lock-screen polkit.
The system broker owns the observer independently of the GUI lifetime.
"""
from __future__ import annotations

import json
import os
import stat
import threading
import uuid
from pathlib import Path

from .logo_preview import PreviewError, require_not_cancelled
from .profile import LOGO_BREATHING_COLORS, logo_color_raw

LOGO_FIELDS = ("logo_effect", "logo_brightness", "logo_red_raw", "logo_green_raw",
               "logo_blue_raw", "logo_breathing_color")


def logo_signature(snapshot):
    return tuple(snapshot.get(key) for key in LOGO_FIELDS)


def restore_request(snapshot):
    """Encode a representable EC snapshot using the existing named Logo API."""
    effect = snapshot.get("logo_effect")
    brightness = snapshot.get("logo_brightness")
    if type(brightness) is not int or not 1 <= brightness <= 4 or type(effect) is not int or effect not in (0, 1, 2):
        return None
    target = dict(state="on", effect=("single", "breathing", "mix")[effect], brightness=brightness)
    if effect == 0:
        rgb = []
        for color in ("red", "green", "blue"):
            raw = snapshot.get("logo_" + color + "_raw")
            if type(raw) is not int or not 0 <= raw <= 50:
                return None
            # Smallest byte that maps exactly to the observed EC channel.
            value = (raw * 51 + 9) // 10
            if logo_color_raw(value) != raw:
                return None
            rgb.append(value)
        if not any(rgb):
            return None
        target["rgb"] = rgb
    elif effect == 1:
        target["color"] = next((name for name, (value, _rgb) in LOGO_BREATHING_COLORS.items()
                                if value == snapshot.get("logo_breathing_color")), None)
        if target["color"] is None:
            return None
    return json.dumps(target, separators=(",", ":"))


class LogindSessions:
    def __init__(self, connection):
        self.connection = connection

    def _call(self, path, interface, method, parameters, signature):
        from gi.repository import Gio, GLib
        return self.connection.call_sync(
            "org.freedesktop.login1", path, interface, method, parameters,
            GLib.VariantType.new(signature), Gio.DBusCallFlags.NO_AUTO_START, 2000, None).unpack()

    def read(self):
        from gi.repository import GLib
        sessions = self._call("/org/freedesktop/login1", "org.freedesktop.login1.Manager",
                              "ListSessions", None, "(a(susso))")[0]
        result = {}
        for _id, uid, _user, _seat, path in sessions:
            props = self._call(path, "org.freedesktop.DBus.Properties", "GetAll",
                               GLib.Variant("(s)", ("org.freedesktop.login1.Session",)), "(a{sv})")[0]
            # Missing/unknown properties fail closed. Greeters, SSH, TTY and
            # inactive seats must never switch off another user's lighting.
            if (props.get("Remote") is False and props.get("Active") is True
                    and props.get("Type") in ("wayland", "x11") and props.get("Class") == "user"
                    and props.get("Seat", ("",))[0] and props.get("User", (None,))[0] == uid
                    and type(props.get("LockedHint")) is bool):
                result[(path, uid)] = props["LockedHint"]
        return result


class _LockAuthorizer:
    """Internal, fixed Logo-Off capability; never accepted from D-Bus input."""
    def __init__(self, policy, session):
        self.policy, self.session = policy, session
        self.generation = policy.generation

    def authorize(self, _sender, cancel):
        self.check_sender(_sender, self.session[1], cancel)
        return self.session[1]

    def check_sender(self, _sender, uid, cancel):
        require_not_cancelled(cancel)
        if (uid != self.session[1] or not self.policy.enabled or self.policy.stop.is_set()
                or self.generation != self.policy.generation
                or self.policy.sessions.read().get(self.session) is not True):
            raise PreviewError("cancelled", "锁屏状态或自动关灯策略已变化")
        require_not_cancelled(cancel)


class _RestoreAuthorizer(_LockAuthorizer):
    origin = "session-unlock"

    def __init__(self, policy, saved, tasks):
        super().__init__(policy, saved["session"])
        self.saved, self.tasks = saved, tasks

    def check_sender(self, _sender, uid, cancel):
        require_not_cancelled(cancel)
        sessions = self.policy.sessions.read()
        if (uid != self.session[1] or not self.policy.enabled or self.policy.stop.is_set()
                or self.generation != self.policy.generation
                or sessions.get(self.session) is not False or any(sessions.values())
                or self.tasks.logo_revision != self.saved["revision"]):
            raise PreviewError("cancelled", "会话、锁屏策略或 Logo 设置已变化，取消恢复")
        require_not_cancelled(cancel)

    def check_snapshot(self, before):
        if logo_signature(before) != self.saved["off"]:
            raise PreviewError("cancelled", "Logo 已被更改，保留当前状态")


class LogoLockPolicy:
    def __init__(self, path: Path, sessions):
        self.path, self.sessions = path, sessions
        self.lock = threading.RLock()
        self.enabled = False
        self.error = None
        self.last_result = None
        self.pending_id = None
        self.pending_kind = self.pending_session = None
        self.pending_generation = None
        self.saved = None  # Memory only: broker restart never replays stale light state.
        self.generation = 0
        self.handled = set()
        self.stop = threading.Event()
        self.thread = None
        try:
            info = path.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or info.st_mode & 0o077 or info.st_size > 1024):
                raise ValueError("unsafe lock-light policy file")
            data = json.loads(path.read_text())
            if set(data) != {"enabled"} or type(data["enabled"]) is not bool:
                raise ValueError("invalid lock-light policy")
            self.enabled = data["enabled"]
        except FileNotFoundError:
            pass
        except Exception as error:
            self.error = str(error)  # Never infer consent from a corrupt file.

    def status(self):
        with self.lock:
            return dict(enabled=self.enabled, running=self.thread is not None and self.thread.is_alive(),
                        error=self.error, last_result=self.last_result)

    def configure(self, enabled):
        if type(enabled) is not bool:
            raise ValueError("expected boolean policy")
        with self.lock:
            temporary = self.path.with_name(".lock-logo-" + uuid.uuid4().hex)
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            try:
                with os.fdopen(fd, "w") as stream:
                    json.dump({"enabled": enabled}, stream)
                    stream.write("\n")
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, self.path)
                parent = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
                try: os.fsync(parent)
                finally: os.close(parent)
            finally:
                temporary.unlink(missing_ok=True)
            if self.enabled != enabled:
                self.handled.clear()
                self.saved = None
                self.generation += 1
            self.enabled, self.error = enabled, None

    def poll_once(self, tasks, sender):
        if self.pending_id is not None:
            try:
                record = tasks.get(sender, self.pending_id)
            except Exception as error:
                with self.lock: self.error = str(error)
                return
            if record["phase"] == "finished":
                with self.lock:
                    self.last_result = {key: record.get(key) for key in
                                        ("operation_id", "committed", "target_confirmed", "error", "outcome")}
                    self.error = record.get("error")
                    if self.pending_kind == "off" and self.pending_generation == self.generation and self.enabled:
                        before, current = record.get("before", {}), record.get("current") or {}
                        off = dict(before, logo_brightness=0)
                        raw = restore_request(before)
                        if (record.get("committed") and record.get("target_confirmed") and raw
                                and logo_signature(current) == logo_signature(off) and self.saved is None):
                            self.saved = dict(session=self.pending_session, raw=raw,
                                              off=logo_signature(off), revision=record["logo_revision"])
                    elif self.pending_kind == "restore":
                        self.saved = None
                    self.pending_id = None
                    self.pending_kind = self.pending_session = self.pending_generation = None
            else:
                return
        with self.lock:
            if not self.enabled or self.stop.is_set():
                return
        try:
            sessions = self.sessions.read()
            locked = {key for key, value in sessions.items() if value is True}
            with self.lock:
                # Keep deduplication across read errors; remove only confirmed
                # unlocked/disappeared sessions after a successful full scan.
                self.handled.intersection_update(locked)
                pending = sorted(locked - self.handled)
                saved = self.saved
                if saved and (saved["session"] not in sessions or tasks.logo_revision != saved["revision"]):
                    self.saved = saved = None
            if saved and not locked and sessions.get(saved["session"]) is False:
                try:
                    record = tasks.submit_unlock_logo_restore(sender, saved["raw"], _RestoreAuthorizer(self, saved, tasks))
                except PreviewError as error:
                    if error.code == "busy": return
                    raise
                with self.lock:
                    self.pending_id = record["operation_id"]
                    self.pending_kind = "restore"
                return
            if saved and locked:
                with self.lock: self.handled.update(locked)
                return  # One physical Logo; retain the first lock's original state.
            for session in pending:
                with self.lock:
                    if not self.enabled or self.stop.is_set(): return
                try:
                    record = tasks.submit_lock_logo_off(sender, _LockAuthorizer(self, session))
                except PreviewError as error:
                    if error.code == "busy":
                        return  # Retry admission on the next scan while still locked.
                    raise
                with self.lock:
                    self.handled.add(session)
                    self.pending_id = record["operation_id"]
                    self.pending_kind, self.pending_session = "off", session
                    self.pending_generation = self.generation
                    self.error = None
                return
        except Exception as error:
            with self.lock: self.error = str(error)

    def start(self, tasks, sender):
        if self.thread is not None:
            raise RuntimeError("lock observer already started")
        def work():
            while not self.stop.is_set():
                self.poll_once(tasks, sender)
                self.stop.wait(1)
        self.thread = threading.Thread(target=work, name="lock-logo")
        self.thread.start()

    def close(self):
        self.stop.set()
        if self.thread is not None:
            self.thread.join()
