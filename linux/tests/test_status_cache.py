from __future__ import annotations

import sys
import threading
import time
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch


USERSPACE = Path(__file__).resolve().parents[1] / "userspace"
sys.path.insert(0, str(USERSPACE))

from mechrevo_cc import status_cache as status_cache_module  # noqa: E402
from mechrevo_cc.status_cache import StatusCache  # noqa: E402


class _Clock:
    def __init__(self) -> None:
        self.value = 10.0
        self.utc_calls = 0

    def monotonic(self) -> float:
        return self.value

    def utc_now(self) -> str:
        self.utc_calls += 1
        return f"2026-08-26T00:00:0{self.utc_calls}+00:00"


def _fallback(code: str, message: str) -> dict[str, Any]:
    return {
        "read_only": True,
        "backend": {"available": False, "reason": message},
        "status_error": {"code": code, "message": message},
    }


class StatusCacheTests(unittest.TestCase):
    def cache(self, collector: object, clock: _Clock) -> StatusCache:
        return StatusCache(
            collector,  # type: ignore[arg-type]
            _fallback,
            refresh_interval_seconds=60,
            stale_after_seconds=5,
            monotonic=clock.monotonic,
            utc_now=clock.utc_now,
        )

    def test_cold_cache_returns_warming_payload_without_collecting(self) -> None:
        clock = _Clock()
        calls = 0

        def collect() -> dict[str, Any]:
            nonlocal calls
            calls += 1
            return {"read_only": True}

        status = self.cache(collect, clock).get_status()

        self.assertEqual(calls, 0)
        self.assertEqual(status["status_error"]["code"], "status-cache-warming-up")
        self.assertTrue(status["status_cache"]["enabled"])
        self.assertFalse(status["status_cache"]["cached"])
        self.assertTrue(status["status_cache"]["stale"])
        self.assertEqual(status["status_cache"]["generation"], 0)
        self.assertIsNone(status["status_cache"]["age_ms"])

    def test_start_failure_releases_lifecycle_for_retry(self) -> None:
        class StartFailureThread:
            def __init__(self, **_arguments: object) -> None:
                pass

            def start(self) -> None:
                raise OSError("thread fixture failed")

        cache = self.cache(lambda: {"read_only": True}, _Clock())
        with patch.object(
            status_cache_module.threading, "Thread", StartFailureThread
        ):
            with self.assertRaisesRegex(OSError, "thread fixture failed"):
                cache.start()

        self.assertTrue(cache.start())
        cache.stop(join_timeout=1)

    def test_success_tracks_generation_age_and_staleness(self) -> None:
        clock = _Clock()
        cache = self.cache(
            lambda: {"read_only": True, "backend": {"available": True}},
            clock,
        )

        self.assertTrue(cache.refresh())
        fresh = cache.get_status()
        self.assertTrue(fresh["status_cache"]["cached"])
        self.assertFalse(fresh["status_cache"]["stale"])
        self.assertEqual(fresh["status_cache"]["generation"], 1)
        self.assertEqual(fresh["status_cache"]["attempt"], 1)
        self.assertEqual(fresh["status_cache"]["age_ms"], 0)
        self.assertIsNone(fresh["status_cache"]["last_error"])
        self.assertNotIn("status_error", fresh)

        clock.value += 5.001
        stale = cache.get_status()
        self.assertTrue(stale["status_cache"]["stale"])
        self.assertEqual(stale["status_cache"]["age_ms"], 5001)

    def test_failure_keeps_last_good_payload_then_success_clears_error(self) -> None:
        clock = _Clock()
        outcomes: list[object] = [
            {"read_only": True, "sequence": 1},
            OSError("fixture offline"),
            {"read_only": True, "sequence": 2},
        ]

        def collect() -> dict[str, Any]:
            outcome = outcomes.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome  # type: ignore[return-value]

        cache = self.cache(collect, clock)
        self.assertTrue(cache.refresh())
        clock.value += 0.5
        self.assertFalse(cache.refresh())
        failed = cache.get_status()
        self.assertEqual(failed["sequence"], 1)
        self.assertEqual(failed["status_cache"]["generation"], 1)
        self.assertEqual(failed["status_cache"]["attempt"], 2)
        self.assertTrue(failed["status_cache"]["stale"])
        self.assertEqual(
            failed["status_error"]["code"], "status-refresh-failed"
        )
        self.assertIn("fixture offline", failed["status_error"]["message"])

        self.assertTrue(cache.refresh())
        recovered = cache.get_status()
        self.assertEqual(recovered["sequence"], 2)
        self.assertEqual(recovered["status_cache"]["generation"], 2)
        self.assertFalse(recovered["status_cache"]["stale"])
        self.assertIsNone(recovered["status_cache"]["last_error"])
        self.assertNotIn("status_error", recovered)

    def test_structured_collector_error_code_is_preserved(self) -> None:
        clock = _Clock()
        cache = self.cache(
            lambda: {
                "read_only": True,
                "status_error": {
                    "code": "status-collection-failed",
                    "message": "collector fixture failed",
                },
            },
            clock,
        )

        self.assertFalse(cache.refresh())
        status = cache.get_status()
        self.assertEqual(
            status["status_cache"]["last_error"]["code"],
            "status-collection-failed",
        )
        self.assertEqual(
            status["status_error"]["message"], "collector fixture failed"
        )

    def test_background_refresh_is_single_flight_and_restartable(self) -> None:
        clock = _Clock()
        entered = threading.Event()
        release = threading.Event()
        calls = 0

        def collect() -> dict[str, Any]:
            nonlocal calls
            calls += 1
            entered.set()
            if not release.wait(1):
                raise TimeoutError("test collector was not released")
            return {"read_only": True, "calls": calls}

        cache = self.cache(collect, clock)
        self.assertTrue(cache.start())
        self.assertTrue(entered.wait(1))
        self.assertFalse(cache.start())
        self.assertFalse(cache.refresh())
        self.assertTrue(cache.get_status()["status_cache"]["refreshing"])
        release.set()
        cache.stop(join_timeout=1)

        entered.clear()
        self.assertTrue(cache.start())
        self.assertTrue(entered.wait(1))
        cache.stop(join_timeout=1)
        self.assertGreaterEqual(calls, 2)

    def test_start_waits_for_inflight_stop_and_restarts_after_drain(self) -> None:
        clock = _Clock()
        entered = threading.Event()
        release = threading.Event()
        calls = 0

        def collect() -> dict[str, Any]:
            nonlocal calls
            calls += 1
            if calls == 1:
                entered.set()
                if not release.wait(1):
                    raise TimeoutError("test collector was not released")
            return {"read_only": True, "calls": calls}

        cache = self.cache(collect, clock)
        self.assertTrue(cache.start())
        self.assertTrue(entered.wait(1))
        order: list[str] = []
        started: list[bool] = []
        stopping = threading.Thread(
            target=lambda: (cache.stop(join_timeout=1), order.append("stop"))
        )
        stopping.start()
        starting = threading.Thread(
            target=lambda: (
                started.append(cache.start()),
                order.append("start"),
            )
        )
        starting.start()
        time.sleep(0.025)
        self.assertTrue(starting.is_alive())

        release.set()
        stopping.join(1)
        starting.join(1)
        self.assertFalse(stopping.is_alive())
        self.assertFalse(starting.is_alive())
        self.assertEqual(order, ["stop", "start"])
        self.assertEqual(started, [True])
        cache.stop(join_timeout=1)

    def test_timed_out_stop_discards_late_background_results(self) -> None:
        clock = _Clock()
        entered = threading.Event()
        release = threading.Event()
        restarted = threading.Event()
        error_entered = threading.Event()
        error_release = threading.Event()
        final_restart = threading.Event()
        calls = 0

        def collect() -> dict[str, Any]:
            nonlocal calls
            calls += 1
            if calls == 2:
                entered.set()
                if not release.wait(1):
                    raise TimeoutError("test collector was not released")
            elif calls == 3:
                restarted.set()
            elif calls == 4:
                error_entered.set()
                if not error_release.wait(1):
                    raise TimeoutError("test error collector was not released")
                raise OSError("late fixture error")
            elif calls == 5:
                final_restart.set()
            return {"read_only": True, "sequence": calls}

        cache = self.cache(collect, clock)

        def wait_for_sequence(expected: int) -> dict[str, Any]:
            deadline = time.monotonic() + 1
            while time.monotonic() < deadline:
                status = cache.get_status()
                if status.get("sequence") == expected:
                    return status
                time.sleep(0.001)
            self.fail(f"timed out waiting for cache sequence {expected}")

        self.assertTrue(cache.refresh())
        self.assertTrue(cache.start())
        self.assertTrue(entered.wait(1))

        cache.stop(join_timeout=0)
        self.assertFalse(cache.start())
        release.set()
        cache.stop(join_timeout=1)

        stopped = cache.get_status()
        self.assertEqual(stopped["sequence"], 1)
        self.assertEqual(stopped["status_cache"]["generation"], 1)
        self.assertEqual(stopped["status_cache"]["attempt"], 2)

        self.assertTrue(cache.start())
        self.assertTrue(restarted.wait(1))
        wait_for_sequence(3)
        cache.stop(join_timeout=1)
        self.assertEqual(cache.get_status()["sequence"], 3)

        self.assertTrue(cache.start())
        self.assertTrue(error_entered.wait(1))
        cache.stop(join_timeout=0)
        error_release.set()
        cache.stop(join_timeout=1)
        stopped_after_error = cache.get_status()
        self.assertEqual(stopped_after_error["sequence"], 3)
        self.assertEqual(stopped_after_error["status_cache"]["generation"], 2)
        self.assertEqual(stopped_after_error["status_cache"]["attempt"], 4)
        self.assertIsNone(stopped_after_error["status_cache"]["last_error"])

        self.assertTrue(cache.start())
        self.assertTrue(final_restart.wait(1))
        wait_for_sequence(5)
        cache.stop(join_timeout=1)
        self.assertEqual(cache.get_status()["sequence"], 5)

    def test_fatal_collector_error_releases_single_flight_gate(self) -> None:
        class FatalCollectorError(BaseException):
            pass

        clock = _Clock()
        outcomes: list[object] = [
            FatalCollectorError("fatal fixture"),
            {"read_only": True, "sequence": 2},
        ]

        def collect() -> dict[str, Any]:
            outcome = outcomes.pop(0)
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome  # type: ignore[return-value]

        cache = self.cache(collect, clock)
        with self.assertRaisesRegex(FatalCollectorError, "fatal fixture"):
            cache.refresh()
        self.assertFalse(cache.get_status()["status_cache"]["refreshing"])
        self.assertTrue(cache.refresh())
        self.assertEqual(cache.get_status()["sequence"], 2)

    def test_background_worker_recovers_from_refresh_pipeline_error(self) -> None:
        clock = _Clock()
        clock_failed = threading.Event()
        utc_calls = 0

        def utc_now() -> str:
            nonlocal utc_calls
            utc_calls += 1
            if utc_calls == 1:
                clock_failed.set()
                raise RuntimeError("UTC clock fixture failed")
            return f"2026-09-06T00:00:0{utc_calls}+00:00"

        cache = StatusCache(
            lambda: {"read_only": True, "sequence": 1},
            _fallback,
            refresh_interval_seconds=0.1,
            stale_after_seconds=5,
            monotonic=clock.monotonic,
            utc_now=utc_now,
        )
        self.addCleanup(cache.stop, join_timeout=1)
        with patch.object(
            status_cache_module.threading, "excepthook", lambda _args: None
        ):
            self.assertTrue(cache.start())
            self.assertTrue(clock_failed.wait(1))
            deadline = time.monotonic() + 1
            while time.monotonic() < deadline:
                status = cache.get_status()
                error = status["status_cache"]["last_error"]
                if error is not None:
                    break
                time.sleep(0.001)
            else:
                self.fail("background refresh error was not published")

            self.assertEqual(error["code"], "status-cache-worker-failed")
            self.assertIn("UTC clock fixture failed", error["message"])
            deadline = time.monotonic() + 1
            while time.monotonic() < deadline:
                status = cache.get_status()
                if status.get("sequence") == 1:
                    break
                time.sleep(0.001)
            else:
                self.fail("background cache did not recover after pipeline error")

        self.assertEqual(status["status_cache"]["generation"], 1)
        self.assertIsNone(status["status_cache"]["last_error"])

    def test_pipeline_error_is_published_before_single_flight_reopens(self) -> None:
        clock = _Clock()
        recording_entered = threading.Event()
        recording_release = threading.Event()
        utc_calls = 0

        def utc_now() -> str:
            nonlocal utc_calls
            utc_calls += 1
            if utc_calls == 1:
                raise RuntimeError("UTC clock fixture failed")
            if utc_calls == 2:
                recording_entered.set()
                if not recording_release.wait(1):
                    raise TimeoutError("error publication was not released")
            return f"2026-09-06T00:00:0{utc_calls}+00:00"

        cache = StatusCache(
            lambda: {"read_only": True, "sequence": 1},
            _fallback,
            refresh_interval_seconds=60,
            stale_after_seconds=5,
            monotonic=clock.monotonic,
            utc_now=utc_now,
        )
        self.addCleanup(cache.stop, join_timeout=1)
        self.addCleanup(recording_release.set)
        self.assertTrue(cache.start())
        self.assertTrue(recording_entered.wait(1))

        self.assertFalse(cache.refresh())
        self.assertTrue(cache.get_status()["status_cache"]["refreshing"])
        recording_release.set()
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline:
            status = cache.get_status()
            if status["status_cache"]["last_error"] is not None:
                break
            time.sleep(0.001)
        else:
            self.fail("background refresh error was not published")

        self.assertEqual(status["status_cache"]["generation"], 0)
        self.assertEqual(
            status["status_cache"]["last_error"]["code"],
            "status-cache-worker-failed",
        )


if __name__ == "__main__":
    unittest.main()
