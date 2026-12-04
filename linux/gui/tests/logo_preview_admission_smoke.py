#!/usr/bin/env python3
"""M1a admission over a private real bus, fake polkit and fake hardware only.

The fixture interface is deliberately not the proposed product task interface.
It runs blocking admission on workers while the GLib bus loop remains responsive.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from gi.repository import Gio, GLib, GLibUnix

from mechrevo_cc.backend import SUPPORT_EXPLICIT_LEASE_END, SUPPORT_LID_LOGO
from mechrevo_cc.logo_preview import POLKIT_ACTION, LogoPreviewAdmission, PreviewError
from mechrevo_cc.preview_authorization import PolkitLogoAuthorizer
from mechrevo_cc.validation import logo_validation_preflight


NAME = "org.mechrevo.TestLogoAdmission1"
PATH = "/org/mechrevo/TestLogoAdmission1"
AUTHORITY = "org.freedesktop.PolicyKit1"
AUTH_PATH = "/org/freedesktop/PolicyKit1/Authority"
AUTH_IFACE = "org.freedesktop.PolicyKit1.Authority"
XML = f"""<node><interface name="{NAME}">
  <method name="PreviewLogo">
    <arg type="s" direction="in"/><arg type="s" direction="in"/>
    <arg type="s" direction="out"/>
  </method>
  <method name="Configure"><arg type="s" direction="in"/></method>
  <method name="Stats"><arg type="s" direction="out"/></method>
</interface></node>"""
AUTH_XML = f"""<node><interface name="{AUTH_IFACE}">
  <method name="CheckAuthorization">
    <arg type="(sa{{sv}})" direction="in"/>
    <arg type="s" direction="in"/><arg type="a{{ss}}" direction="in"/>
    <arg type="u" direction="in"/><arg type="s" direction="in"/>
    <arg type="(bba{{ss}})" direction="out"/>
  </method>
