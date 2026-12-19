import unittest
from unittest import mock

import numpy as np

from core import capture_guard
from core.desktop import screen_capture as sc

MONITORS = [
    {"index": 1, "x": 0, "y": 0, "width": 1920, "height": 1080,
     "primary": True},
    {"index": 2, "x": 1920, "y": 200, "width": 1280, "height": 1024,
     "primary": False},
]


class _Clock:
    def __init__(self):
        self.t = 1000.0

    def monotonic(self):
        return self.t

    def sleep(self, seconds):
        self.t += seconds


class _Backend:
    backend_name = "imagegrab"

    def __init__(self, monitors=None, frame=None, stamp=1000.0,
                 clock=None):
        self.monitors = MONITORS if monitors is None else monitors
        self.frame = frame
        self.stamp = stamp
        self.clock = clock
        self.loop = None
        self.grabs = []

    def outputs(self):
        return [dict(m) for m in self.monitors]

    def _fresh(self, width, height):
        return np.zeros((height, width, 3), dtype=np.uint8)

    def grab_frame(self, output, region):
        self.grabs.append((output, region))
        if self.frame is not None:
            return self.frame
        left, top, right, bottom = region
        return self._fresh(right - left, bottom - top)

    def grab_virtual(self, bbox):
        self.grabs.append(("virtual", bbox))
        left, top, right, bottom = bbox
        return self._fresh(right - left, bottom - top)

    def start_loop(self, output, region, target_fps):
        self.loop = (output, region, target_fps)

    def latest_loop_frame(self):
        if self.loop is None:
            return None
        left, top, right, bottom = self.loop[1]
        stamp = self.clock.monotonic() if self.clock else self.stamp
        return self._fresh(right - left, bottom - top), stamp

    def stop_loop(self):
        self.loop = None

    def is_loop_running(self):
        return self.loop is not None


class _Base(unittest.TestCase):
    def setUp(self):
        capture_guard.set_windows_probe(lambda: [])
        self.addCleanup(capture_guard.clear_windows_probe)
        self.addCleanup(capture_guard.clear_probe)
        self.addCleanup(sc.stop_capture)


class TestRegionCoverage(_Base):
    def test_partial_gap_region_refused_not_padded(self):
        be = _Backend()
        got = sc.grab_virtual((1900, 0, 2000, 100), backend=be)
        self.assertFalse(got["ok"])
        self.assertIsNone(got["frame"])
        self.assertIn("gap between displays", got["reason"])
        self.assertEqual(be.grabs, [])

    def test_region_fully_covered_by_two_monitors_ok(self):
        be = _Backend()
        got = sc.grab_virtual((1900, 200, 2000, 300), backend=be)
        self.assertTrue(got["ok"], got["reason"])
        self.assertEqual((got["width"], got["height"]), (100, 100))


class TestShapes(_Base):
    def test_start_fps_shapes_refused_never_crash(self):
        for bad in (True, 30.9, float("inf"), float("nan"), None):
            got = sc.start_capture(target_fps=bad, backend=_Backend())
            self.assertFalse(got["ok"], bad)
            self.assertIn("whole number", got["reason"])

    def test_collect_bounds_shapes_refused(self):
        for kwargs in ({"target_fps": 30.9}, {"target_fps": True},
                       {"max_frames": 2.5}, {"max_frames": True},
                       {"duration_s": float("nan")},
                       {"duration_s": float("inf")}):
            got = sc.collect_frames(backend=_Backend(),
                                    clock=_Clock(), **kwargs)
            self.assertFalse(got["ok"], kwargs)
            self.assertEqual(got["count"], 0)

    def test_non_uint8_frame_refused_not_wrapped(self):
        for frame in (np.full((10, 10, 3), 300.0),
                      np.full((10, 10, 3), -5, dtype=np.int64),
                      np.ones((10, 10, 3), dtype=bool)):
            be = _Backend(frame=frame)
            got = sc.grab(monitor=1, region=(0, 0, 10, 10),
                          backend=be)
            self.assertFalse(got["ok"], frame.dtype)
            self.assertIn("uint8", got["reason"])
            with self.assertRaises(ValueError):
                sc.frame_to_pil(frame)

    def test_monitor_index_zero_and_primary_string_refused(self):
        be = _Backend(monitors=[{"index": 0, "x": 0, "y": 0,
                                 "width": 100, "height": 100,
                                 "primary": "false"}])
        self.assertFalse(sc.list_monitors(backend=be)["ok"])
        self.assertFalse(sc.grab(monitor=0, backend=be)["ok"])
        self.assertEqual(be.grabs, [])

    def test_empty_monitor_list_is_failure(self):
        listed = sc.list_monitors(backend=_Backend(monitors=[]))
        self.assertFalse(listed["ok"])
        self.assertEqual(listed["monitors"], [])
        self.assertIn("no monitors", listed["reason"])

    def test_latest_stamp_shapes_refused_never_crash(self):
        for stamp in ("x", None, True, float("nan"), float("inf")):
            be = _Backend(stamp=stamp)
            self.assertTrue(sc.start_capture(backend=be)["ok"])
            got = sc.latest_frame()
            self.assertFalse(got["ok"], stamp)
            self.assertIn("timestamp", got["reason"])
            sc.stop_capture()

    def test_latest_malformed_tuple_refused(self):
        be = _Backend()
        be.latest_loop_frame = lambda: ("only",)
        self.assertTrue(sc.start_capture(backend=be)["ok"])
        self.assertFalse(sc.latest_frame()["ok"])


