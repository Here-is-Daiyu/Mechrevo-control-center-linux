from __future__ import annotations

import errno
import sys
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch


USERSPACE = Path(__file__).resolve().parents[1] / "userspace"
sys.path.insert(0, str(USERSPACE))

from mechrevo_cc.__main__ import (  # noqa: E402
    ACKNOWLEDGEMENT,
    HardwareTransactionError,
    _run_lease,
)
from mechrevo_cc.backend import SUPPORT_EXPLICIT_LEASE_END  # noqa: E402


def state(*, mode: str = "balanced", raw: int = 0x20,
          writes: bool = True, temperature: int = 80) -> dict[str, object]:
    return {
        "supported": SUPPORT_EXPLICIT_LEASE_END,
        "writes_enabled": writes,
        "mode_name": mode,
        "fan_boost": 0,
        "custom_mode": 0,
        "ram_fan_active": 0,
        "fan_respective": 0,
        "fan_switch_enabled": 0,
        "fan_switch_ms": 0,
        "cpu_spl_w": 0,
        "cpu_sppt_w": 0,
        "cpu_fppt_w": 0,
        "cpu_tcc_enabled": 0,
        "cpu_tcc_c": 0,
        "gpu_ctgp_control_enabled": 0,
        "gpu_ctgp_target_w": 115,
        "gpu_dynamic_boost_control_enabled": 0,
        "gpu_dynamic_boost_enabled": 0,
        "gpu_dynamic_boost_w": 0,
        "logo_effect_name": "single",
        "logo_brightness": 4,
        "logo_red_raw": 0,
        "logo_green_raw": 50,
        "logo_blue_raw": 50,
        "logo_breathing_color": 0,
        "battery_health_raw": 9,
        "ac_recovery_enabled": False,
        "usb_charger_enabled": False,
        "fan_mode_raw": raw,
        "custom_command_raw": 0,
        "custom_status_raw": 0,
        "candidate_cpu_temp_c": temperature,
        "candidate_gpu_temp_c": 55,
        "candidate_fan1_rpm": 2500,
        "candidate_fan2_rpm": 2500,
    }


class FakeBackend:
    def __init__(self, snapshots: list[dict[str, object]], *,
                 end_error: OSError | None = None) -> None:
        self.snapshots = list(snapshots)
        self.end_error = end_error
        self.heartbeats = 0
        self.end_calls = 0

    def __enter__(self) -> "FakeBackend":
        return self

    def __exit__(self, *_arguments: object) -> None:
        return None

    def snapshot(self) -> dict[str, object]:
        if not self.snapshots:
            raise AssertionError("unexpected snapshot")
        return self.snapshots.pop(0)

    def heartbeat(self) -> None:
        self.heartbeats += 1

    def end_lease(self) -> None:
        self.end_calls += 1
        if self.end_error is not None:
            raise self.end_error


