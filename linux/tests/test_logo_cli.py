from __future__ import annotations

import sys
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

LINUX_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LINUX_ROOT / "userspace"))

from mechrevo_cc.__main__ import (  # noqa: E402
    ACKNOWLEDGEMENT,
    command_apply_logo,
)


class RecordingBackend:
    def __init__(self) -> None:
        self.request: dict[str, object] | None = None

    def set_lid_logo(self, **request: object) -> None:
        self.request = request


class LogoCliTests(unittest.TestCase):
    def arguments(self, state: str = "on", **kwargs: object) -> Namespace:
        values: dict[str, object] = {
            "state": state,
            "effect": None,
            "brightness": None,
            "rgb": None,
            "color": None,
            "duration": 5,
            "acknowledge": ACKNOWLEDGEMENT,
        }
        values.update(kwargs)
        return Namespace(**values)

    def apply_request(self, arguments: Namespace) -> dict[str, object]:
        backend = RecordingBackend()

        def capture(_arguments: object, _operation: object, apply: object,
                    *_callbacks: object) -> int:
            apply(backend, {})
            return 0

        with patch("mechrevo_cc.__main__._run_lease", side_effect=capture):
            self.assertEqual(command_apply_logo(arguments), 0)
        assert backend.request is not None
        return backend.request

    def test_single_sends_rgb_bytes(self) -> None:
        request = self.apply_request(self.arguments(rgb="0,255,255"))
        self.assertEqual(request["effect"], 0)
        self.assertEqual(request["rgb"], (0, 255, 255))

    def test_breathing_sends_only_preset_color(self) -> None:
        request = self.apply_request(
            self.arguments(effect="breathing", color="cyan")
        )
        self.assertEqual(request["effect"], 1)
        self.assertEqual(request["breathing_color"], 7)
        self.assertEqual(request["rgb"], (0, 0, 0))

    def test_mix_sends_no_rgb_or_breathing_preset(self) -> None:
        request = self.apply_request(self.arguments(effect="mix"))
        self.assertEqual(request["effect"], 2)
        self.assertEqual(request["breathing_color"], 0)
        self.assertEqual(request["rgb"], (0, 0, 0))


if __name__ == "__main__":
    unittest.main()