class TestCollectHonesty(_Base):
    def test_zero_frames_is_failure_with_reason(self):
        be = _Backend()
        be.latest_loop_frame = lambda: None
        got = sc.collect_frames(duration_s=0.5, target_fps=10,
                                backend=be, clock=_Clock())
        self.assertFalse(got["ok"])
        self.assertEqual(got["count"], 0)
        self.assertIn("no frame buffered", got["reason"])

    def test_duration_reports_elapsed_not_requested(self):
        clock = _Clock()
        be = _Backend(clock=clock)
        got = sc.collect_frames(duration_s=60.0, target_fps=10,
                                max_frames=3, backend=be, clock=clock)
        self.assertTrue(got["ok"], got["reason"])
        self.assertEqual(got["count"], 3)
        self.assertLess(got["duration_s"], 1.0)


class TestSensitiveGating(_Base):
    def test_guard_exception_fails_closed(self):
        with mock.patch.object(
                capture_guard, "foreground_capture_block",
                side_effect=RuntimeError("boom")):
            got = sc.grab(monitor=1, region=(0, 0, 10, 10),
                          backend=_Backend())
        self.assertFalse(got["ok"])
        self.assertIn("could not check", got["reason"])

    def test_enumeration_unavailable_fails_closed_for_region(self):
        capture_guard.set_probe(lambda: ("notepad", "notes"))
        capture_guard.set_windows_probe(lambda: None)
        blocked = capture_guard.foreground_capture_block(
            bbox=(1920, 200, 2200, 500))
        self.assertIsNotNone(blocked)
        self.assertIn("could not tell which windows", blocked)

    def test_foreground_only_check_still_proceeds(self):
        capture_guard.set_probe(lambda: ("notepad", "notes"))
        capture_guard.set_windows_probe(lambda: None)
        self.assertIsNone(capture_guard.foreground_capture_block())


class TestPlatformOutputs(_Base):
    def test_outputs_canonical_primary_first_one_based(self):
        from PIL import Image

        class Stub:
            name = "darwin"

            def list_displays(self):
                return [
                    {"index": 0, "left": 1920, "top": 0,
                     "width": 1280, "height": 1024,
                     "primary": False},
                    {"index": 1, "left": 0, "top": 0,
                     "width": 1920, "height": 1080,
                     "primary": True},
                ]

            def virtual_screen_bounds(self):
                return (0, 0, 3199, 1079)

            def capture_native_image(self, full_screen=False):
                return Image.new("RGB", (3200, 1080)), {}

        be = sc._PlatformBackend(Stub())
        outputs = be.outputs()
        self.assertEqual([o["index"] for o in outputs], [1, 2])
        self.assertTrue(outputs[0]["primary"])
        self.assertEqual(outputs[0]["x"], 0)
        got = sc.grab(backend=be)
        self.assertTrue(got["ok"], got["reason"])
        self.assertEqual(got["monitor"], 1)
        self.assertEqual((got["width"], got["height"]), (1920, 1080))


if __name__ == "__main__":
    unittest.main()
