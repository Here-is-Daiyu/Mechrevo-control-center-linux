"""Validate committed-settings receipts on the same pinned owner and sender."""
import json
import re
from mechrevo_cc.daily_controls import DailyRequest, OPERATIONS, target_matches
from mechrevo_cc.logo_preview import REQUEST_ID, require_sender
from mechrevo_cc.daily_tasks import PHASES
from .preview_protocol import PreviewCallError, PreviewReplyContract


class DailyReplyContract(PreviewReplyContract):
    def begin(self, sender, request_id, operation, raw):
        if not self.can_reconnect:
            raise PreviewCallError("上一设置结果尚未确认", outcome_unknown=False)
        if not isinstance(request_id, str) or not REQUEST_ID.fullmatch(request_id):
            raise PreviewCallError("请求标识无效", outcome_unknown=False)
        require_sender(sender)
        request = DailyRequest.parse(operation, raw)
        self.request, self.request_id, self.sender = request, request_id, sender
        self.record = None
        self.pending = True

    @staticmethod
    def _status(result):
        if (not isinstance(result, dict) or any(type(result.get(key)) is not bool for key in ("enabled", "busy")) or
                result.get("lifecycle") != "commit-until-next-change"):
            raise ValueError("日常控制状态不完整")
        operations = result.get("operations")
        if (not isinstance(operations, list) or any(not isinstance(op, str) or op not in OPERATIONS for op in operations) or
                len(operations) != len(set(operations)) or
                (result.get("blocker") is not None and not isinstance(result["blocker"], str)) or
                (result["enabled"] and result.get("blocker") is not None) or
                (result["enabled"] and not result["busy"] and not isinstance(result.get("current"), dict))):
            raise ValueError("日常控制状态矛盾")

    def _record(self, record):
        if self.request is None or not isinstance(record, dict):
            raise ValueError("没有对应的设置请求")
        if (record.get("sender") != self.sender or record.get("request_id") != self.request_id or
                record.get("operation") != self.request.operation or
                DailyRequest.parse(record.get("operation"), json.dumps(record.get("arguments"))) != self.request):
            raise ValueError("设置结果与本连接的请求或目标不符")
        identifier, phase = record.get("operation_id"), record.get("phase")
        if (not isinstance(identifier, str) or not re.fullmatch(r"[0-9a-f]{32}", identifier) or phase not in PHASES or
                type(record.get("generation")) is not int or record["generation"] < 0 or
                any(type(record.get(key)) is not bool for key in (
                    "committed", "apply_attempted", "target_confirmed", "recovery_unconfirmed", "operation_succeeded")) or
                (record.get("uid") is not None and (type(record["uid"]) is not int or record["uid"] < 0)) or
                (record.get("error") is not None and not isinstance(record["error"], str))):
            raise ValueError("设置结果字段无效")
        if self.record is not None:
            if (identifier != self.record["operation_id"] or record["generation"] < self.record["generation"] or
                    PHASES.index(phase) < PHASES.index(self.record["phase"]) or
                    any(self.record[key] and not record[key] for key in ("committed", "apply_attempted", "target_confirmed")) or
                    (self.record.get("uid") is not None and record.get("uid") != self.record["uid"]) or
                    ("before" in self.record and record.get("before") != self.record["before"]) or
                    (self.record["phase"] == "finished" and record != self.record)):
                raise ValueError("设置身份、进度或确认结果发生回退")
        if record["committed"] and (not record["apply_attempted"] or type(record.get("uid")) is not int or
                                     not isinstance(record.get("before"), dict)):
            raise ValueError("提交结果缺少授权或事务证据")
        if record["target_confirmed"] and (not record["committed"] or
                not isinstance(record.get("current"), dict) or not target_matches(self.request, record["current"])):
            raise ValueError("目标状态缺少一致的硬件回读")
        if record["operation_succeeded"] != record["committed"]:
            raise ValueError("提交结果不一致")
        if "ppd_sync" in record:
            sync = record["ppd_sync"]
            expected = {"office": "power-saver", "balanced": "balanced", "turbo": "performance"}
            if (self.request.operation != "fixed-mode" or not record["committed"] or
                    not isinstance(sync, dict) or sync.get("state") not in ("confirmed", "failed", "mode-changed") or
                    sync.get("target_profile") != expected[self.request.arguments["mode"]] or
                    (sync.get("active_profile") is not None and not isinstance(sync["active_profile"], str)) or
                    (sync.get("error") is not None and not isinstance(sync["error"], str)) or
                    (sync["state"] == "confirmed" and (sync.get("error") is not None or
                                                       sync.get("active_profile") != sync["target_profile"]))):
                raise ValueError("系统电源方案同步结果无效")
        if phase == "finished" and record["committed"] and self.request.operation == "fixed-mode" and "ppd_sync" not in record:
            raise ValueError("模式结果缺少系统电源方案同步状态")
        if phase == "finished" and record.get("outcome") not in ("committed", "not-committed", "unknown", "not-started"):
            raise ValueError("设置终态缺少结果")
        if phase == "finished":
            if record["committed"] and record.get("outcome") != "committed":
                raise ValueError("已提交结果与终态矛盾")
            if not record["committed"] and record["recovery_unconfirmed"] and record.get("outcome") != "unknown":
                raise ValueError("未知结果不能声明已确认")
            if not record["committed"] and record.get("outcome") == "committed":
                raise ValueError("终态缺少提交证据")
        if phase in ("authorizing", "preflight") and (record["committed"] or record["apply_attempted"]):
            raise ValueError("授权或检查阶段不能声明已执行")
