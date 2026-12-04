"""Asynchronous named previews: one worker, owner-bound cancellation and durable outcomes."""
from __future__ import annotations

import copy
import json
import os
import stat
import threading
import time
import uuid
from pathlib import Path

from .hardware_lease import LeaseCoordinator
from .logo_preview import PreviewError, REQUEST_ID, require_sender, require_not_cancelled, _object, _invalid_constant
from .preview_requests import PreviewRequest, OPERATIONS


class PreviewAudit:
    def __init__(self, directory: Path):
        self.directory = directory
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise PermissionError("preview audit directory must be private and owned by the service")

    def load(self):
        records = []
        paths = sorted(self.directory.glob("*.json"))
        if len(paths) > 128:
            raise ValueError("preview audit history is full")
        for path in paths:
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
                raise PermissionError("unsafe preview audit record")
            if info.st_size > 262144:
                raise ValueError("preview audit record exceeds limit")
            record = json.loads(path.read_text(), object_pairs_hook=_object, parse_constant=_invalid_constant)
            if (not isinstance(record, dict) or record.get("operation_id") != path.stem
                    or len(path.stem) != 32 or any(c not in "0123456789abcdef" for c in path.stem)
                    or not isinstance(record.get("sender"), str)
                    or not isinstance(record.get("request_id"), str)
                    or not REQUEST_ID.fullmatch(record["request_id"])
                    or record.get("phase") not in ("authorizing", "preflight", "executing", "applying", "active", "restoring", "finished")
                    or type(record.get("generation")) is not int or record["generation"] < 1
                    or record.get("duration_seconds") != 5
                    or any(type(record.get(key)) is not bool for key in (
                        "operation_succeeded", "target_confirmed", "rollback_confirmed", "apply_attempted", "recovery_unconfirmed"))):
                raise ValueError("invalid preview audit record")
            require_sender(record["sender"])
            PreviewRequest.parse(record.get("operation"), json.dumps(record.get("arguments")))
            records.append(record)
        return records

    def save(self, record):
        operation_id = record["operation_id"]
        if len(operation_id) != 32 or any(c not in "0123456789abcdef" for c in operation_id):
            raise ValueError("invalid server operation ID")
        temporary = self.directory / ("." + operation_id + "." + uuid.uuid4().hex)
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            with os.fdopen(fd, "w") as stream:
                json.dump(record, stream, ensure_ascii=False, sort_keys=True)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.directory / (operation_id + ".json"))
            parent = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(parent)
            finally:
                os.close(parent)
        finally:
            temporary.unlink(missing_ok=True)


