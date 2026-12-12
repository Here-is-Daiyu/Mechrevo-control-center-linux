from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "userspace"))

from mechrevo_cc import service as service_module  # noqa: E402
from mechrevo_cc.service import ReadonlyDbusService  # noqa: E402


class _Contract:
    def status(self) -> dict[str, Any]:
        return {"read_only": True}

    def unavailable_status(self, code: str, message: str) -> dict[str, Any]:
        return {"status_error": {"code": code, "message": message}}

    def dispatch_json(self, *_arguments: object) -> str:
        return "{}"


class _BrokenPlanContract(_Contract):
    def dispatch_json(self, *_arguments: object) -> str:
        raise TypeError("plan fixture failed")


class _BrokenCache:
    def get_status(self) -> dict[str, Any]:
        raise OSError("status fixture failed")


class _Connection:
    def __init__(self, events: list[str]) -> None:
        self.events = events
        self.registration_id = 41
        self.unregister_errors: list[BaseException] = []

    def register_object(self, *_arguments: object) -> int:
        self.events.append("dbus-register")
        return self.registration_id

    def unregister_object(self, registration_id: int) -> bool:
        self.events.append(f"dbus-unregister:{registration_id}")
        if self.unregister_errors:
            raise self.unregister_errors.pop(0)
        return True


class _Component:
    def __init__(
        self,
        name: str,
        events: list[str],
        *,
        start_results: list[bool | BaseException] | None = None,
    ) -> None:
        self.name = name
        self.events = events
        self.start_results = list(start_results or [True])
        self.stop_errors: list[BaseException] = []

    def start(self) -> bool:
        self.events.append(f"{self.name}-start")
        result = self.start_results.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result

    def stop(self) -> None:
        self.events.append(f"{self.name}-stop")
        if self.stop_errors:
            raise self.stop_errors.pop(0)


class _Loop:
    def __init__(self, events: list[str]) -> None:
        self.events = events

    def run(self) -> None:
        self.events.append("loop-run")

    def quit(self) -> None:
        self.events.append("loop-quit")


class _RunService:
    def __init__(
        self, events: list[str], *, register_error: Exception | None = None
    ) -> None:
        self.events = events
        self.register_error = register_error

    def register(self, _connection: object) -> None:
        self.events.append("service-register")
        if self.register_error is not None:
            raise self.register_error

    def unregister(self, _connection: object) -> None:
        self.events.append("service-unregister")


class _Parameters:
    def __init__(self, value: tuple[object, ...]) -> None:
        self.value = value

    def unpack(self) -> tuple[object, ...]:
        return self.value


class _Invocation:
    def __init__(self) -> None:
        self.replies: list[object] = []

    def return_value(self, value: object) -> None:
        self.replies.append(value)


