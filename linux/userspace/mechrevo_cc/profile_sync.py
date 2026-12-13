"""Integrated physical performance-key to power-profiles-daemon synchronizer.

The EC reads are read-only. The first confirmed mode establishes the baseline
without changing GNOME. Later corroborated edges synchronize in the same poll.
"""

from __future__ import annotations

import copy
import fcntl
import json
import logging
import re
import subprocess
import threading
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

from .performance_evidence import PerformanceEvidence, boottime_ns, recent_commits
from .profile_sync_policy import CUSTOM_PROFILES, load_policy, save_policy

LOG = logging.getLogger(__name__)
ACPI_CALL_PATH = Path("/proc/acpi/call")
ACPI_READ_QUERY = r"\_SB.AMW0.WMBC 0 4 1099511629649"
DEFAULT_LOCK_PATH = Path("/run/mechrevo-control-center/profile-sync.lock")
LEGACY_LOCK_PATH = Path("/run/mechrevo-power-profile-sync/lock")
PROFILE_SYNC_LOCK_PATHS = (DEFAULT_LOCK_PATH, LEGACY_LOCK_PATH)
DEFAULT_POWERPROFILESCTL = "/usr/bin/powerprofilesctl"
PROFILE_MASK = 0x90
PROFILE_BY_CODE = {
    0x00: ("balanced", "balanced"),
    0x10: ("turbo", "performance"),
    0x80: ("office", "power-saver"),
}
KERNEL_MODE_BY_CODE = {0x80: 0, 0x00: 1, 0x10: 2}
CUSTOM_MODE = 0x100  # Internal mode identity, distinct from all raw EC bytes.


class ProfileSyncError(RuntimeError):
    """The EC observation or standard Linux profile update failed."""


def parse_acpi_result(result: bytes | str) -> int:
    raw = result.encode("ascii", "replace") if isinstance(result, str) else result
    stripped = raw.lstrip()
    if stripped.startswith(b"Error:"):
        raise ProfileSyncError(stripped.decode("ascii", "replace").strip())
    buffer_match = re.search(rb"\{\s*0[xX]([0-9a-fA-F]{1,2})", raw)
    if buffer_match:
        return int(buffer_match.group(1), 16)
    scalar_match = re.fullmatch(rb"\s*0[xX]([0-9a-fA-F]+)\s*\x00?\s*", raw)
    if scalar_match:
        return int(scalar_match.group(1), 16) & 0xFF
    raise ProfileSyncError(
        "unrecognized acpi_call result: "
        + raw.decode("ascii", "replace").strip()
    )


def profile_for_ec_value(value: int) -> tuple[str, str] | None:
    """Return ``(OEM mode, PPD profile)`` for the confirmed mode bits."""

    return PROFILE_BY_CODE.get(value & PROFILE_MASK)


def kernel_mode_code(sample: dict[str, Any]) -> int | None:
    raw = sample.get("raw_ec")
    if raw is None:
        return None
    code = raw & PROFILE_MASK
    return code if code in KERNEL_MODE_BY_CODE and sample.get("mode") == KERNEL_MODE_BY_CODE[code] else None


def read_ec_response(path: Path) -> bytes:
    try:
        with path.open("w", encoding="ascii") as call_file:
            call_file.write(ACPI_READ_QUERY)
            call_file.write("\n")
            call_file.flush()
        return path.read_bytes()
    except OSError as error:
        raise ProfileSyncError(f"cannot access {path}: {error}") from error


def read_ec_value(path: Path = ACPI_CALL_PATH) -> int:
    return parse_acpi_result(read_ec_response(path))


@contextmanager
def process_lock(path: Path = DEFAULT_LOCK_PATH) -> Iterator[None]:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        lock_file = path.open("w", encoding="ascii")
    except OSError as error:
        raise ProfileSyncError(f"cannot create lock file {path}: {error}") from error
    try:
        try:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise ProfileSyncError(
                f"another profile synchronizer owns {path}"
            ) from error
        yield
    finally:
        try:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
        finally:
            lock_file.close()


@contextmanager
def process_locks(paths: tuple[Path, ...]) -> Iterator[None]:
    """Hold every historical lock so old and unified services cannot race."""

    with ExitStack() as stack:
        for path in sorted(set(paths), key=str):
            stack.enter_context(process_lock(path))
        yield