</interface></node>"""
ARGS = json.dumps({"state": "on", "effect": "single", "brightness": 4, "rgb": [0, 255, 255]})


def serve() -> None:
    connection = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    loop = GLib.MainLoop()
    release = threading.Event()
    lock = threading.Lock()
    scenario = "allow"
    executions: list[dict] = []
    subjects: list[dict] = []
    results: list[dict] = []
    preflights: list[dict] = []
    pending = []
    workers = ThreadPoolExecutor(max_workers=4)
    temporary = tempfile.TemporaryDirectory(prefix="mechrevo-logo-fixture-")
    root = Path(temporary.name)
    for directory in ("proc", "hwmon/hwmon0", "power/AC0"):
        (root / directory).mkdir(parents=True)
    (root / "hwmon/hwmon0/name").write_text("k10temp\n")
    (root / "hwmon/hwmon0/temp1_input").write_text("40000\n")
    (root / "power/AC0/type").write_text("Mains\n")
    (root / "power/AC0/online").write_text("1\n")

    def preflight(request):
        snapshot = {
            "writes_enabled": scenario != "closed-gate",
            "supported": SUPPORT_EXPLICIT_LEASE_END | SUPPORT_LID_LOGO,
            "project_id": 0x1A, "mode_name": "balanced", "fan_mode_raw": 0x20,
            "custom_mode": 0, "candidate_cpu_temp_c": 40, "candidate_gpu_temp_c": 35,
        }
        result = logo_validation_preflight(
            snapshot, lease_state="idle", proc_root=root / "proc",
            hwmon_root=root / "hwmon", power_root=root / "power",
            load_average=(0.1, 0.1, 0.1), cpu_count=8,
        )
        with lock:
            preflights.append(result)
        return result

    def execute(permitted, cancel):
        with lock:
            executions.append({
                "request_id": permitted.request_id, "uid": permitted.uid,
                "sender": permitted.sender, "duration_seconds": permitted.duration_seconds,
                "arguments": permitted.request.arguments(),
            })
        if scenario == "hold" and not release.wait(3):
            raise TimeoutError("fixture was not released")

    admission = LogoPreviewAdmission(
        authorizer=PolkitLogoAuthorizer(connection, timeout_ms=500),
        machine_reader=lambda: {"exact_match": scenario != "machine-mismatch"},
        preflight=preflight, execute=execute,
    )

    def respond(invocation, value):
        invocation.return_value(GLib.Variant("(s)", (json.dumps(value),)))
        return GLib.SOURCE_REMOVE

    def run_preview(sender, request_id, arguments, invocation):
        try:
            permitted = admission.run(sender, request_id, arguments)
            result = {"ok": True, "operation_id": permitted.operation_id,
                      "uid": permitted.uid, "sender": permitted.sender,
                      "duration_seconds": permitted.duration_seconds}
        except PreviewError as error:
            result = {"ok": False, "error": error.code}
        except Exception as error:
            result = {"ok": False, "error": f"unexpected: {error}"}
        with lock:
            results.append({"request_id": request_id, **result})
        GLib.idle_add(respond, invocation, result)

    def fixture_call(_connection, sender, _path, _interface, method, parameters, invocation):
        nonlocal scenario
        if method == "Configure":
            scenario = parameters.unpack()[0]
            if scenario == "hold":
                release.clear()
            else:
                release.set()
            invocation.return_value(GLib.Variant("()", ()))
        elif method == "Stats":
            with lock:
                encoded = json.dumps({"executions": executions, "subjects": subjects,
                                      "results": results, "preflights": preflights})
            invocation.return_value(GLib.Variant("(s)", (encoded,)))
        else:
            request_id, arguments = parameters.unpack()
            workers.submit(run_preview, sender, request_id, arguments, invocation)

    def authorize(_connection, _sender, _path, _interface, _method, parameters, invocation):
        subject, action, details, flags, cancellation_id = parameters.unpack()
        with lock:
            subjects.append({"kind": subject[0], "fields": subject[1], "action": action,
                             "details": details, "flags": flags, "cancellation_id": cancellation_id})
        if scenario == "authority-error":
            invocation.return_dbus_error("org.freedesktop.PolicyKit1.Error.Failed", "fixture authority failure")
        elif scenario == "timeout":
            pending.append(invocation)
        elif scenario == "disconnect-in-auth":
            def late_reply():
                invocation.return_value(GLib.Variant("((bba{ss}))", ((True, False, {}),)))
                return GLib.SOURCE_REMOVE
            GLib.timeout_add(150, late_reply)
        else:
            invocation.return_value(GLib.Variant("((bba{ss}))", (
                (scenario not in ("deny", "challenge"), scenario == "challenge", {}),
            )))

    registration = connection.register_object(
        PATH, Gio.DBusNodeInfo.new_for_xml(XML).interfaces[0], fixture_call, None, None,
    )
    auth_registration = connection.register_object(
        AUTH_PATH, Gio.DBusNodeInfo.new_for_xml(AUTH_XML).interfaces[0], authorize, None, None,
    )
    for name in (NAME, AUTHORITY):
        result = connection.call_sync(
            "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
            "RequestName", GLib.Variant("(su)", (name, 0)), None,
            Gio.DBusCallFlags.NONE, 1000, None,
        )
        assert result.unpack()[0] == 1
    GLibUnix.signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, lambda: (loop.quit(), False)[1])
    try:
        loop.run()
    finally:
        release.set()
        admission.close()
        workers.shutdown(wait=True)
        connection.unregister_object(registration)
        connection.unregister_object(auth_registration)
        temporary.cleanup()


def connect():
    return Gio.DBusConnection.new_for_address_sync(
        os.environ["DBUS_SESSION_BUS_ADDRESS"],
        Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
        None, None,
    )


def call(connection, method, parameters=None):
    reply = connection.call_sync(
        NAME, PATH, NAME, method, parameters, None,
        Gio.DBusCallFlags.NO_AUTO_START, 2500, None,
    ).unpack()
    return json.loads(reply[0]) if reply else None


def wait_for(predicate):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("fixture condition timed out")


def smoke() -> None:
    fixture = subprocess.Popen([sys.executable, __file__, "--serve"])
    connection = connect()
    peers = []
    try:
        def ready():
            try:
                return call(connection, "Stats") is not None
            except GLib.Error:
                assert fixture.poll() is None, "fixture exited before registration"
                return False
        wait_for(ready)

        def configure(value):
            call(connection, "Configure", GLib.Variant("(s)", (value,)))

        def preview(request_id, args=ARGS, peer=None):
            return call(peer or connection, "PreviewLogo", GLib.Variant("(ss)", (request_id, args)))

        for scenario, expected in (("deny", "not-authorized"), ("challenge", "not-authorized"),
                                   ("authority-error", "authorization-unavailable"),
                                   ("timeout", "authorization-unavailable"),
                                   ("machine-mismatch", "machine-mismatch"), ("closed-gate", "preflight-blocked")):
            configure(scenario)
            assert preview(scenario) == {"ok": False, "error": expected}
            assert call(connection, "Stats")["executions"] == []
        configure("allow")
        before_auth = len(call(connection, "Stats")["subjects"])
        assert preview("spoof", '{"state":"off","uid":0}')["error"] == "unexpected-argument"
        assert len(call(connection, "Stats")["subjects"]) == before_auth

        result = preview("once")
        assert result["ok"] and result["uid"] == os.getuid(), (result, os.getuid(), call(connection, "Stats"))
        assert result["sender"] == connection.get_unique_name() and result["duration_seconds"] == 5
        assert preview("once")["error"] == "duplicate-request"
        assert len(call(connection, "Stats")["executions"]) == 1

        configure("hold")
        held = []
        worker = threading.Thread(target=lambda: held.append(preview("held")))
        worker.start()
        try:
            wait_for(lambda: len(call(connection, "Stats")["executions"]) == 2)
            assert preview("other")["error"] == "busy"
            assert preview("held")["error"] == "duplicate-request"
        finally:
            configure("allow")
            worker.join(3)
        assert not worker.is_alive() and held[0]["ok"]
        assert len(call(connection, "Stats")["executions"]) == 2

        peer = connect()
        peers.append(peer)
        result = preview("once", peer=peer)
        assert result["ok"] and result["sender"] == peer.get_unique_name()
        assert len(call(connection, "Stats")["executions"]) == 3

        configure("disconnect-in-auth")
        disappearing = connect()
        peers.append(disappearing)
        before_auth = len(call(connection, "Stats")["subjects"])
        client_errors = []
        def disconnecting_call():
            try:
                preview("gone", peer=disappearing)
            except GLib.Error as error:
                client_errors.append(error)
        worker = threading.Thread(target=disconnecting_call)
        worker.start()
        wait_for(lambda: len(call(connection, "Stats")["subjects"]) > before_auth)
        disappearing.close_sync(None)
        worker.join(2)
        assert not worker.is_alive() and client_errors
        wait_for(lambda: any(row["request_id"] == "gone" for row in call(connection, "Stats")["results"]))
        stats = call(connection, "Stats")
        assert next(row for row in stats["results"] if row["request_id"] == "gone")["error"] == "sender-unavailable"
        assert len(stats["executions"]) == 3
        for subject in stats["subjects"]:
            assert subject["kind"] == "system-bus-name"
            assert set(subject["fields"]) == {"name"}
            assert subject["fields"]["name"] in {connection.get_unique_name(), peer.get_unique_name(), disappearing.get_unique_name()}
            assert subject["action"] == POLKIT_ACTION and subject["flags"] == 1
            assert subject["details"] == {}
        print(json.dumps({"status": "PASS", "hardware_writes": False,
                          "fake_executor_calls": 3, "real_bus_sender_identity": True,
                          "denial_timeout_disconnect_busy_duplicate": "PASS"}))
    finally:
        fixture.terminate()
        try:
            fixture.wait(timeout=5)
        except subprocess.TimeoutExpired:
            fixture.kill()
            fixture.wait(timeout=2)
        for peer in [connection, *peers]:
            if not peer.is_closed():
                peer.close_sync(None)


if __name__ == "__main__":
    serve() if "--serve" in sys.argv else smoke()
