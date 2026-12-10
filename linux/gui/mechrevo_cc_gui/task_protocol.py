"""Common request identity, query and terminal-state handling."""
import copy
import json

from mechrevo_cc.task_validation import REQUEST_ID, require_sender, _object, _invalid_constant


REFUSALS = frozenset({"invalid-request-id", "unsupported-operation", "invalid-argument", "invalid-json",
    "unexpected-argument", "missing-argument", "unavailable", "busy", "history-full", "start-failed"})

class TaskCallError(RuntimeError):
    def __init__(self, message, *, outcome_unknown=True):
        super().__init__(message)
        self.outcome_unknown = outcome_unknown

class TaskReplyContract:
    """Subclasses supply request_type, _status and _record for their operation family."""

    def __init__(self):
        self.request = None
        self.request_id = None
        self.sender = None
        self.record = None
        self.pending = False
        self.recovery_unconfirmed = False

    @property
    def can_reconnect(self):
        return not self.pending and not self.recovery_unconfirmed

    def begin(self, sender, request_id, operation, raw):
        if not self.can_reconnect:
            raise TaskCallError("上一请求尚未结束或恢复未确认", outcome_unknown=False)
        if not isinstance(request_id, str) or not REQUEST_ID.fullmatch(request_id):
            raise TaskCallError("请求标识无效", outcome_unknown=False)
        require_sender(sender)
        request = self.request_type.parse(operation, raw)
        self.request, self.request_id, self.sender = request, request_id, sender
        self.record = None
        self.pending = True

    def check_query(self, method, arguments):
        if method not in ("Get", "Find", "Cancel"):
            return
        expected = self.request_id if method == "Find" else (self.record or {}).get("operation_id")
        if expected is None or arguments != (expected,):
            raise TaskCallError("只能查询或取消当前连接的已知请求", outcome_unknown=self.pending)

    def consume(self, method, encoded):
        if not isinstance(encoded, str) or len(encoded.encode("utf-8")) > 262144:
            raise ValueError("任务响应超过大小限制")
        payload = json.loads(encoded, object_pairs_hook=_object, parse_constant=_invalid_constant)
        if not isinstance(payload, dict) or type(payload.get("ok")) is not bool:
            raise ValueError("任务服务返回无效结果")
        if payload["ok"] is False:
            error = payload.get("error")
            if not isinstance(error, dict) or not all(isinstance(error.get(key), str) for key in ("code", "message")):
                raise ValueError("任务服务返回无效错误")
            # On the same pinned owner and sender, Find follows Start in bus
            # order. The broker never evicts accepted IDs in that lifetime.
            not_accepted = (method == "Start" and error["code"] in REFUSALS) or (
                method == "Find" and self.pending and self.record is None and error["code"] == "not-found")
            payload["request_not_accepted"] = bool(not_accepted)
            if not_accepted:
                self.pending = False
            return payload
        result = payload.get("result")
        if method == "Status":
            self._status(result)
        else:
            self._record(result)
            self.record = copy.deepcopy(result)
            if result["phase"] == "finished":
                self.pending = False
                self.recovery_unconfirmed = result["recovery_unconfirmed"]
        return payload
