import os
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np

from core import capture_guard
from core.desktop import cursor_geometry as cg
from core.desktop import screen_capture as sc

TREE = Path(__file__).resolve().parent.parent
_ADDED = []


def setUpModule():
    for key, path in (
        ("voice_assistant", str(TREE)),
        ("voice_assistant.core", str(TREE / "core")),
        ("voice_assistant.gui", str(TREE / "gui")),
    ):
        if key not in sys.modules:
            pkg = types.ModuleType(key)
            pkg.__path__ = [path]
            sys.modules[key] = pkg
            _ADDED.append(key)


def tearDownModule():
    for key in _ADDED:
        sys.modules.pop(key, None)
    _ADDED.clear()


LAYOUTS = {
    "negative_left_portrait": [
        {"index": 1, "x": 0, "y": 0, "width": 1920, "height": 1080,
         "primary": True},
        {"index": 2, "x": -1080, "y": -400, "width": 1080,
         "height": 1920, "primary": False},
    ],
    "right_portrait_offset": [
        {"index": 1, "x": 0, "y": 0, "width": 1920, "height": 1080,
         "primary": True},
        {"index": 2, "x": 1920, "y": -400, "width": 1080,
         "height": 1920, "primary": False},
    ],
    "ultrawide_plus_4k": [
        {"index": 1, "x": 0, "y": 0, "width": 5120, "height": 1440,
         "primary": True},
        {"index": 2, "x": 5120, "y": -720, "width": 3840,
         "height": 2160, "primary": False},
    ],
    "stacked": [
        {"index": 1, "x": 0, "y": 1080, "width": 1920, "height": 1080,
         "primary": True},
        {"index": 2, "x": 240, "y": 0, "width": 1920, "height": 1080,
         "primary": False},
    ],
}


class _Backend:
    backend_name = "dxcam"

    def __init__(self, monitors):
        self.monitors = monitors
        self.grabs = []

    def outputs(self):
        return [dict(m) for m in self.monitors]

    def grab_frame(self, output, region):
        self.grabs.append((output, region))
        left, top, right, bottom = region
        return np.zeros((bottom - top, right - left, 3),
                        dtype=np.uint8)


class _ImageGrabFake:
    backend_name = "imagegrab"
    calls = []

    def grab_virtual(self, bbox):
        _ImageGrabFake.calls.append(bbox)
        left, top, right, bottom = bbox
        return np.zeros((bottom - top, right - left, 3),
                        dtype=np.uint8)


class CaptureGeometryTests(unittest.TestCase):
    def setUp(self):
        capture_guard.set_windows_probe(lambda: [])
        self.addCleanup(capture_guard.clear_windows_probe)
        _ImageGrabFake.calls = []

    def grab(self, monitors, bbox):
        backend = _Backend(monitors)
        with mock.patch.object(sc, "_ImageGrabBackend",
                               _ImageGrabFake), \
                mock.patch.object(sc, "_imagegrab_module",
                                  return_value=object()):
            result = sc.grab_virtual(bbox, backend=backend)
        return backend, result

    def test_dead_zone_only_bbox_refused(self):
        backend, result = self.grab(
            LAYOUTS["right_portrait_offset"], (0, -400, 500, -100))
        self.assertFalse(result["ok"])
        self.assertIn("not on any monitor", result["reason"])
        self.assertEqual(backend.grabs, [])
        self.assertEqual(_ImageGrabFake.calls, [])

    def test_single_monitor_spill_routes_virtual(self):
        backend, result = self.grab(
            LAYOUTS["right_portrait_offset"], (100, 1000, 500, 1300))
        self.assertTrue(result["ok"], result["reason"])
        self.assertEqual(backend.grabs, [])
        self.assertEqual(_ImageGrabFake.calls, [(100, 1000, 500, 1300)])
        self.assertIsNone(result["monitor"])
        self.assertEqual(result["region"], (100, 1000, 500, 1300))

    def test_negative_monitor_contained_region(self):
        backend, result = self.grab(
            LAYOUTS["negative_left_portrait"],
            (-1000, -300, -100, 1400))
        self.assertTrue(result["ok"], result["reason"])
        self.assertEqual(backend.grabs, [(2, (80, 100, 980, 1800))])
        self.assertEqual(result["monitor"], 2)

    def test_spanning_monitors_routes_virtual(self):
        backend, result = self.grab(
            LAYOUTS["ultrawide_plus_4k"], (5000, 0, 5300, 500))
        self.assertTrue(result["ok"], result["reason"])
        self.assertEqual(backend.grabs, [])
        self.assertEqual(_ImageGrabFake.calls, [(5000, 0, 5300, 500)])

    def test_stacked_contained_and_dead_corner(self):
        backend, result = self.grab(
            LAYOUTS["stacked"], (300, 100, 900, 500))
        self.assertTrue(result["ok"], result["reason"])
        self.assertEqual(backend.grabs, [(2, (60, 100, 660, 500))])
        backend, result = self.grab(
            LAYOUTS["stacked"], (0, 0, 200, 200))
        self.assertFalse(result["ok"])
        self.assertIn("not on any monitor", result["reason"])

    def test_whole_desktop_still_grabs_bounds(self):
        backend = _Backend(LAYOUTS["right_portrait_offset"])
        with mock.patch.object(sc, "_ImageGrabBackend",
                               _ImageGrabFake), \
                mock.patch.object(sc, "_imagegrab_module",
                                  return_value=object()):
            result = sc.grab_virtual(None, backend=backend)
        self.assertTrue(result["ok"], result["reason"])
        self.assertEqual(_ImageGrabFake.calls,
                         [(0, -400, 3000, 1520)])


