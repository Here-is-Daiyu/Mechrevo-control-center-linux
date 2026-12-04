from __future__ import annotations

import json
import unittest
from typing import Any

from gi.repository import GLib

from mechrevo_cc_gui.dbus_adapter import DbusReadonlyAdapter


class _Reply:
    def __init__(self, payload: Any) -> None:
        self._payload = payload

    def unpack(self) -> tuple[str]:
        return (json.dumps(self._payload),)


class _Proxy:
    def __init__(self, responses: dict[str, Any]) -> None:
        self.responses = responses
        self.calls: list[tuple[str, Any]] = []

    def call_sync(
        self,
        method: str,
        parameters: GLib.Variant | None,
        _flags: object,
        _timeout_msec: int,
        _cancellable: object,
    ) -> _Reply:
        self.calls.append((method, parameters.unpack() if parameters else None))
        response = self.responses[method]
        if isinstance(response, Exception):
            raise response
        return _Reply(response)


class _Fallback:
    def __init__(self) -> None:
        self.calls = 0

    def get_status(self) -> dict[str, Any]:
        self.calls += 1
        return {"machine": {"exact_match": False}}


class DbusReadonlyAdapterTests(unittest.TestCase):
    def test_calls_all_three_read_only_methods(self) -> None:
        fallback = _Fallback()
        proxy = _Proxy({
            "Status": {"read_only": True, "machine": {"exact_match": True}},
            "Plan": {"ok": True, "read_only": True, "method": "Plan"},
            "Preflight": {
                "ok": True, "read_only": True, "method": "Preflight"
            },
        })
        adapter = DbusReadonlyAdapter(fallback, proxy=proxy)

        status = adapter.get_status()
        plan = adapter.plan("set-mux", {"target": "hybrid"})
        preflight = adapter.preflight("set-mux", {"target": "hybrid"})

        self.assertTrue(status["dbus"]["available"])
        self.assertFalse(status["dbus"]["fallback"])
        self.assertEqual(status["status_source"], "dbus")
        self.assertEqual(plan["method"], "Plan")
        self.assertEqual(preflight["method"], "Preflight")
        self.assertEqual(proxy.calls, [
            ("Status", None),
            ("Plan", ("set-mux", '{"target": "hybrid"}')),
            ("Preflight", ("set-mux", '{"target": "hybrid"}')),
        ])
        self.assertEqual(fallback.calls, 0)

    def test_status_falls_back_when_service_is_unavailable(self) -> None:
        fallback = _Fallback()
        adapter = DbusReadonlyAdapter(
            fallback, proxy=_Proxy({"Status": RuntimeError("offline")})
        )

        status = adapter.get_status()

        self.assertEqual(fallback.calls, 1)
        self.assertFalse(status["dbus"]["available"])
        self.assertTrue(status["dbus"]["fallback"])
        self.assertTrue(status["read_only"])
        self.assertEqual(status["status_source"], "local-readonly-recovery")
        self.assertIn("offline", status["dbus"]["reason"])

    def test_plan_failure_does_not_use_direct_fallback(self) -> None:
        fallback = _Fallback()
        adapter = DbusReadonlyAdapter(
            fallback, proxy=_Proxy({"Plan": RuntimeError("offline")})
        )

        result = adapter.plan("set-mux", {"target": "hybrid"})

        self.assertEqual(fallback.calls, 0)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "dbus-unavailable")

    def test_rejects_payload_without_explicit_read_only_marker(self) -> None:
        fallback = _Fallback()
        adapter = DbusReadonlyAdapter(
            fallback, proxy=_Proxy({"Status": {"machine": {}}})
        )

        status = adapter.get_status()

        self.assertEqual(fallback.calls, 1)
        self.assertFalse(status["dbus"]["available"])
        self.assertIn("invalid read-only payload", status["dbus"]["reason"])


if __name__ == "__main__":
    unittest.main()
