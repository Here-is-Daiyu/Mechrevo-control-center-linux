"""Validate preview-specific status and rollback evidence."""
import json
import re

from mechrevo_cc.preview_requests import OPERATIONS, PreviewRequest
from .task_protocol import TaskCallError as PreviewCallError, TaskReplyContract

PHASES = ("authorizing", "preflight", "executing", "applying", "active", "restoring", "finished")
FLAGS = ("operation_succeeded", "target_confirmed", "rollback_confirmed", "apply_attempted", "recovery_unconfirmed")


class PreviewReplyContract(TaskReplyContract):
    request_type = PreviewRequest

    @staticmethod
    def _status(result):
        if not isinstance(result, dict) or any(type(result.get(key)) is not bool for key in (
                "available", "enabled", "busy", "history_full")):
            raise ValueError("预览服务缺少完整可用状态")
        operations = result.get("operations")
        if (type(result.get("duration_seconds")) is not int or result["duration_seconds"] != 5
                or not isinstance(operations, list) or any(not isinstance(op, str) or op not in OPERATIONS for op in operations)
                or len(operations) != len(set(operations))
                or (result.get("blocker") is not None and not isinstance(result["blocker"], str))
                or (result["enabled"] and (result.get("blocker") is not None or result["history_full"] or not result["available"]))):
            raise ValueError("预览服务可用状态不一致")

    def _record(self, record):
        if self.request is None or not isinstance(record, dict):
            raise ValueError("没有对应请求的预览记录")
        if (record.get("sender") != self.sender or record.get("request_id") != self.request_id
                or record.get("operation") != self.request.operation):
            raise ValueError("预览结果与当前请求身份不符")
        request = PreviewRequest.parse(record["operation"], json.dumps(record.get("arguments")))
        if request != self.request:
            raise ValueError("预览结果的目标参数不符")
        identifier = record.get("operation_id")
        phase = record.get("phase")
        if (not isinstance(identifier, str) or not re.fullmatch(r"[0-9a-f]{32}", identifier)
                or phase not in PHASES or type(record.get("generation")) is not int or record["generation"] < 0
                or type(record.get("duration_seconds")) is not int or record["duration_seconds"] != 5
                or any(type(record.get(key)) is not bool for key in FLAGS)
                or (record.get("uid") is not None and (type(record["uid"]) is not int or record["uid"] < 0))
                or (record.get("error") is not None and not isinstance(record["error"], str))):
            raise ValueError("预览记录字段不完整或无效")
        if self.record is not None:
            if (identifier != self.record["operation_id"] or record["generation"] < self.record["generation"]
                    or PHASES.index(phase) < PHASES.index(self.record["phase"])):
                raise ValueError("预览任务标识或进度发生回退")
            if (any(self.record[key] and not record[key] for key in ("target_confirmed", "apply_attempted"))
                    or (self.record.get("uid") is not None and record.get("uid") != self.record["uid"])
                    or any(key in self.record and record.get(key) != self.record[key] for key in ("before", "target"))):
                raise ValueError("已确认的执行证据发生变化")
            if self.record["phase"] == "finished" and record != self.record:
                raise ValueError("预览终态发生变化")
        if record["target_confirmed"] and not isinstance(record.get("target"), dict):
            raise ValueError("目标确认缺少回读快照")
        if record["rollback_confirmed"] and (record.get("lease_state") != "idle"
                or not isinstance(record.get("before"), dict) or not isinstance(record.get("restored"), dict)):
            raise ValueError("恢复确认缺少快照或空闲租约")
        if record["operation_succeeded"] and (phase not in ("restoring", "finished")
                or not all(record[key] for key in ("apply_attempted", "target_confirmed", "rollback_confirmed"))
                or record["recovery_unconfirmed"] or record.get("termination") != "deadline"):
            raise ValueError("成功结果缺少目标和恢复证据")
        if phase == "finished":
            if not isinstance(record.get("termination"), str) or not record["termination"]:
                raise ValueError("预览终态缺少结束原因")
            if record["apply_attempted"] and not record["recovery_unconfirmed"] and not record["rollback_confirmed"]:
                raise ValueError("已执行预览缺少恢复结论")
            if not record["apply_attempted"] and (record["rollback_confirmed"] or record["target_confirmed"]):
                raise ValueError("未执行记录不能声明目标或恢复成功")
            if record["apply_attempted"] and (type(record.get("uid")) is not int or record["uid"] < 0):
                raise ValueError("已执行记录缺少授权身份")
