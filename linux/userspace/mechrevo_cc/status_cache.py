"""Thread-safe background cache for the read-only Status payload."""

from __future__ import annotations

import copy
import threading
import time
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from typing import Any


StatusCollector = Callable[[], Mapping[str, Any]]
FallbackFactory = Callable[[str, str], Mapping[str, Any]]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class StatusCache:
    """Refresh Status off-thread while retaining the last successful payload."""

    def __init__(
        self,
        collector: StatusCollector,
        fallback_factory: FallbackFactory,
        *,
        refresh_interval_seconds: float = 1.0,
        stale_after_seconds: float = 5.0,
        monotonic: Callable[[], float] = time.monotonic,
        utc_now: Callable[[], str] = _utc_now,
    ) -> None:
        if refresh_interval_seconds <= 0:
            raise ValueError("refresh interval must be positive")
        if stale_after_seconds <= 0:
            raise ValueError("stale threshold must be positive")
        self._collector = collector
        self._fallback_factory = fallback_factory
        self._refresh_interval = refresh_interval_seconds
        self._stale_after = stale_after_seconds
        self._monotonic = monotonic
        self._utc_now = utc_now
        self._lock = threading.Lock()
        self._lifecycle_lock = threading.Lock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self.on_requested_refresh: Callable[[], None] | None = None
        self._thread: threading.Thread | None = None
        self._run_generation = 0
        self._active_run_generation: int | None = None
        self._payload: dict[str, Any] | None = None
        self._generation = 0
        self._attempt = 0
        self._refreshing = False
        self._last_success_monotonic: float | None = None
        self._last_success_utc: str | None = None
        self._last_attempt_utc: str | None = None
        self._last_error: dict[str, str] | None = None

    def start(self) -> bool:
        with self._lifecycle_lock:
            with self._lock:
                if self._thread is not None:
                    return False
                self._stop.clear()
                self._run_generation += 1
                generation = self._run_generation
                thread = threading.Thread(
                    target=self._run,
                    args=(generation,),
                    name="mechrevo-status-cache",
                    daemon=True,
                )
                self._active_run_generation = generation
                self._thread = thread
                try:
                    thread.start()
                except BaseException:
                    self._stop.set()
                    self._active_run_generation = None
                    self._thread = None
                    raise
        return True

    def stop(self, join_timeout: float = 0.25) -> None:
        with self._lifecycle_lock:
            self._stop.set()
            self._wake.set()
            with self._lock:
                thread = self._thread
                self._active_run_generation = None
            if thread is not None and thread is not threading.current_thread():
                thread.join(timeout=join_timeout)

    def request_refresh(self) -> None:
        self._wake.set()

    def _run(self, generation: int) -> None:
        try:
            while True:
                requested = self._wake.is_set()
                if requested:
                    self._wake.clear()
                if self._stop.is_set():
                    return
                published = self._refresh(generation)
                if published and requested and self.on_requested_refresh is not None:
                    self.on_requested_refresh()
                self._wake.wait(self._refresh_interval)
        finally:
            with self._lock:
                if self._active_run_generation == generation:
                    self._active_run_generation = None
                if self._thread is threading.current_thread():
                    self._thread = None

    def _record_worker_error(
        self, generation: int, error: Exception
    ) -> None:
        try:
            attempted_utc = self._utc_now()
        except Exception:
            try:
                attempted_utc = _utc_now()
            except Exception:  # pragma: no cover - system clock boundary
                attempted_utc = "unavailable"
        with self._lock:
            if self._active_run_generation != generation:
                return
            self._last_attempt_utc = attempted_utc
            self._last_error = {
                "code": "status-cache-worker-failed",
                "message": f"{type(error).__name__}: {error}",
                "at_utc": attempted_utc,
            }

    @staticmethod
    def _payload_error(payload: Mapping[str, Any]) -> dict[str, str] | None:
        error = payload.get("status_error")
        if not isinstance(error, Mapping):
            return None
        message = error.get("message")
        if not message:
            return None
        return {
            "code": str(error.get("code") or "status-refresh-failed"),
            "message": str(message),
        }

    def refresh(self) -> bool:
        """Run one collection attempt; safe for tests and the background loop."""

        return self._refresh(None)

    def _refresh(self, run_generation: int | None) -> bool:
        """Collect once, publishing only for a still-active background run."""

        with self._lock:
            if (
                run_generation is not None
                and self._active_run_generation != run_generation
            ):
                return False
            if self._refreshing:
                return False
            self._refreshing = True
            self._attempt += 1
        try:
            attempted_utc = self._utc_now()
            try:
                collected = self._collector()
                if not isinstance(collected, Mapping):
                    raise TypeError(
                        "status collector returned a non-mapping payload"
                    )
                payload = dict(collected)
                payload_error = self._payload_error(payload)
            except Exception as error:  # defensive cache boundary
                payload_error = {
                    "code": "status-refresh-failed",
                    "message": str(error),
                }

            if payload_error is not None:
                with self._lock:
                    if (
                        run_generation is not None
                        and self._active_run_generation != run_generation
                    ):
                        return False
                    self._last_attempt_utc = attempted_utc
                    self._last_error = {
                        "code": payload_error["code"],
                        "message": payload_error["message"],
                        "at_utc": attempted_utc,
                    }
                return False

            success_monotonic = self._monotonic()
            with self._lock:
                if (
                    run_generation is not None
                    and self._active_run_generation != run_generation
                ):
                    return False
                self._payload = payload
                self._generation += 1
                self._last_success_monotonic = success_monotonic
                self._last_success_utc = attempted_utc
                self._last_attempt_utc = attempted_utc
                self._last_error = None
            return True
        except Exception as error:
            if run_generation is None:
                raise
            self._record_worker_error(run_generation, error)
            return False
        finally:
            with self._lock:
                self._refreshing = False

    def get_status(self) -> dict[str, Any]:
        """Return immediately with a copy and current cache metadata."""

        now = self._monotonic()
        with self._lock:
            cached = self._payload is not None
            if cached:
                payload = copy.deepcopy(self._payload)
            else:
                code = (
                    self._last_error["code"]
                    if self._last_error else "status-cache-warming-up"
                )
                message = (
                    self._last_error["message"]
                    if self._last_error else "background status cache is warming up"
                )
                payload = dict(self._fallback_factory(code, message))
            age_seconds = (
                None if self._last_success_monotonic is None
                else max(0.0, now - self._last_success_monotonic)
            )
            last_error = copy.deepcopy(self._last_error)
            stale = (
                not cached
                or last_error is not None
                or age_seconds is None
                or age_seconds > self._stale_after
            )
            metadata = {
                "enabled": True,
                "cached": cached,
                "generation": self._generation,
                "attempt": self._attempt,
                "refreshing": self._refreshing,
                "stale": stale,
                "age_ms": (
                    None if age_seconds is None else round(age_seconds * 1000)
                ),
                "stale_after_ms": round(self._stale_after * 1000),
                "last_success_utc": self._last_success_utc,
                "last_attempt_utc": self._last_attempt_utc,
                "last_error": last_error,
            }
        payload["status_cache"] = metadata
        if last_error is not None:
            payload["status_error"] = last_error
        elif cached:
            payload.pop("status_error", None)
        return payload
