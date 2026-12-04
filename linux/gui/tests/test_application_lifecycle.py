from __future__ import annotations

import unittest
from typing import Any
from unittest.mock import patch

from mechrevo_cc_gui import application as application_module
from mechrevo_cc_gui.application import LightingPage
from mechrevo_cc_gui.keyboard_light import KeyboardLightError
from mechrevo_cc_gui.model import AsyncCommandLifecycle


class _Row:
    def __init__(self) -> None:
        self.subtitles: list[str] = []

    def set_subtitle(self, subtitle: str) -> None:
        self.subtitles.append(subtitle)


class _Client:
    def __init__(self, status: dict[str, object] | None = None) -> None:
        self.calls = 0
        self.status = status or {"available": True}

    def set_firmware_effect(self, **_arguments: object) -> dict[str, object]:
        self.calls += 1
        return self.status


class _Model:
    def __init__(self) -> None:
        self.published: list[dict[str, object]] = []
        self.refreshes = 0

    def publish_keyboard_status(self, status: dict[str, object]) -> None:
        self.published.append(status)

    def refresh_async(self, *_arguments: object, **_keywords: object) -> None:
        self.refreshes += 1


class _Page:
    def __init__(self) -> None:
        self._keyboard_control = _Client()
        self._command_lifecycle = AsyncCommandLifecycle()
        self._command_row = _Row()
        self._model = _Model()
        self._firmware_initialized = False
        self._ripple_initialized = False
        self.updates = 0

    def _keyboard_ready(self) -> bool:
        return True

    def _update(self, *_arguments: object, **_keywords: object) -> None:
        self.updates += 1