class PreviewTasks:
    def __init__(self, *, authorizer_factory, native, audit, coordinator=None, notify=None):
        self.authorizer_factory = authorizer_factory
        self.native = native
        self.audit = audit
        self.coordinator = coordinator or LeaseCoordinator()
        self.notify = notify or (lambda sender, record: None)
        self.lock = threading.RLock()
        self.records = {}
        self.archived = set()
        self.requests = {}
        self.active = None
        self.worker = None
        self.cancel_event = None
        self.closed = False
        self.blocker = None
        try:
            for record in audit.load():
                self.records[record["operation_id"]] = record
                # Unique bus names can be reused after a bus restart. Old
                # journals are recovery evidence, never current caller identity.
                self.archived.add(record["operation_id"])
                if record.get("phase") != "finished" or record.get("recovery_unconfirmed") is not False:
                    self.blocker = "unfinished or unconfirmed preview in the persistent audit"
        except Exception as error:
            self.blocker = "cannot verify preview history: " + str(error)

    def status(self):
        with self.lock:
            return {"available": True, "enabled": not self.closed and self.blocker is None and len(self.records) < 128,
                    "busy": self.active is not None, "blocker": self.blocker,
                    "operations": list(OPERATIONS), "duration_seconds": 5,
                    "history_full": len(self.records) >= 128}

    def _publish(self, record, *, terminal=False):
        # Only the operation worker writes the audit. Never hold the ingress
        # lock across filesystem I/O or notification delivery.
        with self.lock:
            record["generation"] += 1
            record["updated_unix"] = time.time()
            snapshot = copy.deepcopy(record)
        self.audit.save(snapshot)
        if terminal:
            with self.lock:
                self.records[snapshot["operation_id"]] = snapshot
                self.active = None
                self.cancel_event = None
        try:
            self.notify(snapshot["sender"], snapshot)
        except Exception:
            pass  # Get/Find remain authoritative if signal delivery fails.

    def submit(self, sender, request_id, operation, raw):
        require_sender(sender)
        if not isinstance(request_id, str) or not REQUEST_ID.fullmatch(request_id):
            raise PreviewError("invalid-request-id", "request ID must be a short ASCII identifier")
        request = PreviewRequest.parse(operation, raw)
        with self.lock:
            if self.closed or self.blocker:
                raise PreviewError("unavailable", self.blocker or "preview service is closed")
            if (sender, request_id) in self.requests:
                raise PreviewError("duplicate-request", "query Find with this request ID; it will not be executed again")
            if self.active is not None:
                raise PreviewError("busy", "another preview is in progress; requests are not queued")
            if len(self.records) >= 128:
                raise PreviewError("history-full", "preview history is full; no IDs were evicted")
            identifier = uuid.uuid4().hex
            record = dict(operation_id=identifier, request_id=request_id, sender=sender, uid=None,
                          operation=operation, arguments=request.arguments, phase="authorizing",
                          duration_seconds=5, generation=0, operation_succeeded=False,
                          target_confirmed=False, rollback_confirmed=False, apply_attempted=False,
                          recovery_unconfirmed=False, termination=None, error=None)
            self.records[identifier] = record
            self.requests[(sender, request_id)] = identifier
            self.active = identifier
            self.cancel_event = threading.Event()
            try:
                self.worker = threading.Thread(target=self._work, args=(identifier, request), name="hardware-preview")
                self.worker.start()
            except Exception as error:
                self.worker = None
                self.active = None
                self.blocker = "preview could not start: " + str(error)
                raise PreviewError("start-failed", self.blocker) from error
            return copy.deepcopy(record)

    def _owned(self, sender, identifier):
        record = self.records.get(identifier)
        if record is None or identifier in self.archived or record["sender"] != sender:
            raise PreviewError("not-found", "no preview owned by this sender")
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
            if self.active == identifier and self.cancel_event is not None:
                self.cancel_event.set()
            return copy.deepcopy(record)

    def disconnect(self, sender):
        with self.lock:
            if self.active and self.records[self.active]["sender"] == sender:
                self.cancel_event.set()

    def _event(self, identifier, event):
        with self.lock:
            record = self.records[identifier]
            name = event.get("event")
            if name == "lease-start":
                record.update(phase="applying", before=event["before"], recovery_unconfirmed=True)
            elif name == "lease-active":
                record.update(phase="active", target_confirmed=True, target=event["snapshot"])
            elif name == "lease-end":
                record.update(phase="restoring", **{key: event[key] for key in (
                    "apply_attempted", "operation_succeeded", "rollback_confirmed", "termination")})
                record["lease_state"] = event.get("lease_state")
                record["restored"] = event.get("restored")
                record["error"] = event.get("rollback_error") or event.get("operation_error")
                record["recovery_unconfirmed"] = bool(event["apply_attempted"] and not (
                    event["rollback_confirmed"] and event.get("lease_state") == "idle"))
            else:
                return
        self._publish(record)

    def _work(self, identifier, request):
        def run(cancel):
            with self.lock:
                if self.cancel_event.is_set():
                    cancel.set()
                self.cancel_event = cancel
            self._publish(self.records[identifier])
            require_not_cancelled(cancel)
            authorizer = self.authorizer_factory(request.policy_action)
            uid = authorizer.authorize(self.records[identifier]["sender"], cancel)
            if type(uid) is not int or uid < 0:
                raise PreviewError("invalid-identity", "invalid authorized UID")
            with self.lock:
                record = self.records[identifier]
                record.update(uid=uid, phase="preflight")
            self._publish(record)
            require_not_cancelled(cancel)
            preflight = self.native.preflight(request)
            if preflight.get("ready") is not True or preflight.get("blockers") != []:
                raise PreviewError("preflight-blocked", str(preflight.get("blockers")))
            authorizer.check_sender(record["sender"], uid, cancel)
            require_not_cancelled(cancel)
            with self.lock:
                record.update(phase="executing", recovery_unconfirmed=True)
            self._publish(record)
            self.native.execute(request, cancel, lambda event: self._event(identifier, event))
            with self.lock:
                if self.records[identifier]["phase"] != "restoring":
                    raise RuntimeError("executor returned without a terminal lease result")
        try:
            self.coordinator.run(request.operation, run)
        except Exception as error:
            with self.lock:
                record = self.records[identifier]
                record["error"] = str(error)
                record["error_code"] = getattr(error, "code", "execution-failed")
                record["operation_succeeded"] = False
                if record["termination"] is None:
                    record["termination"] = "cancelled" if self.cancel_event.is_set() else "refused-or-failed"
        finally:
            with self.lock:
                record = copy.deepcopy(self.records[identifier])
                record["phase"] = "finished"
                if record["recovery_unconfirmed"]:
                    record["operation_succeeded"] = False
                    self.blocker = "previous preview recovery is unconfirmed"
            try:
                self._publish(record, terminal=True)
            except Exception as error:
                with self.lock:
                    self.blocker = "preview outcome could not be recorded: " + str(error)
                record.update(error=self.blocker, operation_succeeded=False, recovery_unconfirmed=True)
                with self.lock:
                    self.records[identifier] = record
                    self.active = None
                    self.cancel_event = None

    def close(self):
        with self.lock:
            self.closed = True
            if self.cancel_event is not None:
                self.cancel_event.set()
            worker = self.worker
        if worker is not None:
            worker.join()
        self.coordinator.close()
