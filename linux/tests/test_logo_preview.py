from __future__ import annotations

import json
import sys
import threading
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "userspace"))

from mechrevo_cc.hardware_lease import LeaseCoordinator
from mechrevo_cc.logo_preview import (
    POLKIT_ACTION, LogoPreviewAdmission, LogoPreviewRequest, PreviewError,
)
from mechrevo_cc.service import INTROSPECTION_XML


SINGLE = {"state": "on", "effect": "single", "brightness": 4, "rgb": [0, 255, 255]}


class Authority:
    def __init__(self) -> None:
        self.denied = False
        self.disconnected = False
        self.calls = 0

    def authorize(self, sender: str, cancel: threading.Event) -> int:
        self.calls += 1
        if self.denied:
            raise PreviewError("not-authorized", "fixture denial")
        return 1000

    def check_sender(self, sender: str, uid: int, cancel: threading.Event) -> None:
        if self.disconnected:
            raise PreviewError("sender-unavailable", "fixture disconnected")


class LogoRequestTests(unittest.TestCase):
    def test_effects_use_existing_wire_encoding(self) -> None:
        single = LogoPreviewRequest.from_json(json.dumps(SINGLE))
        self.assertEqual(single.arguments(), SINGLE)
        self.assertEqual(single.rgb, (0, 255, 255))
        values = {write.offset: write.value for write in single.wire_plan()}
        self.assertEqual([values[addr] for addr in (0x769, 0x76A, 0x76B)], [0, 50, 50])
        self.assertEqual(values[0x7AB], 0x80)
        for color, code in (("white", 1), ("purple", 6), ("cyan", 7)):
            request = LogoPreviewRequest.from_json(json.dumps({
                "state": "on", "effect": "breathing", "brightness": 3, "color": color,
            }))
            values = {write.offset: write.value for write in request.wire_plan()}
            self.assertEqual(values[0x7C5], code)
            self.assertNotIn(0x769, values)
        mix = LogoPreviewRequest.from_json('{"state":"on","effect":"mix","brightness":2}')
        self.assertEqual({w.offset: w.value for w in mix.wire_plan()}[0x767], 0x80)
        off = LogoPreviewRequest.from_json('{"state":"off"}')
        self.assertEqual([w.offset for w in off.wire_plan()], [0x7AB, 0x78C])
        self.assertEqual(off.arguments(), {"state": "off"})

    def test_rejects_raw_identity_timing_and_unused_parameters(self) -> None:
        for field in ("offset", "payload", "uid", "pid", "sender", "duration", "speed", "direction", "save", "color"):
            with self.subTest(field=field), self.assertRaises(PreviewError) as caught:
                LogoPreviewRequest.from_json(json.dumps({**SINGLE, field: 1}))
            self.assertEqual(caught.exception.code, "unexpected-argument")
        for args in (
            {"state": "off", "effect": "off"},
            {"state": "on", "effect": "mix", "brightness": 2, "rgb": [0, 255, 255]},
            {"state": "on", "effect": "single", "brightness": 2},
            {"state": "on", "effect": "breathing", "brightness": 2},
        ):
            with self.subTest(args=args), self.assertRaises(PreviewError):
                LogoPreviewRequest.from_json(json.dumps(args))

    def test_rejects_invalid_or_invisible_values(self) -> None:
        for brightness in (True, 0, -1, 5, 2.0, "2", None):
            with self.subTest(brightness=brightness), self.assertRaises(PreviewError):
                LogoPreviewRequest.from_json(json.dumps({**SINGLE, "brightness": brightness}))
        for rgb in ([0, 0, 0], [1, 5, 2], [False, 255, 255], [-1, 0, 255], [256, 0, 255], [1, 2], "red"):
            with self.subTest(rgb=rgb), self.assertRaises(PreviewError):
                LogoPreviewRequest.from_json(json.dumps({**SINGLE, "rgb": rgb}))
        for color in ("magenta", ["cyan"], 7):
            with self.subTest(color=color), self.assertRaises(PreviewError):
                LogoPreviewRequest.from_json(json.dumps({
                    "state": "on", "effect": "breathing", "brightness": 2, "color": color,
                }))

    def test_rejects_ambiguous_or_unbounded_json(self) -> None:
        for raw in ('[]', 'null', '{', '{"state":"on","state":"off"}', '{"state":NaN}', ' ' * 4097, '[' * 1100):
            with self.subTest(raw=raw[:60]), self.assertRaises(PreviewError):
                LogoPreviewRequest.from_json(raw)

    def test_policy_requires_active_local_admin_without_cached_auth(self) -> None:
        policy = ET.parse(ROOT / "packaging" / f"{POLKIT_ACTION}.policy").getroot()
        actions = policy.findall("action")
        self.assertEqual([action.attrib["id"] for action in actions], [POLKIT_ACTION])
        defaults = actions[0].find("defaults")
        self.assertEqual({element.tag: element.text for element in defaults}, {
            "allow_any": "no", "allow_inactive": "no", "allow_active": "auth_admin",
        })
        self.assertEqual(
            [method.attrib["name"] for method in ET.fromstring(INTROSPECTION_XML).iter("method")],
            ["Status", "Plan", "Preflight"],
        )


class LogoAdmissionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.authority = Authority()
        self.machine = {"exact_match": True}
        self.preflight = {"ready": True, "blockers": []}
        self.executions = []
        self.preflights = []
        self.coordinator = LeaseCoordinator()
        self.contract = self.make_contract()

    def make_contract(self, **overrides):
        def preflight(request):
            self.preflights.append(request.arguments())
            return self.preflight

        values = dict(
            authorizer=self.authority,
            machine_reader=lambda: self.machine,
            preflight=preflight,
            execute=lambda permitted, cancel: self.executions.append(permitted),
            coordinator=self.coordinator,
        )
        values.update(overrides)
        return LogoPreviewAdmission(**values)

    def run_request(self, request_id="preview-1", sender=":1.42", contract=None):
        return (contract or self.contract).run(sender, request_id, json.dumps(SINGLE))

    def assert_refusal(self, code, **kwargs):
        with self.assertRaises(PreviewError) as caught:
            self.run_request(**kwargs)
        self.assertEqual(caught.exception.code, code)

    def test_executes_once_with_authoritative_identity_and_fixed_duration(self) -> None:
        permitted = self.run_request()
        self.assertEqual((permitted.sender, permitted.uid, permitted.duration_seconds), (":1.42", 1000, 5))
        self.assertEqual(self.executions, [permitted])
        self.assertEqual(self.preflights, [SINGLE])
        self.assert_refusal("duplicate-request")
        self.assertEqual(self.authority.calls, 1)
        self.assertEqual(len(self.executions), 1)

    def test_denial_does_not_preflight_execute_or_exhaust_history(self) -> None:
        contract = self.make_contract(max_requests=1)
        self.authority.denied = True
        self.assert_refusal("not-authorized", contract=contract)
        self.assertEqual(self.preflights, [])
        self.assertEqual(self.executions, [])
        self.authority.denied = False
        self.run_request(contract=contract)
        self.assertEqual(len(self.executions), 1)

    def test_rechecks_machine_and_preflight_after_authorization(self) -> None:
        self.machine["exact_match"] = False
        self.assert_refusal("machine-mismatch")
        self.assertEqual(self.preflights, [])
        self.machine["exact_match"] = True
        for value in (
            {"ready": False, "blockers": ["kernel write gate is closed"]},
            {"ready": True, "blockers": ["lease is rollback-pending"]},
            {"ready": 1, "blockers": []},
            {"ready": True},
        ):
            self.preflight = value
            self.assert_refusal("preflight-blocked")
        self.assertEqual(self.executions, [])

    def test_disconnect_after_preflight_prevents_execution(self) -> None:
        def preflight(request):
            self.authority.disconnected = True
            return {"ready": True, "blockers": []}

        self.assert_refusal("sender-unavailable", contract=self.make_contract(preflight=preflight))
        self.assertEqual(self.executions, [])

    def test_cancellation_before_executor_prevents_execution(self) -> None:
        def preflight(request):
            self.coordinator.cancel_active()
            return {"ready": True, "blockers": []}

        self.assert_refusal("cancelled", contract=self.make_contract(preflight=preflight))
        self.assertEqual(self.executions, [])

    def test_busy_requests_are_not_queued_or_consumed(self) -> None:
        entered = threading.Event()
        release = threading.Event()
        errors = []

        def execute(permitted, cancel):
            self.executions.append(permitted)
            entered.set()
            if not release.wait(2):
                raise TimeoutError("fixture release not received")

        contract = self.make_contract(execute=execute)

        def run():
            try:
                self.run_request(contract=contract)
            except Exception as error:
                errors.append(error)

        worker = threading.Thread(target=run)
        worker.start()
        try:
            self.assertTrue(entered.wait(1))
            self.assert_refusal("busy", request_id="preview-2", contract=contract)
            self.assert_refusal("duplicate-request", contract=contract)
            self.assertEqual(self.authority.calls, 1)
        finally:
            release.set()
            worker.join(2)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.run_request(request_id="preview-2", contract=contract)
        self.assertEqual(len(self.executions), 2)

    def test_shared_coordinator_rejects_other_named_transaction(self) -> None:
        self.coordinator.run("set-fixed-mode", lambda cancel: self.assert_refusal("busy"))
        self.assertEqual(self.authority.calls, 0)
        self.assertEqual(self.executions, [])

    def test_bounded_history_never_evicts_replay_protection(self) -> None:
        contract = self.make_contract(max_requests=1)
        self.run_request(contract=contract)
        self.assert_refusal("request-history-full", request_id="preview-2", contract=contract)
        self.assert_refusal("duplicate-request", contract=contract)
        self.assertEqual(len(self.executions), 1)

    def test_executor_failure_blocks_followup_admission(self) -> None:
        def fail(permitted, cancel):
            raise OSError("fixture outcome unavailable")

        contract = self.make_contract(execute=fail)
        with self.assertRaises(OSError):
            self.run_request(contract=contract)
        self.assert_refusal("execution-unconfirmed", request_id="preview-2", contract=contract)

    def test_request_identity_is_bound_to_sender_and_closed_gate_stays_closed(self) -> None:
        self.assert_refusal("invalid-sender", sender="org.example.Client")
        self.assert_refusal("invalid-request-id", request_id="x" * 65)
        self.run_request()
        self.run_request(sender=":1.43")
        self.assertEqual(len(self.executions), 2)
        self.contract.close()
        self.assert_refusal("closed", request_id="preview-2")


if __name__ == "__main__":
    unittest.main()