class CursorBoundsTests(unittest.TestCase):
    def test_fallback_bounds_are_inclusive(self):
        with mock.patch.object(cg, "_routed_backend",
                               return_value=None), \
                mock.patch.object(cg, "_is_windows",
                                  return_value=False), \
                mock.patch(
                    "core.desktop.screen_capture"
                    ".virtual_screen_bounds",
                    return_value=(-1920, -200, 1920, 1080)):
            self.assertEqual(cg._virtual_bounds(),
                             (-1920, -200, 1919, 1079))
            self.assertEqual(cg._fence_point(5000, 5000),
                             (1919, 1079))
            self.assertEqual(cg._fence_point(-5000, -5000),
                             (-1920, -200))


class OrbGeometryTests(unittest.TestCase):
    def setUp(self):
        import gui.mini_orb as orb

        self.orb = orb

    def test_clamp_into_nearest_screen_negative(self):
        rects = [(0, 0, 1920, 1080), (-1080, -400, 1080, 1920)]
        self.assertEqual(
            self.orb.clamp_orb_pos((-5000, -5000), rects),
            (-1080, -400))
        self.assertEqual(
            self.orb.clamp_orb_pos((5000, 5000), rects),
            (1920 - 92, 1080 - 92))

    def test_clamp_mixed_dpi_logical_rects(self):
        rects = [(0, 0, 1920, 1080), (1920, 0, 1280, 720)]
        self.assertEqual(
            self.orb.clamp_orb_pos((3150, 700), rects),
            (1920 + 1280 - 92, 720 - 92))

    def test_clamp_screen_smaller_than_orb(self):
        self.assertEqual(
            self.orb.clamp_orb_pos((500, 500), [(10, 20, 60, 60)]),
            (10, 20))

    def test_visible_fraction_edges(self):
        rects = [(0, 0, 1920, 1080), (1920, -400, 1080, 1920)]
        self.assertEqual(
            self.orb.orb_visible_fraction((100, 100), rects), 1.0)
        self.assertEqual(
            self.orb.orb_visible_fraction((-92, 0), rects), 0.0)
        self.assertAlmostEqual(
            self.orb.orb_visible_fraction((-46, 0), rects), 0.5)
        self.assertAlmostEqual(
            self.orb.orb_visible_fraction((1874, 100), rects), 1.0)

    def test_heal_after_monitor_unplug(self):
        from PySide6.QtCore import QPoint

        rects = [(0, 0, 1920, 1080)]
        moved = []
        persisted = []

        class FakeOrb:
            def __init__(self):
                self._pos = QPoint(2500, 300)

            def pos(self):
                return self._pos

            def move(self, point):
                self._pos = point
                moved.append((point.x(), point.y()))

            def _screen_rects(self):
                return rects

        with mock.patch.object(
                self.orb, "qsettings_set_noted",
                lambda key, value: persisted.append(
                    (key, value.x(), value.y()))):
            self.orb.MiniOrb._heal_position(FakeOrb())
        self.assertEqual(moved, [(1920 - 92, 300)])
        self.assertEqual(persisted,
                         [("mini_orb/pos", 1920 - 92, 300)])

    def test_heal_leaves_visible_orb_alone(self):
        from PySide6.QtCore import QPoint

        class FakeOrb:
            def pos(self):
                return QPoint(-40, 100)

            def move(self, point):
                raise AssertionError("visible orb must not move")

            def _screen_rects(self):
                return [(0, 0, 1920, 1080)]

        self.orb.MiniOrb._heal_position(FakeOrb())


if __name__ == "__main__":
    unittest.main()