class HardwareLeaseTests(unittest.TestCase):
    def arguments(self) -> Namespace:
        return Namespace(
            acknowledge=ACKNOWLEDGEMENT,
            duration=5,
        )

    def common(self, backend: FakeBackend):
        return patch("mechrevo_cc.__main__._write_preflight", return_value=True), \
            patch("mechrevo_cc.__main__.Backend", return_value=backend), \
            patch("mechrevo_cc.__main__.snapshot_dict", side_effect=lambda value: value), \
            patch("mechrevo_cc.__main__._json"), \
            patch("mechrevo_cc.__main__.time.monotonic", side_effect=[0.0, 5.0])

    def test_success_requires_explicit_end_and_matching_restore(self) -> None:
        before = state(temperature=80)
        active = state(mode="turbo", raw=0x30, temperature=90)
        restored = state(raw=0x00, temperature=95)
        backend = FakeBackend([before, active, restored])
        patches = self.common(backend)
        with patches[0], patches[1], patches[2], patches[3], patches[4]:
            result = _run_lease(
                self.arguments(), {"operation": "test"},
                lambda _backend, _before: None,
            )
        self.assertEqual(result, 0)
        self.assertEqual(backend.end_calls, 1)

    def test_apply_failure_still_requests_rollback(self) -> None:
        before = state()
        restored = state(raw=0x00)
        backend = FakeBackend([before, restored])
        patches = self.common(backend)
        with patches[0], patches[1], patches[2], patches[3], patches[4]:
            with self.assertRaisesRegex(ValueError, "injected"):
                _run_lease(
                    self.arguments(), {"operation": "test"},
                    lambda _backend, _before: (_ for _ in ()).throw(
                        ValueError("injected")
                    ),
                )
        self.assertEqual(backend.end_calls, 1)

    def test_rollback_failure_is_fatal(self) -> None:
        before = state()
        active = state(mode="turbo", raw=0x30)
        backend = FakeBackend(
            [before, active],
            end_error=OSError(errno.EIO, "injected rollback failure"),
        )
        patches = self.common(backend)
        with patches[0], patches[1], patches[2], patches[3], patches[4]:
            with self.assertRaisesRegex(HardwareTransactionError,
                                       "synchronous rollback failed"):
                _run_lease(
                    self.arguments(), {"operation": "test"},
                    lambda _backend, _before: None,
                )

    def test_mismatched_restored_state_is_fatal(self) -> None:
        before = state()
        active = state(mode="turbo", raw=0x30)
        restored = state(mode="office", raw=0xA0)
        backend = FakeBackend([before, active, restored])
        patches = self.common(backend)
        with patches[0], patches[1], patches[2], patches[3], patches[4]:
            with self.assertRaisesRegex(HardwareTransactionError,
                                       "named state differs"):
                _run_lease(
                    self.arguments(), {"operation": "test"},
                    lambda _backend, _before: None,
                )

    def test_immediate_pre_write_preflight_can_refuse_without_apply(self) -> None:
        before = state()
        backend = FakeBackend([before])
        applied = False

        def apply(_backend, _before) -> None:
            nonlocal applied
            applied = True

        with patch("mechrevo_cc.__main__._write_preflight", return_value=True), \
                patch("mechrevo_cc.__main__.Backend", return_value=backend), \
                patch("mechrevo_cc.__main__.snapshot_dict",
                      side_effect=lambda value: value), \
                patch("mechrevo_cc.__main__._json"):
            result = _run_lease(
                self.arguments(), {"operation": "test"}, apply,
                pre_apply=lambda _before: {
                    "ready": False,
                    "blockers": ["injected late blocker"],
                },
            )
        self.assertEqual(result, 2)
        self.assertFalse(applied)
        self.assertEqual(backend.end_calls, 0)

    def test_monitor_events_have_timing_and_use_requested_interval(self) -> None:
        before = state()
        active = state(mode="turbo", raw=0x30)
        drifted = state(mode="office", raw=0xA0)
        restored = state(raw=0x00)
        backend = FakeBackend([before, active, drifted, restored])
        events: list[dict[str, object]] = []

        def monitor(_before: dict[str, object], current: dict[str, object]) \
                -> dict[str, object]:
            blockers = ["injected drift"] \
                if current["mode_name"] == "office" else []
            return {"blockers": blockers, "observation": {
                "mode_name": current["mode_name"],
            }}

        with patch("mechrevo_cc.__main__._write_preflight", return_value=True), \
                patch("mechrevo_cc.__main__.Backend", return_value=backend), \
                patch("mechrevo_cc.__main__.snapshot_dict",
                      side_effect=lambda value: value), \
                patch("mechrevo_cc.__main__._json",
                      side_effect=lambda value: events.append(value)), \
                patch("mechrevo_cc.__main__.time.monotonic",
                      side_effect=[0.0, 0.0, 0.2]), \
                patch("mechrevo_cc.__main__.time.sleep") as sleep:
            with self.assertRaisesRegex(HardwareTransactionError,
                                       "injected drift"):
                _run_lease(
                    self.arguments(), {"operation": "test"},
                    lambda _backend, _before: None,
                    monitor,
                    monitor_interval_seconds=0.2,
                )

        samples = [
            event for event in events if event.get("event") == "lease-monitor"
        ]
        self.assertEqual(
            [(sample["sample_index"], sample["elapsed_seconds"])
             for sample in samples],
            [(0, 0.0), (1, 0.2)],
        )
        self.assertTrue(all(
            sample["monitor_interval_seconds"] == 0.2
            for sample in samples
        ))
        sleep.assert_not_called()
        self.assertEqual(backend.heartbeats, 1)
        self.assertEqual(backend.end_calls, 1)


if __name__ == "__main__":
    unittest.main()
