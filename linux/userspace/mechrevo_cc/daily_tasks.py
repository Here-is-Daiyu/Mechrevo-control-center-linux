"""Single-flight committed settings with durable intent and no startup replay."""
from __future__ import annotations

import copy
import json
import os
import stat
import threading
import time
import uuid
from pathlib import Path

from .daily_controls import DailyRequest, DailyError, OPERATIONS
from .logo_preview import PreviewError, REQUEST_ID, require_sender, require_not_cancelled, _object, _invalid_constant

PHASES = ("authorizing", "preflight", "applying", "finished")


def validate_record(record):
    if not isinstance(record, dict):
        raise ValueError("invalid daily journal")
    identifier = record.get("operation_id")
    if (not isinstance(identifier, str) or len(identifier) != 32 or
            any(c not in "0123456789abcdef" for c in identifier) or
            record.get("phase") not in PHASES or
            type(record.get("generation")) is not int or record["generation"] < 1 or
            not isinstance(record.get("request_id"), str) or not REQUEST_ID.fullmatch(record["request_id"]) or
            any(type(record.get(key)) is not bool for key in (
                "committed", "target_confirmed", "apply_attempted", "recovery_unconfirmed"))):
        raise ValueError("invalid daily journal fields")
    require_sender(record.get("sender"))
    DailyRequest.parse(record.get("operation"), json.dumps(record.get("arguments")))
    if record["committed"] and not record["apply_attempted"]:
        raise ValueError("commit without apply attempt")
    if record["target_confirmed"] and not record["committed"]:
        raise ValueError("target confirmation without commit")
    return record


class DailyAudit:
    """One durable latest transaction; successful settings are never replayed.

    Replacing the last confirmed receipt avoids a finite daily-use quota.
    A pending/unknown intent is retained and blocks further commands on restart.
    """
    def __init__(self, directory: Path):
        self.directory = directory
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise PermissionError("daily journal directory must be private and owned by the service")
        self.path = directory / "latest.json"

    def load(self):
        try:
            info = self.path.lstat()
        except FileNotFoundError:
            return None
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or
                info.st_mode & 0o077 or info.st_size > 262144):
            raise PermissionError("unsafe daily journal")
        return validate_record(json.loads(self.path.read_text(), object_pairs_hook=_object,
                                          parse_constant=_invalid_constant))

    def save(self, record):
        validate_record(record)
        temporary = self.directory / (".latest-" + uuid.uuid4().hex)
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            with os.fdopen(fd, "w") as stream:
                json.dump(record, stream, ensure_ascii=False, sort_keys=True)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
            parent = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(parent)
            finally:
                os.close(parent)
        finally:
            temporary.unlink(missing_ok=True)