class ApplicationLifecycleTests(unittest.TestCase):
    def test_command_thread_start_failure_is_retryable(self) -> None:
        class StartFailureThread:
            def __init__(self, **_arguments: object) -> None:
                pass

            def start(self) -> None:
                raise OSError("thread fixture failed")

        page = _Page()
        with patch.object(
            application_module.threading, "Thread", StartFailureThread
        ):
            LightingPage._submit(page, "firmware", {})  # type: ignore[arg-type]

        self.assertEqual(page._keyboard_control.calls, 0)
        self.assertTrue(page._command_lifecycle.can_begin)
        self.assertIn("无法启动后台命令", page._command_row.subtitles[-1])
        self.assertEqual(page.updates, 2)

    def test_close_before_worker_commit_prevents_daemon_call(self) -> None:
        deferred: list[Any] = []

        class DeferredThread:
            def __init__(self, *, target: Any, **_arguments: object) -> None:
                deferred.append(target)

            def start(self) -> None:
                return None

        page = _Page()
        with (
            patch.object(application_module.threading, "Thread", DeferredThread),
            patch.object(application_module.GLib, "idle_add") as idle_add,
        ):
            LightingPage._submit(page, "firmware", {})  # type: ignore[arg-type]
            page._command_lifecycle.close()
            deferred[0]()

        self.assertEqual(page._keyboard_control.calls, 0)
        idle_add.assert_not_called()

    def test_unknown_command_completion_fails_closed(self) -> None:
        class ImmediateThread:
            def __init__(self, *, target: Any, **_arguments: object) -> None:
                self.target = target

            def start(self) -> None:
                self.target()

        page = _Page()
        with (
            patch.object(application_module.threading, "Thread", ImmediateThread),
            patch.object(application_module.GLib, "idle_add", return_value=0),
        ):
            LightingPage._submit(page, "firmware", {})  # type: ignore[arg-type]

        self.assertEqual(page._keyboard_control.calls, 1)
        self.assertFalse(page._command_lifecycle.can_begin)
        self.assertIn("界面拒绝终态回调", page._command_lifecycle.terminal_error or "")
        self.assertEqual(page._command_row.subtitles[-1], "正在执行并等待 HID 回读")

        class FailingClient(_Client):
            def __init__(self, *, outcome_unknown: bool) -> None:
                super().__init__()
                self.outcome_unknown = outcome_unknown

            def set_firmware_effect(self, **_arguments: object) -> dict[str, object]:
                self.calls += 1
                raise KeyboardLightError(
                    "fixture-error",
                    "fixture command failed",
                    outcome_unknown=self.outcome_unknown,
                )

        def accepted_dispatch(callback: Any, *arguments: object) -> int:
            callback(*arguments)
            return 1

        unknown_page = _Page()
        unknown_page._keyboard_control = FailingClient(outcome_unknown=True)
        with (
            patch.object(application_module.threading, "Thread", ImmediateThread),
            patch.object(
                application_module.GLib,
                "idle_add",
                side_effect=accepted_dispatch,
            ),
        ):
            LightingPage._submit(  # type: ignore[arg-type]
                unknown_page, "firmware", {}
            )

        self.assertFalse(unknown_page._command_lifecycle.can_begin)
        self.assertIn(
            "命令终态无法确认",
            unknown_page._command_lifecycle.terminal_error or "",
        )
        self.assertEqual(unknown_page._model.refreshes, 1)

        rejected_page = _Page()
        rejected_page._keyboard_control = FailingClient(outcome_unknown=False)
        with (
            patch.object(application_module.threading, "Thread", ImmediateThread),
            patch.object(
                application_module.GLib,
                "idle_add",
                side_effect=accepted_dispatch,
            ),
        ):
            LightingPage._submit(  # type: ignore[arg-type]
                rejected_page, "firmware", {}
            )

        self.assertTrue(rejected_page._command_lifecycle.can_begin)
        self.assertIsNone(rejected_page._command_lifecycle.terminal_error)
        self.assertIn("fixture command failed", rejected_page._command_row.subtitles[-1])
        self.assertEqual(rejected_page._model.refreshes, 1)

    def test_command_completion_dispatch_exception_fails_closed(self) -> None:
        class ImmediateThread:
            def __init__(self, *, target: Any, **_arguments: object) -> None:
                self.target = target

            def start(self) -> None:
                self.target()

        page = _Page()
        with (
            patch.object(application_module.threading, "Thread", ImmediateThread),
            patch.object(
                application_module.GLib,
                "idle_add",
                side_effect=OSError("dispatcher fixture failed"),
            ),
        ):
            LightingPage._submit(page, "firmware", {})  # type: ignore[arg-type]

        self.assertEqual(page._keyboard_control.calls, 1)
        self.assertFalse(page._command_lifecycle.can_begin)
        self.assertIn("终态投递失败", page._command_lifecycle.terminal_error or "")

    def test_persistence_warning_is_a_visible_partial_completion(self) -> None:
        class ImmediateThread:
            def __init__(self, *, target: Any, **_arguments: object) -> None:
                self.target = target

            def start(self) -> None:
                self.target()

        def dispatch(callback: Any, *arguments: object) -> int:
            callback(*arguments)
            return 1

        page = _Page()
        partial = {
            "available": True,
            "reason": "effect applied but config persistence failed: read-only fixture",
        }
        page._keyboard_control = _Client(partial)
        with (
            patch.object(application_module.threading, "Thread", ImmediateThread),
            patch.object(application_module.GLib, "idle_add", side_effect=dispatch),
        ):
            LightingPage._submit(page, "firmware", {})  # type: ignore[arg-type]

        self.assertEqual(page._keyboard_control.calls, 1)
        self.assertTrue(page._command_lifecycle.can_begin)
        self.assertIn("部分完成：已写入并通过 HID 回读", page._command_row.subtitles[-1])
        self.assertIn("config persistence failed", page._command_row.subtitles[-1])
        self.assertEqual(page._model.published, [partial])
        self.assertEqual(page._model.refreshes, 1)


if __name__ == "__main__":
    unittest.main()