class ServiceLifecycleTests(unittest.TestCase):
    def test_display_inventory_expires_while_live_status_is_collected_each_time(self):
        service = ReadonlyDbusService()
        with (patch.object(service_module, "time") as clock,
              patch.object(service_module, "read_dmi_identity") as dmi,
              patch.object(service_module, "legacy_sync_processes", side_effect=[[], [{"pid": 5}]]) as scan,
              patch.object(service_module, "collect_status") as collect):
            for instant in (1, 2, 31):
                clock.monotonic.return_value = instant
                service._collect_status()
            self.assertEqual(collect.call_count, 3)
            self.assertEqual(dmi.call_count, 2)
            self.assertEqual(scan.call_count, 2)
            self.assertEqual([call.kwargs["legacy_conflicts"] for call in collect.call_args_list],
                             [[], [], [{"pid": 5}]])

    def service(
        self,
        events: list[str],
        *,
        profile_results: list[bool | BaseException] | None = None,
        cache_results: list[bool | BaseException] | None = None,
    ) -> tuple[ReadonlyDbusService, _Component, _Component]:
        profile = _Component(
            "profile", events, start_results=profile_results
        )
        cache = _Component("cache", events, start_results=cache_results)
        service = ReadonlyDbusService(
            _Contract(), profile_sync=profile  # type: ignore[arg-type]
        )
        service.status_cache = cache  # type: ignore[assignment]
        return service, profile, cache

    def test_register_and_unregister_own_one_ordered_lifecycle(self) -> None:
        events: list[str] = []
        connection = _Connection(events)
        service, _profile, _cache = self.service(events)

        service.register(connection)  # type: ignore[arg-type]
        with self.assertRaisesRegex(RuntimeError, "already registered"):
            service.register(connection)  # type: ignore[arg-type]
        service.unregister(connection)  # type: ignore[arg-type]
        service.unregister(connection)  # type: ignore[arg-type]

        self.assertEqual(events, [
            "dbus-register",
            "profile-start",
            "cache-start",
            "dbus-unregister:41",
            "cache-stop",
            "profile-stop",
        ])

    def test_cache_start_refusal_rolls_back_only_started_resources(self) -> None:
        events: list[str] = []
        connection = _Connection(events)
        service, _profile, _cache = self.service(
            events,
            profile_results=[True, True],
            cache_results=[False, True],
        )

        with self.assertRaisesRegex(RuntimeError, "failed to start Status cache"):
            service.register(connection)  # type: ignore[arg-type]

        self.assertEqual(events, [
            "dbus-register",
            "profile-start",
            "cache-start",
            "dbus-unregister:41",
            "profile-stop",
        ])

        service.register(connection)  # type: ignore[arg-type]
        service.unregister(connection)  # type: ignore[arg-type]
        self.assertEqual(events[-6:], [
            "dbus-register",
            "profile-start",
            "cache-start",
            "dbus-unregister:41",
            "cache-stop",
            "profile-stop",
        ])

    def test_profile_start_failure_never_starts_or_stops_cache(self) -> None:
        events: list[str] = []
        connection = _Connection(events)
        service, _profile, _cache = self.service(
            events,
            profile_results=[OSError("profile fixture failed")],
        )

        with self.assertRaisesRegex(OSError, "profile fixture failed"):
            service.register(connection)  # type: ignore[arg-type]

        self.assertEqual(events, [
            "dbus-register",
            "profile-start",
            "dbus-unregister:41",
        ])

    def test_startup_cleanup_failures_do_not_replace_primary_error(self) -> None:
        events: list[str] = []
        connection = _Connection(events)
        service, profile, _cache = self.service(
            events,
            cache_results=[False],
        )
        connection.unregister_errors.append(OSError("unregister fixture failed"))
        profile.stop_errors.append(OSError("profile stop fixture failed"))

        with self.assertRaisesRegex(
            RuntimeError, "failed to start Status cache"
        ) as captured:
            service.register(connection)  # type: ignore[arg-type]

        notes = getattr(captured.exception, "__notes__", [])
        self.assertEqual(len(notes), 2)
        self.assertIn("D-Bus object removal", notes[0])
        self.assertIn("profile synchronizer stop", notes[1])
        service.unregister(connection)  # type: ignore[arg-type]
        self.assertEqual(events[-2:], ["dbus-unregister:41", "profile-stop"])

    def test_run_propagates_registration_callback_failure(self) -> None:
        events: list[str] = []
        loop = _Loop(events)
        service = _RunService(
            events, register_error=OSError("register fixture failed")
        )
        connection = object()

        def own_name(
            _bus_type: object,
            name: str,
            _flags: object,
            acquired: object,
            _name_acquired: object,
            _name_lost: object,
        ) -> int:
            acquired(connection, name)  # type: ignore[operator]
            return 71

        with (
            patch.object(service_module.GLib, "MainLoop", return_value=loop),
            patch.object(service_module, "ReadonlyDbusService", return_value=service),
            patch.object(service_module.Gio, "bus_own_name", side_effect=own_name),
            patch.object(
                service_module.Gio,
                "bus_unown_name",
                side_effect=lambda owner: events.append(f"bus-unown:{owner}"),
            ),
        ):
            with self.assertRaisesRegex(
                RuntimeError, "service failed to start"
            ) as captured:
                service_module.run(service_module.Gio.BusType.SESSION)

        self.assertIsInstance(captured.exception.__cause__, OSError)
        self.assertEqual(events, [
            "service-register",
            "loop-quit",
            "loop-run",
            "service-unregister",
            "bus-unown:71",
        ])

    def test_run_propagates_bus_name_acquisition_failure(self) -> None:
        events: list[str] = []
        loop = _Loop(events)
        service = _RunService(events)

        def own_name(
            _bus_type: object,
            name: str,
            _flags: object,
            _acquired: object,
            _name_acquired: object,
            name_lost: object,
        ) -> int:
            name_lost(None, name)  # type: ignore[operator]
            return 72

        with (
            patch.object(service_module.GLib, "MainLoop", return_value=loop),
            patch.object(service_module, "ReadonlyDbusService", return_value=service),
            patch.object(service_module.Gio, "bus_own_name", side_effect=own_name),
            patch.object(
                service_module.Gio,
                "bus_unown_name",
                side_effect=lambda owner: events.append(f"bus-unown:{owner}"),
            ),
        ):
            with self.assertRaisesRegex(
                RuntimeError, "service lost its bus name"
            ) as captured:
                service_module.run(service_module.Gio.BusType.SESSION)

        self.assertIsInstance(captured.exception.__cause__, RuntimeError)
        self.assertEqual(events, ["loop-quit", "loop-run", "bus-unown:72"])

    def test_status_callback_returns_one_terminal_internal_error(self) -> None:
        events: list[str] = []
        service, _profile, _cache = self.service(events)
        service.status_cache = _BrokenCache()  # type: ignore[assignment]
        invocation = _Invocation()

        service._on_method_call(
            None, "sender", "path", "interface", "Status",
            _Parameters(()), invocation,  # type: ignore[arg-type]
        )

        self.assertEqual(len(invocation.replies), 1)
        payload = json.loads(invocation.replies[0].unpack()[0])  # type: ignore[union-attr]
        self.assertTrue(payload["read_only"])
        self.assertEqual(
            payload["status_error"]["code"], "service-internal-error"
        )

    def test_plan_callback_returns_one_terminal_internal_error(self) -> None:
        events: list[str] = []
        service, _profile, _cache = self.service(events)
        service.contract = _BrokenPlanContract()  # type: ignore[assignment]
        invocation = _Invocation()

        service._on_method_call(
            None, "sender", "path", "interface", "Plan",
            _Parameters(("set-mux", "{}")), invocation,  # type: ignore[arg-type]
        )

        self.assertEqual(len(invocation.replies), 1)
        payload = json.loads(invocation.replies[0].unpack()[0])  # type: ignore[union-attr]
        self.assertFalse(payload["ok"])
        self.assertTrue(payload["read_only"])
        self.assertEqual(payload["method"], "Plan")
        self.assertEqual(payload["operation"], "set-mux")
        self.assertEqual(payload["error"]["code"], "service-internal-error")


if __name__ == "__main__":
    unittest.main()