class DailyTasks:
    def __init__(self, *, authorizer_factory, native, audit, notify=None):
        self.authorizer_factory, self.native, self.audit = authorizer_factory, native, audit
        self.notify = notify or (lambda sender, record: None)
        self.lock = threading.RLock()
        self.records, self.requests = {}, {}
        self.disconnected = set()
        self.active = self.worker = self.cancel_event = None
        self.closed = False
        self.logo_revision = 0
        self.blocker = None
        try:
            last = audit.load()
            if last and (last["phase"] == "applying" or last["recovery_unconfirmed"]):
                self.blocker = "上次日常设置结果未知，请先核对设备和保留的latest.json；不会自动重放或恢复"
        except Exception as error:
            self.blocker = "无法核验日常设置记录：" + str(error)

    def status(self):
        with self.lock:
            blocked, busy, closed = self.blocker, self.active is not None, self.closed
        result = dict(enabled=not blocked and not closed, busy=busy, blocker=blocked,
                      operations=list(OPERATIONS), lifecycle="commit-until-next-change", current=None)
        if result["enabled"] and not busy:
            try:
                result.update(self.native.status())
            except Exception as error:
                result.update(enabled=False, blocker=str(error))
        return result

    def _publish(self, identifier):
        with self.lock:
            record = self.records[identifier]
            record["generation"] += 1
            record["updated_unix"] = time.time()
            snapshot = copy.deepcopy(record)
        self.audit.save(snapshot)
        try:
            self.notify(snapshot["sender"], snapshot)
        except Exception:
            pass

    def submit(self, sender, request_id, operation, raw):
        return self._submit(sender, request_id, operation, raw)

    def submit_supply_mode(self, sender, state):
        from .supply_policy import SupplyAuthorization
        return self._submit(sender, uuid.uuid4().hex, "fixed-mode",
                            json.dumps({"mode": state[1]}), SupplyAuthorization(state))

    def submit_lock_logo_off(self, sender, authorizer):
        """Broker-internal fixed action, sharing manual settings' single flight.

        No D-Bus method exposes this entry point or accepts an authorizer.
        The policy observer checks the actual logind lock again before commit.
        """
        return self._submit(sender, uuid.uuid4().hex, "logo", '{"state":"off"}', authorizer)

    def submit_unlock_logo_restore(self, sender, raw, authorizer):
        """Internal observer only; target is derived from its verified off receipt."""
        return self._submit(sender, uuid.uuid4().hex, "logo", raw, authorizer)

    def _submit(self, sender, request_id, operation, raw, authorizer=None):
        require_sender(sender)
        if not isinstance(request_id, str) or not REQUEST_ID.fullmatch(request_id):
            raise PreviewError("invalid-request-id", "request ID must be a short ASCII identifier")
        request = DailyRequest.parse(operation, raw)
        with self.lock:
            if self.closed or self.blocker:
                raise PreviewError("unavailable", self.blocker or "日常控制已关闭")
            if (sender, request_id) in self.requests:
                raise PreviewError("duplicate-request", "请求已接纳，请查询Find；不会重复执行")
            if self.active is not None:
                raise PreviewError("busy", "另一设置正在处理，不排队执行")
            # Only this caller's explicit next Start retires its old receipts.
            # Other clients cannot evict an unqueried result after a lost reply.
            for old, record in list(self.records.items()):
                if record["sender"] == sender:
                    del self.records[old]
            if authorizer is not None:
                # Internal lock events have no client recovering a lost reply.
                self.requests = {key: value for key, value in self.requests.items() if key[0] != sender}
            identifier = uuid.uuid4().hex
            self.records[identifier] = dict(
                operation_id=identifier, request_id=request_id, sender=sender, uid=None,
                operation=operation, arguments=request.arguments, phase="authorizing", generation=0,
                committed=False, target_confirmed=False, apply_attempted=False, recovery_unconfirmed=False,
                operation_succeeded=False, error=None, outcome=None)
            if authorizer is not None:
                self.records[identifier]["origin"] = getattr(authorizer, "origin", "session-lock")
            self.requests[(sender, request_id)] = identifier
            self.active, self.cancel_event = identifier, threading.Event()
            try:
                self.worker = threading.Thread(target=self._work, args=(identifier, request, authorizer), name="daily-controls")
                self.worker.start()
            except Exception as error:
                self.active = self.worker = self.cancel_event = None
                self.records[identifier].update(phase="finished", error=str(error), outcome="not-started")
                raise PreviewError("start-failed", str(error)) from error
            return copy.deepcopy(self.records[identifier])

    def _owned(self, sender, identifier):
        record = self.records.get(identifier)
        if record is None or record["sender"] != sender:
            raise PreviewError("not-found", "本连接没有此设置任务，或旧结果已过期")
        return record

    def get(self, sender, identifier):
        with self.lock:
            return copy.deepcopy(self._owned(sender, identifier))

    def find(self, sender, request_id):
        with self.lock:
            return copy.deepcopy(self._owned(sender, self.requests.get((sender, request_id))))

    def cancel(self, sender, identifier):
        with self.lock:
            record = self._owned(sender, identifier)
            if self.active == identifier:
                self.cancel_event.set()
            return copy.deepcopy(record)

    def disconnect(self, sender):
        with self.lock:
            if self.active and self.records[self.active]["sender"] == sender:
                self.cancel_event.set()
                self.disconnected.add(sender)
            # D-Bus unique names are never reused within this live connection.
            # Retain an active task, release disconnected clients' old receipts.
            for identifier, record in list(self.records.items()):
                if record["sender"] == sender and identifier != self.active:
                    del self.records[identifier]
            self.requests = {key: value for key, value in self.requests.items() if key[0] != sender}

    def _work(self, identifier, request, authorizer=None):
        with self.lock:
            cancel = self.cancel_event
        try:
            self._publish(identifier)
            require_not_cancelled(cancel)
            authorizer = authorizer or self.authorizer_factory(request.policy_action)
            uid = authorizer.authorize(self.records[identifier]["sender"], cancel)
            if type(uid) is not int or uid < 0:
                raise DailyError("invalid-identity", "授权身份无效")
            with self.lock:
                self.records[identifier].update(uid=uid, phase="preflight")
            self._publish(identifier)

            def before_commit(before):
                authorizer.check_sender(self.records[identifier]["sender"], uid, cancel)
                require_not_cancelled(cancel)
                if hasattr(authorizer, "check_snapshot"):
                    authorizer.check_snapshot(before)
                with self.lock:
                    if request.operation == "logo":
                        self.logo_revision += 1
                        self.records[identifier]["logo_revision"] = self.logo_revision
                    self.records[identifier].update(phase="applying", before=before, recovery_unconfirmed=True)
                self._publish(identifier)

            result = self.native.execute(request, cancel, before_commit)
            if result.get("committed") is not True or result.get("apply_attempted") is not True:
                raise RuntimeError("executor returned without a verified commit")
            with self.lock:
                self.records[identifier].update(result, recovery_unconfirmed=False, operation_succeeded=True,
                                                outcome="committed")
        except Exception as error:
            with self.lock:
                record = self.records[identifier]
                if isinstance(error, DailyError):
                    record.update(apply_attempted=error.attempted, recovery_unconfirmed=error.uncertain)
                elif isinstance(error, PreviewError) and error.code == "cancelled":
                    record["recovery_unconfirmed"] = False  # cancellation is only raised before ioctl
                record.update(error=str(error), error_code=getattr(error, "code", "execution-failed"),
                              outcome="unknown" if record["recovery_unconfirmed"] else "not-committed")
        finally:
            with self.lock:
                terminal = copy.deepcopy(self.records[identifier])
                terminal.update(phase="finished", generation=terminal["generation"] + 1,
                                updated_unix=time.time())
                if terminal["recovery_unconfirmed"]:
                    self.blocker = "上次设置结果未知，已阻止后续写入；不会自动恢复旧状态"
            try:
                self.audit.save(terminal)
            except Exception as error:
                with self.lock:
                    self.blocker = "设置结果无法保存：" + str(error)
                    terminal.update(error=self.blocker, recovery_unconfirmed=True)
            with self.lock:
                if terminal["sender"] in self.disconnected:
                    self.records.pop(identifier, None)
                    self.disconnected.discard(terminal["sender"])
                else:
                    self.records[identifier] = terminal
                self.active = self.cancel_event = None
            try:
                self.notify(terminal["sender"], copy.deepcopy(terminal))
            except Exception:
                pass

    def close(self):
        with self.lock:
            self.closed = True
            if self.cancel_event is not None:
                self.cancel_event.set()
            worker = self.worker
        if worker is not None:
            worker.join()
