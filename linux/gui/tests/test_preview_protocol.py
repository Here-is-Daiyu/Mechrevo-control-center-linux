import json
import unittest
from unittest.mock import Mock, patch
from gi.repository import Gio
from mechrevo_cc_gui.preview_protocol import PreviewCallError, PreviewReplyContract
from mechrevo_cc_gui.preview_client import PreviewClient


def record(**updates):
    result = dict(operation_id="a" * 32, request_id="request-1", sender=":1.20", uid=1000,
                  operation="win-lock", arguments={"enabled": True}, phase="active", duration_seconds=5,
                  generation=4, operation_succeeded=False, target_confirmed=True,
                  rollback_confirmed=False, apply_attempted=False, recovery_unconfirmed=True,
                  termination=None, error=None, before={"win_key_locked": False}, target={"win_key_locked": True})
    result.update(updates)
    return result

def finished(**updates):
    value = record(phase="finished", generation=6, operation_succeeded=True, rollback_confirmed=True,
                   apply_attempted=True, recovery_unconfirmed=False, termination="deadline",
                   lease_state="idle", restored={"win_key_locked": False})
    value.update(updates)
    return value

def reply(value): return json.dumps({"ok": True, "result": value})
def error(code): return json.dumps({"ok": False, "error": {"code": code, "message": code}})

class PreviewProtocolTests(unittest.TestCase):
    def contract(self):
        value = PreviewReplyContract()
        value.begin(":1.20", "request-1", "win-lock", '{"enabled":true}')
        return value

    def test_confirmed_result_releases_pending_and_preserves_receipt(self):
        contract = self.contract()
        contract.consume("Start", reply(record()))
        result = contract.consume("Get", reply(finished()))
        self.assertTrue(contract.can_reconnect)
        self.assertFalse(contract.pending)
        result["result"]["restored"]["win_key_locked"] = True
        self.assertEqual(contract.record["restored"], {"win_key_locked": False})

    def test_reply_must_match_sender_request_target_and_operation(self):
        for change in ({"sender": ":1.99"}, {"request_id": "another"}, {"operation": "fn-mode"},
                       {"arguments": {"enabled": False}}, {"arguments": {"enabled": 1}}):
            with self.subTest(change=change):
                contract = self.contract()
                with self.assertRaises(ValueError): contract.consume("Start", reply(finished(**change)))
                self.assertTrue(contract.pending)
                self.assertFalse(contract.can_reconnect)

    def test_incomplete_or_contradictory_terminal_never_claims_recovery(self):
        cases = [{"rollback_confirmed": "yes"}, {"lease_state": "recovering"}, {"restored": None},
                 {"target": None}, {"duration_seconds": True}, {"duration_seconds": 50},
                 {"target_confirmed": False}, {"apply_attempted": False}, {"uid": None},
                 {"rollback_confirmed": False}, {"termination": None}, {"generation": -1}]
        for changes in cases:
            with self.subTest(changes=changes):
                contract = self.contract()
                with self.assertRaises(ValueError): contract.consume("Get", reply(finished(**changes)))
                self.assertTrue(contract.pending)
        contract = self.contract()
        incomplete = finished()
        del incomplete["recovery_unconfirmed"]
        with self.assertRaises(ValueError): contract.consume("Get", reply(incomplete))

    def test_cancel_and_failed_recovery_are_distinct(self):
        contract = self.contract()
        contract.consume("Get", reply(finished(operation_succeeded=False, termination="cancelled")))
        self.assertTrue(contract.can_reconnect)
        contract = self.contract()
        contract.consume("Get", reply(finished(operation_succeeded=False, rollback_confirmed=False,
            recovery_unconfirmed=True, lease_state="unknown", restored=None, termination="operation-error")))
        self.assertFalse(contract.pending)
        self.assertFalse(contract.can_reconnect)
        with self.assertRaises(PreviewCallError):
            contract.begin(":1.20", "new-request", "win-lock", '{"enabled":false}')

    def test_out_of_order_or_different_operation_id_cannot_replace_progress(self):
        for changes in ({"operation_id": "b" * 32}, {"generation": 1}, {"phase": "preflight"},
                        {"target_confirmed": False}, {"uid": 1001}, {"before": {"win_key_locked": True}}):
            contract = self.contract()
            contract.consume("Get", reply(record()))
            with self.assertRaises(ValueError): contract.consume("Get", reply(record(**changes)))
            self.assertEqual(contract.record, record())
        contract.consume("Get", reply(finished()))
        with self.assertRaises(ValueError): contract.consume("Get", reply(finished(generation=7)))

    def test_lost_rejection_can_be_resolved_by_same_owner_find(self):
        contract = self.contract()
        result = contract.consume("Find", error("not-found"))
        self.assertTrue(result["request_not_accepted"])
        self.assertFalse(contract.pending)
        self.assertTrue(contract.can_reconnect)
        contract = self.contract()
        contract.consume("Start", reply(record()))
        result = contract.consume("Find", error("not-found"))
        self.assertFalse(result["request_not_accepted"])
        self.assertTrue(contract.pending)

    def test_uncertain_start_error_keeps_pending_but_known_refusal_does_not(self):
        for code in ("service-error", "duplicate-request", "new-unknown-error"):
            contract = self.contract()
            self.assertFalse(contract.consume("Start", error(code))["request_not_accepted"])
            self.assertTrue(contract.pending)
        for code in ("busy", "unavailable", "invalid-argument", "history-full"):
            contract = self.contract()
            self.assertTrue(contract.consume("Start", error(code))["request_not_accepted"])
            self.assertFalse(contract.pending)

    def test_status_requires_complete_boolean_and_finite_operation_contract(self):
        contract = PreviewReplyContract()
        status = dict(available=True, enabled=True, busy=False, blocker=None, duration_seconds=5,
                      history_full=False, operations=["win-lock"])
        self.assertTrue(contract.consume("Status", reply(status))["ok"])
        for changes in ({"enabled": 1}, {"blocker": "blocked"}, {"operations": ["raw-write"]},
                        {"operations": ["win-lock", "win-lock"]}, {"duration_seconds": 10}, {"history_full": True}):
            with self.assertRaises(ValueError): contract.consume("Status", reply({**status, **changes}))
        for raw in ('{"ok":true,"ok":false}', '{"ok":false,"error":{}}', '{"ok":NaN}'):
            with self.assertRaises(ValueError): contract.consume("Status", raw)