Runner = Callable[..., Any]
EcReader = Callable[[Path], int]


class ProfileSyncWorker:
    """One background owner for EC polling and verified PPD synchronization."""

    def __init__(
        self,
        *,
        enabled: bool = True,
        interval_seconds: float = 1.0,
        acpi_path: Path = ACPI_CALL_PATH,
        lock_paths: tuple[Path, ...] = PROFILE_SYNC_LOCK_PATHS,
        powerprofilesctl: str = DEFAULT_POWERPROFILESCTL,
        runner: Runner = subprocess.run,
        ec_reader: EcReader = read_ec_value,
        evidence: PerformanceEvidence | None = None,
        settings_path: Path | None = None,
    ) -> None:
        if interval_seconds <= 0:
            raise ValueError("profile sync interval must be positive")
        self.enabled = enabled
        self.on_transition: Callable[[], None] | None = None
        self._interval = interval_seconds
        self._acpi_path = acpi_path
        self._lock_paths = lock_paths
        self._powerprofilesctl_executable = powerprofilesctl
        self._runner = runner
        self._ec_reader = ec_reader
        self._evidence = evidence
        self._settings_path = settings_path
        self._follow_hardware, self._custom_profile, policy_error = load_policy(settings_path)
        self._last_code: int | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._lifecycle_lock = threading.Lock()
        self._poll_lock = threading.Lock()
        self._write_barrier = threading.Lock()
        self._thread: threading.Thread | None = None
        self._state: dict[str, Any] = {
            "schema_version": 2,
            "owner": "mechrevo-control-center-system-service",
            "enabled": enabled,
            "running": False,
            "scope": "read EC 0x0751; synchronize power-profiles-daemon only",
            "ec_write_capability": False,
            "policy": (
                "the first valid observation establishes a baseline without writes; "
                "later corroborated changes synchronize GNOME in the same poll"
            ),
            # Keep the schema-2 fields for existing readers; transitions no longer queue samples.
            "required_stable_samples": 1,
            "phase": "not-started",
            "baseline_established": False,
            "baseline_established_utc": None,
            "stable_code_hex": None,
            "stable_oem_mode": None,
            "candidate_code_hex": None,
            "candidate_oem_mode": None,
            "candidate_samples": 0,
            "pending_transition": False,
            "transitions": 0,
            "last_transition_utc": None,
            "last_transition_reason": None,
            "transition_history": [],
            "mode_detection": {"enabled": evidence is not None, "latest": None, "history": []},
            "follow_hardware": self._follow_hardware,
            "custom_profile": self._custom_profile,
            "policy_error": policy_error,
            "decode_mask": "0x90",
            "lock_paths": [str(path) for path in lock_paths],
            "raw_ec": None,
            "raw_ec_hex": None,
            "normalized_code_hex": None,
            "oem_mode": None,
            "target_profile": None,
            "active_profile": None,
            "synchronized": False,
            "attempt": 0,
            "changes": 0,
            "last_observation_utc": None,
            "last_change_utc": None,
            "last_error": None,
        }

    @staticmethod
    def _utc_now() -> str:
        return datetime.now(timezone.utc).isoformat()

    def _update(self, **values: Any) -> None:
        with self._lock:
            self._state.update(values)
        if "transitions" in values and self.on_transition is not None:
            self.on_transition()

    def status(self) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._state)

    def start(self) -> bool:
        with self._lifecycle_lock:
            if not self.enabled:
                return False
            with self._lock:
                if self._thread is not None:
                    return False
            # A baseline belongs to one continuously running observation
            # window. Waiting for any manual poll prevents a same-object
            # restart from reusing state observed before the stop boundary.
            with self._poll_lock:
                with self._lock:
                    if self._thread is not None:
                        return False
                    self._last_code = None
                    if self._evidence is not None:
                        self._evidence.reset()
                    self._state.update(
                        running=False,
                        phase="starting",
                        baseline_established=False,
                        baseline_established_utc=None,
                        stable_code_hex=None,
                        stable_oem_mode=None,
                        candidate_code_hex=None,
                        candidate_oem_mode=None,
                        candidate_samples=0,
                        pending_transition=False,
                        raw_ec=None,
                        raw_ec_hex=None,
                        normalized_code_hex=None,
                        oem_mode=None,
                        target_profile=None,
                        active_profile=None,
                        synchronized=False,
                        last_observation_utc=None,
                        last_error=None,
                        mode_detection={"enabled": self._evidence is not None, "latest": None, "history": []},
                    )
                    self._stop.clear()
                    thread = threading.Thread(
                        target=self._run,
                        name="mechrevo-profile-sync",
                        daemon=True,
                    )
                    self._thread = thread
                    try:
                        thread.start()
                    except BaseException:
                        self._stop.set()
                        self._thread = None
                        self._state.update(running=False, phase="start-failed")
                        raise
        return True

    def stop(self, join_timeout: float = 2.0) -> None:
        with self._lifecycle_lock:
            self._stop.set()
            # Once stop returns, a poll that was still reading may no longer begin
            # a power profile write. An already-started write must finish first.
            with self._write_barrier:
                pass
            with self._lock:
                thread = self._thread
            if thread is not None and thread is not threading.current_thread():
                thread.join(timeout=join_timeout)

    def _powerprofilesctl(self, *arguments: str) -> str:
        try:
            result = self._runner(
                [self._powerprofilesctl_executable, *arguments],
                check=False,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=10,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise ProfileSyncError(
                f"powerprofilesctl {arguments[0]!r} failed to run: {error}"
            ) from error
        if result.returncode:
            detail = (result.stderr or result.stdout).strip()
            raise ProfileSyncError(
                f"powerprofilesctl {arguments[0]!r} failed ({result.returncode})"
                + (f": {detail}" if detail else "")
            )
        output = result.stdout.strip()
        if arguments == ("get",) and not output:
            raise ProfileSyncError("powerprofilesctl get returned an empty profile")
        return output

    def poll_once(self) -> bool:
        # The background loop is the normal caller, but keeping the public
        # helper serialized prevents tests, diagnostics, or a future broker
        # refresh from consuming the same change concurrently.
        with self._poll_lock:
            return self._poll_once()

    def mode_control_ready(self) -> bool:
        state = self.status()
        return bool(self.enabled and state["running"] and state["baseline_established"]
                    and not self._stop.is_set())

    @property
    def policy_configurable(self) -> bool:
        return self._settings_path is not None

    def policy_status(self) -> dict[str, Any]:
        with self._lock:
            return {key: self._state[key] for key in ("follow_hardware", "custom_profile", "policy_error")}

    def configure_policy(self, *, enabled: bool | None = None,
                         custom_profile: str | None = None, before_save=None) -> dict[str, Any]:
        if self._settings_path is None or (enabled is None) == (custom_profile is None):
            raise ProfileSyncError("expected one available profile policy setting")
        if enabled is not None and type(enabled) is not bool:
            raise ProfileSyncError("invalid follow toggle")
        if custom_profile is not None and custom_profile not in CUSTOM_PROFILES:
            raise ProfileSyncError("invalid custom profile mapping")
        # The observer and explicit mode commits share this lock. Once Off is
        # confirmed, no previously sampled edge can write a scheme later.
        with self._poll_lock:
            if before_save is not None:
                before_save(self.policy_status())
            follow = self._follow_hardware if enabled is None else enabled
            mapping = self._custom_profile if custom_profile is None else custom_profile
            save_policy(self._settings_path, follow, mapping)
            self._follow_hardware, self._custom_profile = follow, mapping
            self._update(follow_hardware=follow, custom_profile=mapping, policy_error=None,
                         synchronized=False)
            return self.policy_status()

    def _mode_mapping(self, code: int) -> tuple[str, str | None] | None:
        if code == CUSTOM_MODE:
            return "custom", None if self._custom_profile == "unchanged" else self._custom_profile
        return PROFILE_BY_CODE.get(code)

    @staticmethod
    def _code_hex(code: int) -> str | None:
        return None if code == CUSTOM_MODE else f"0x{code:02x}"

    @contextmanager
    def mode_transaction(self):
        """Exclude intermediate EC writes from the physical-edge observer."""
        with self._poll_lock:
            if not self.mode_control_ready():
                raise ProfileSyncError("模式观察器尚未建立基线或已停止")
            yield self

    def synchronize_committed_mode(self, mode: str) -> dict[str, Any]:
        """Called inside mode_transaction after a verified explicit EC commit.

        A later physical key wins. PPD failure never undoes a committed EC mode;
        the receipt distinguishes this partial outcome and never retries it.
        """
        codes = {"office": 0x80, "balanced": 0, "turbo": 0x10}
        code = codes[mode]
        target = PROFILE_BY_CODE[code][1]
        result = dict(state="failed", target_profile=target, active_profile=None, error=None)
        self._last_code = code
        self._update(stable_code_hex=f"0x{code:02x}", stable_oem_mode=mode,
                     last_transition_reason="explicit-daily-mode-commit")
        if not self._follow_hardware:
            self._update(synchronized=False, last_error=None)
            return {**result, "state": "disabled", "target_profile": None}
        try:
            current = self._powerprofilesctl("get")
            result["active_profile"] = current
            with self._write_barrier:
                if self._stop.is_set():
                    raise ProfileSyncError("模式观察器在硬件提交后停止，未同步系统电源方案")
                if self._current_mode_code() != code:
                    result["state"] = "mode-changed"
                    return result
                if current != target:
                    self._powerprofilesctl("set", target)
            current = self._powerprofilesctl("get")
            result["active_profile"] = current
            if self._current_mode_code() != code:
                result["state"] = "mode-changed"
                return result
            if current != target:
                raise ProfileSyncError(f"系统电源方案回读为{current}，目标为{target}")
            result["state"] = "confirmed"
            self._update(active_profile=current, target_profile=target,
                         synchronized=True, last_error=None, phase="monitoring")
        except Exception as error:
            result["error"] = str(error)
            self._update(synchronized=False, phase="monitoring-error", last_error={
                "code": "daily-mode-ppd-failed", "message": str(error), "at_utc": self._utc_now()})
        return result

    def _current_mode_code(self) -> int | None:
        if self._evidence is not None:
            return kernel_mode_code(self._evidence.native_mode())
        return self._ec_reader(self._acpi_path) & PROFILE_MASK

    def _legacy_sample(self) -> dict[str, Any]:
        started = boottime_ns()
        result: dict[str, Any] = {}
        try:
            if self._ec_reader is read_ec_value:
                response = read_ec_response(self._acpi_path)
                result["response_prefix"] = response[:128].decode("ascii", "replace").rstrip("\x00\n")
                result["raw_ec"] = parse_acpi_result(response)
            else:
                result["raw_ec"] = self._ec_reader(self._acpi_path)
        except ProfileSyncError as error:
            result["error"] = str(error)
        return {**result, "started_boottime_ns": started, "finished_boottime_ns": boottime_ns()}

    def _read_observed_mode(self, before: dict[str, Any]) -> tuple[int | None, str | None]:
        if self._evidence is None:
            return self._ec_reader(self._acpi_path), None

        legacy = self._legacy_sample()
        context = self._evidence.context()
        raw = legacy.get("raw_ec")
        code = raw & PROFILE_MASK if raw is not None else None
        commits = recent_commits(context)
        # The Custom flag can change while EC 0x751 stays identical. Always
        # sample the named mode rather than interpreting the raw byte alone.
        native = self._evidence.native_mode()
        native_code = kernel_mode_code(native)
        retry = receipt = None
        selected = raw
        if self._last_code in KERNEL_MODE_BY_CODE and native_code is not None and len(commits) == 1:
            event = commits[0]
            if (event["before_mode"] == KERNEL_MODE_BY_CODE[self._last_code]
                    and event["target_mode"] == KERNEL_MODE_BY_CODE[native_code]):
                receipt = event
        if receipt is not None:
            selected = native["raw_ec"]
            reason = "shared-hotkey-commit-confirmed"
        elif (native.get("mode") == 3 and raw is not None
              and code == native["raw_ec"] & PROFILE_MASK):
            reason = "kernel-reports-custom"
        elif code in PROFILE_BY_CODE and code == native_code:
            reason = "unchanged" if code == self._last_code else "ec-read-paths-agree"
        else:
            selected = None
            if "error" in native:
                reason = "kernel-read-unavailable"
            elif raw is None:
                reason = "legacy-read-unavailable"
            elif native_code is None and native.get("mode") != 3:
                reason = "kernel-mode-unconfirmed"
            else:
                retry = self._legacy_sample()
                retry_raw = retry.get("raw_ec")
                reason = ("legacy-read-returned-to-kernel-mode"
                          if retry_raw is not None and retry_raw & PROFILE_MASK == native["raw_ec"] & PROFILE_MASK
                          else "ec-read-paths-disagree")

        record = {
            **context,
            "at_utc": self._utc_now(),
            "previous_confirmed_code": self._last_code,
            "legacy": legacy,
            "kernel": native,
            "legacy_recheck": retry,
            "receipt": receipt,
            "decision": reason,
        }
        detection = before["mode_detection"]
        history = detection["history"]
        latest = detection["latest"]
        changed = any(
            record[key] != (latest or {}).get(key)
            for key in ("decision", "ac_online", "battery_status")
        ) or raw != ((latest or {}).get("legacy") or {}).get("raw_ec")
        hotkey = context["hotkey"]
        if changed or hotkey["events"] or hotkey["state"] != ((latest or {}).get("hotkey") or {}).get("state"):
            history = [*history, record][-12:]
        if changed and reason in ("legacy-read-returned-to-kernel-mode", "ec-read-paths-disagree"):
            LOG.warning("mcc-mode-observation %s", json.dumps(record, separators=(",", ":")))
        self._update(mode_detection={"enabled": True, "latest": record, "history": history})
        return selected, reason

    def _poll_once(self) -> bool:
        before = self.status()
        attempt = before["attempt"] + 1
        raw, trigger = self._read_observed_mode(before)
        observed = self._utc_now()
        if raw is None:
            # Keep the verified baseline. A disagreeing or unavailable read
            # must never produce a transient PPD switch or queue a write.
            latest = self.status()["mode_detection"]["latest"]
            legacy_raw = latest["legacy"].get("raw_ec")
            self._update(attempt=attempt, phase="unconfirmed-observation", synchronized=False,
                         raw_ec=legacy_raw, raw_ec_hex=None if legacy_raw is None else f"0x{legacy_raw:02x}",
                         normalized_code_hex=None, oem_mode="unknown", target_profile=None,
                         last_observation_utc=observed,
                         last_error={"code": "unconfirmed-ec-profile", "message": trigger, "at_utc": observed})
            return False
        normalized = CUSTOM_MODE if trigger == "kernel-reports-custom" else raw & PROFILE_MASK
        mapping = self._mode_mapping(normalized)
        common = {
            "attempt": attempt,
            "raw_ec": raw,
            "raw_ec_hex": f"0x{raw:02x}",
            "normalized_code_hex": f"0x{raw & PROFILE_MASK:02x}",
            "last_observation_utc": observed,
        }
        previous_error = before.get("last_error")
        latched_edge_error = (
            previous_error
            if (
                isinstance(previous_error, dict)
                and (previous_error.get("code"), before.get("last_transition_reason")) in {
                    ("profile-sync-failed", "physical-key-ec-edge-sync-failed"),
                    ("daily-mode-ppd-failed", "explicit-daily-mode-commit"),
                }
            )
            else None
        )
        if mapping is None:
            self._update(
                **common,
                oem_mode="unknown",
                target_profile=None,
                phase="unknown-observation",
                synchronized=False,
                last_error={
                    "code": "unknown-ec-profile",
                    "message": f"EC 0x0751=0x{raw:02x} has unknown mode bits",
                    "at_utc": observed,
                },
            )
            return False

        oem_mode, target = mapping
        if self._last_code is None:
            self._last_code = normalized
            self._update(
                **common,
                oem_mode=oem_mode,
                target_profile=target,
                phase="baseline-established",
                baseline_established=True,
                baseline_established_utc=observed,
                stable_code_hex=self._code_hex(normalized),
                stable_oem_mode=oem_mode,
                synchronized=False,
                last_error=None,
            )
            current = self._powerprofilesctl("get")
            self._update(
                **common,
                oem_mode=oem_mode,
                target_profile=target,
                active_profile=current,
                phase="monitoring",
                synchronized=self._follow_hardware and current == target,
                last_error=None,
            )
            return False

        if normalized == self._last_code:
            current = self._powerprofilesctl("get")
            unresolved_edge_error = (
                current != target and latched_edge_error is not None
            )
            self._update(
                **common,
                oem_mode=oem_mode,
                target_profile=target,
                active_profile=current,
                phase=(
                    "monitoring-error"
                    if unresolved_edge_error else "monitoring"
                ),
                synchronized=self._follow_hardware and current == target,
                last_error=(
                    latched_edge_error
                    if unresolved_edge_error else None
                ),
            )
            return False

        previous_code = self._last_code
        previous_mapping = self._mode_mapping(previous_code)
        self._last_code = normalized
        current = before.get("active_profile")
        changed = False
        attempted = False
        try:
            current = self._powerprofilesctl("get")
            changed = self._follow_hardware and target is not None and current != target
            if changed:
                attempted = True
                with self._write_barrier:
                    if self._stop.is_set():
                        raise ProfileSyncError(
                            "profile sync stopped before applying the EC edge"
                        )
                    self._powerprofilesctl("set", target)
                confirmed = self._powerprofilesctl("get")
                if confirmed != target:
                    raise ProfileSyncError(
                        f"profile read-back is {confirmed!r}; expected {target!r}"
                    )
                current = confirmed
        except ProfileSyncError as error:
            transitions = before["transitions"] + 1
            reason = "physical-key-ec-edge-sync-failed"
            history = list(before["transition_history"])
            history.append({
                "at_utc": observed,
                "from_code_hex": self._code_hex(previous_code),
                "from_oem_mode": previous_mapping[0],
                "to_code_hex": self._code_hex(normalized),
                "to_oem_mode": oem_mode,
                "target_profile": target,
                "profile_change_attempted": attempted,
                "profile_changed": False,
                "reason": reason,
                "trigger": trigger,
            })
            self._update(
                **common,
                oem_mode=oem_mode,
                target_profile=target,
                active_profile=current,
                phase="monitoring-error",
                baseline_established=True,
                stable_code_hex=self._code_hex(normalized),
                stable_oem_mode=oem_mode,
                synchronized=False,
                transitions=transitions,
                last_transition_utc=observed,
                last_transition_reason=reason,
                transition_history=history[-8:],
                last_error={
                    "code": "profile-sync-failed",
                    "message": str(error),
                    "at_utc": observed,
                },
            )
            raise
        changes = before["changes"] + (1 if changed else 0)
        transitions = before["transitions"] + 1
        reason = (
            "physical-key-ec-edge"
            if changed else "physical-key-ec-edge-profile-already-active"
            if self._follow_hardware and target is not None else "confirmed-hardware-edge-policy-skipped"
        )
        history = list(before["transition_history"])
        history.append({
            "at_utc": observed,
            "from_code_hex": self._code_hex(previous_code),
            "from_oem_mode": previous_mapping[0],
            "to_code_hex": self._code_hex(normalized),
            "to_oem_mode": oem_mode,
            "target_profile": target,
            "profile_change_attempted": changed,
            "profile_changed": changed,
            "reason": reason,
            "trigger": trigger,
        })
        self._update(
            **common,
            oem_mode=oem_mode,
            target_profile=target,
            active_profile=current,
            phase="monitoring",
            baseline_established=True,
            stable_code_hex=self._code_hex(normalized),
            stable_oem_mode=oem_mode,
            synchronized=self._follow_hardware and current == target,
            changes=changes,
            transitions=transitions,
            last_transition_utc=observed,
            last_transition_reason=reason,
            transition_history=history[-8:],
            last_change_utc=observed if changed else before["last_change_utc"],
            last_error=None,
        )
        return changed

    def _run(self) -> None:
        self._update(running=True, phase="starting")
        try:
            with process_locks(self._lock_paths):
                while not self._stop.is_set():
                    try:
                        self.poll_once()
                    except ProfileSyncError as error:
                        self._update(
                            synchronized=False,
                            last_error={
                                "code": "profile-sync-failed",
                                "message": str(error),
                                "at_utc": self._utc_now(),
                            },
                        )
                    except Exception as error:
                        self._update(
                            phase="worker-error",
                            synchronized=False,
                            last_error={
                                "code": "profile-sync-worker-failed",
                                "message": f"{type(error).__name__}: {error}",
                                "at_utc": self._utc_now(),
                            },
                        )
                    self._stop.wait(self._interval)
        except ProfileSyncError as error:
            self._update(
                last_error={
                    "code": "profile-sync-conflict",
                    "message": str(error),
                    "at_utc": self._utc_now(),
                }
            )
        finally:
            self._update(running=False)
            with self._lock:
                if self._thread is threading.current_thread():
                    self._thread = None
