import unittest
from typing import NamedTuple
from unittest import mock

from core.desktop import pywinctl_wrapper as pw


class _Box(NamedTuple):
    left: int
    top: int
    width: int
    height: int


class _Rect(NamedTuple):
    left: int
    top: int
    right: int
    bottom: int


class _Monitor:
    def __init__(self, name, primary, box, workarea):
        self.name = name
        self.isPrimary = primary
        self.box = box
        self.workarea = workarea


class _Backend:
    def __init__(self, monitors):
        self._monitors = monitors

    def monitors(self):
        return list(self._monitors)


def _real_pymonctl_backend():
    return _Backend([
        _Monitor("Primary", True,
                 _Box(0, 0, 1920, 1080),
                 _Rect(0, 0, 1920, 1040)),
        _Monitor("Second", False,
                 _Box(1920, 0, 2560, 1440),
                 _Rect(1920, 0, 4480, 1400)),
    ])


def _rect_box_backend():
    return _Backend([
        _Monitor("Primary", True,
                 _Rect(0, 0, 1920, 1080),
                 _Rect(0, 0, 1920, 1040)),
    ])


class Bug10RealBoxTests(unittest.TestCase):
    def test_real_pymonctl_box_shape_lists_monitors(self):
        got = pw.monitors(backend=_real_pymonctl_backend())
        self.assertTrue(got["ok"], got.get("reason"))
        by_index = {m["index"]: m for m in got["monitors"]}
        self.assertEqual(
            (by_index[1]["left"], by_index[1]["top"],
             by_index[1]["width"], by_index[1]["height"]),
            (0, 0, 1920, 1080))
        self.assertEqual(
            (by_index[2]["left"], by_index[2]["top"],
             by_index[2]["width"], by_index[2]["height"]),
            (1920, 0, 2560, 1440))
        self.assertEqual(
            (by_index[1]["work_right"], by_index[1]["work_bottom"]),
            (1920, 1040))
        self.assertTrue(by_index[1]["primary"])
        self.assertFalse(by_index[2]["primary"])

    def test_rect_shaped_box_still_lists_monitors(self):
        got = pw.monitors(backend=_rect_box_backend())
        self.assertTrue(got["ok"], got.get("reason"))
        self.assertEqual(
            (got["monitors"][0]["width"], got["monitors"][0]["height"]),
            (1920, 1080))

    def test_dxcam_outputs_serve_real_pymonctl_monitors(self):
        from core.desktop import screen_capture as sc

        real_monitors = pw.monitors
        backend = _real_pymonctl_backend()
        with mock.patch(
                "core.desktop.pywinctl_wrapper.monitors",
                lambda _backend=None: real_monitors(backend=backend)):
            out = sc._DxcamBackend().outputs()
        self.assertEqual(
            [(o["index"], o["x"], o["y"], o["width"], o["height"])
             for o in out],
            [(1, 0, 0, 1920, 1080), (2, 1920, 0, 2560, 1440)])


class Bug10ScreenLookMessageTests(unittest.TestCase):
    def test_capture_failure_reports_real_error_not_headless(self):
        from core.desktop import vision as vision_mod
        from core.funnel.tools_handlers_capture_launch import (
            ToolHandlersCaptureLaunchMixin)

        field_error = (
            "Could not read the monitor list: monitors_failed: "
            "AttributeError: 'Box' object has no attribute 'right'")
        from core.funnel.tools_registry_core import (
            _funnel_dispatch_scope)

        handler = ToolHandlersCaptureLaunchMixin()
        with mock.patch.object(
                vision_mod.vision_manager, "capture_screen",
                side_effect=RuntimeError(field_error)):
            with _funnel_dispatch_scope():
                result = handler._tool_screen_look()
        self.assertIn("monitors_failed", result)
        self.assertIn("AttributeError", result)
        self.assertNotIn("headless", result.lower())


if __name__ == "__main__":
    unittest.main()