class PreviewClientTests(unittest.TestCase):
    def test_bus_routing_refusal_is_distinct_from_lost_reply(self):
        for name, uncertain in (("ServiceUnknown", False), ("NameHasNoOwner", False), ("NoReply", True)):
            client = PreviewClient()
            connection = Mock()
            connection.get_unique_name.return_value = ":1.20"
            connection.call_sync.side_effect = Gio.DBusError.new_for_dbus_error(
                "org.freedesktop.DBus.Error." + name, "fixture")
            client.connection, client.owner = connection, ":1.30"
            with self.assertRaises(PreviewCallError) as failure:
                client.call("Start", "request-1", "win-lock", '{"enabled":true}')
            self.assertEqual(failure.exception.outcome_unknown, uncertain)
            self.assertEqual(client.contract.pending, uncertain)

    def test_connection_failure_before_start_is_known_not_submitted(self):
        client = PreviewClient()
        with patch.object(client, "_connection", side_effect=RuntimeError("no owner")):
            with self.assertRaises(PreviewCallError) as failure:
                client.call("Start", "request-1", "win-lock", '{"enabled":true}')
        self.assertFalse(failure.exception.outcome_unknown)
        self.assertFalse(client.contract.pending)

    def test_transport_or_bad_reply_keeps_request_and_reconnect_never_replays(self):
        for response in (None, reply(finished(sender=":1.99"))):
            client = PreviewClient()
            connection = Mock()
            connection.get_unique_name.return_value = ":1.20"
            connection.is_closed.return_value = False
            client.connection, client.owner = connection, ":1.30"
            if response is None:
                connection.call_sync.side_effect = TimeoutError("lost reply")
            else:
                connection.call_sync.return_value.unpack.return_value = (response,)
            with self.assertRaises(PreviewCallError) as failure:
                client.call("Start", "request-1", "win-lock", '{"enabled":true}')
            self.assertTrue(failure.exception.outcome_unknown)
            with self.assertRaises(PreviewCallError): client.reconnect()
            with self.assertRaises(PreviewCallError):
                client.call("Start", "request-2", "win-lock", '{"enabled":false}')
            self.assertEqual(connection.call_sync.call_count, 1)
            connection.close_sync.assert_not_called()
            self.assertEqual(connection.call_sync.call_args.args[0], ":1.30")

    def test_unknown_ids_are_not_queried(self):
        client = PreviewClient()
        with patch.object(client, "_connection") as connect:
            for method in ("Get", "Find", "Cancel"):
                with self.assertRaises(PreviewCallError): client.call(method, "unrelated")
            connect.assert_not_called()

    def test_explicit_idle_reconnect_closes_old_sender_and_does_no_start(self):
        client = PreviewClient()
        old = Mock()
        old.is_closed.return_value = False
        client.connection, client.owner = old, ":1.30"
        with patch.object(client, "_connection", return_value=Mock()) as connect:
            client.reconnect()
        old.close_sync.assert_called_once_with(None)
        old.call_sync.assert_not_called()
        connect.assert_called_once_with()
        self.assertFalse(client.contract.pending)
