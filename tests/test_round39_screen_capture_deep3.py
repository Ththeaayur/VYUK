import json
import os
import tempfile
import threading
import time
import unittest
from unittest import mock

import numpy as np

from core import capture_guard, skills_screen_capture, vision_exclusions
from core.desktop import screen_capture as sc

MONITORS = [
    {"index": 1, "x": 0, "y": 0, "width": 100, "height": 80,
     "primary": True},
    {"index": 2, "x": 100, "y": 0, "width": 100, "height": 80,
     "primary": False},
]


class _Backend:
    backend_name = "injected"

    def __init__(self, monitors=None, stamp=None):
        self.monitors = MONITORS if monitors is None else monitors
        self.stamp = stamp
        self.loop = None
        self.grabs = []
        self.fail_outputs = False

    def outputs(self):
        if self.fail_outputs:
            raise RuntimeError("enumeration died")
        return [dict(m) for m in self.monitors]

    def grab_frame(self, output, region):
        self.grabs.append((output, tuple(region)))
        left, top, right, bottom = region
        return np.zeros((bottom - top, right - left, 3),
                        dtype=np.uint8)

    def start_loop(self, output, region, target_fps):
        self.loop = (output, region, target_fps)

    def latest_loop_frame(self):
        if self.loop is None:
            return None
        left, top, right, bottom = self.loop[1]
        stamp = self.stamp if self.stamp is not None \
            else time.monotonic()
        return np.zeros((bottom - top, right - left, 3),
                        dtype=np.uint8), stamp

    def stop_loop(self):
        self.loop = None

    def is_loop_running(self):
        return self.loop is not None


class _Base(unittest.TestCase):
    def setUp(self):
        capture_guard.set_windows_probe(lambda: [])
        capture_guard.set_probe(lambda: (None, None))
        self.addCleanup(capture_guard.clear_windows_probe)
        self.addCleanup(capture_guard.clear_probe)
        self.addCleanup(sc.stop_capture)


class TestHugeNumberShapes(_Base):
    def test_huge_values_refuse_never_raise(self):
        be = _Backend()
        for got in (
                sc.grab(monitor="9" * 5000, backend=be),
                sc.grab(monitor=10 ** 5000, backend=be),
                sc.grab(region=(0, 0, 10 ** 5000, 10), backend=be),
                sc.grab(region=(0, 0, "9" * 5000, 10), backend=be),
                sc.grab_virtual(bbox=(0, 0, 10 ** 5000, 10),
                                backend=be)):
            self.assertFalse(got["ok"])
            self.assertLess(len(got["reason"]), 600)
        self.assertEqual(be.grabs, [])
        got = sc.collect_frames(duration_s=10 ** 5000, backend=be)
        self.assertFalse(got["ok"])
        got = sc.start_capture(target_fps="9" * 5000, backend=be)
        self.assertFalse(got["ok"])
        self.assertIn("whole number", got["reason"])

    def test_dict_region_refused_numpy_region_ok(self):
        be = _Backend()
        self.assertFalse(sc.grab(
            region={0: 0, 1: 0, 2: 10, 3: 10}, backend=be)["ok"])
        self.assertTrue(sc.grab(
            region=np.array([0, 0, 10, 10]), backend=be)["ok"])

    def test_broken_clock_refuses_not_nan_timestamp(self):
        class NanClock:
            def monotonic(self):
                return float("nan")

            def sleep(self, seconds):
                pass

        class StrClock:
            def monotonic(self):
                return "soon"

            def sleep(self, seconds):
                pass

        for clock in (NanClock(), StrClock()):
            got = sc.grab(backend=_Backend(), clock=clock)
            self.assertFalse(got["ok"])
            self.assertIn("clock", got["reason"])


class TestMonitorTableTruth(_Base):
    def test_contradictory_primary_refused(self):
        two = [dict(MONITORS[0]), dict(MONITORS[1], primary=True)]
        self.assertFalse(sc.list_monitors(
            backend=_Backend(monitors=two))["ok"])
        swapped = [dict(MONITORS[0], primary=False),
                   dict(MONITORS[1], primary=True)]
        listed = sc.list_monitors(backend=_Backend(monitors=swapped))
        self.assertFalse(listed["ok"])
        self.assertIn("primary", listed["reason"])

    def test_absurd_geometry_refused(self):
        for monitors in (
                [dict(MONITORS[0], width=10 ** 12)],
                [dict(MONITORS[0], x=-10 ** 12)],
                [dict(MONITORS[0], height=200_001)]):
            self.assertFalse(sc.list_monitors(
                backend=_Backend(monitors=monitors))["ok"])


class TestLatestFrameStaleness(_Base):
    def test_outputs_failure_stops_loop_not_serves_stale(self):
        be = _Backend()
        self.assertTrue(sc.start_capture(backend=be)["ok"])
        be.fail_outputs = True
        sc._LOOP["guard_checked_at"] = 0
        got = sc.latest_frame()
        self.assertFalse(got["ok"])
        self.assertIn("stopped", got["reason"])
        self.assertIsNone(sc._LOOP["backend"])

    def test_stamp_shapes_refused(self):
        for stamp in (-5.0, 0.0, time.monotonic() + 3600, 1e18):
            be = _Backend(stamp=stamp)
            self.assertTrue(sc.start_capture(backend=be)["ok"])
            sc._LOOP["guard_checked_at"] = time.monotonic()
            got = sc.latest_frame()
            self.assertFalse(got["ok"], stamp)
            self.assertIn("timestamp", got["reason"]
                          if stamp <= 0 else got["reason"]
                          .replace("stamped", "timestamp"))
            sc.stop_capture()


class TestGuardFailClosed(_Base):
    def test_probe_shapes_fail_closed(self):
        for probe in (lambda: "garbage", lambda: {"a": 1},
                      lambda: 123, lambda: "",
                      lambda: [("notepad",)],
                      lambda: ["garbage"]):
            capture_guard.set_windows_probe(probe)
            self.assertIsNotNone(
                capture_guard.foreground_capture_block(
                    full_screen=True), probe)

    def test_inverted_rect_still_blocks(self):
        capture_guard.set_windows_probe(
            lambda: [("1password", "Vault", (100, 100, 0, 0))])
        self.assertIsNotNone(
            capture_guard.foreground_capture_block(
                bbox=(0, 0, 50, 50)))

    def test_process_normalisation(self):
        for proc in ("1password.exe.exe", r"C:\Apps\1Password.EXE",
                     '"1password.exe"', "1password.exe."):
            self.assertIsNotNone(
                capture_guard.window_capture_block(proc, ""), proc)
        self.assertIsNone(
            capture_guard.window_capture_block("notepad.exe", "Notes"))

    def test_config_string_is_one_entry(self):
        with mock.patch.object(
                capture_guard, "_config_value",
                lambda name, default=None:
                "evilapp" if name == "capture_denylist_processes"
                else default):
            self.assertIsNotNone(
                capture_guard.window_capture_block("evilapp", ""))
            self.assertIsNone(
                capture_guard.window_capture_block("e", ""))

    def test_title_zero_width_keyword_still_blocks(self):
        self.assertIsNotNone(capture_guard.window_capture_block(
            "chrome", "1pass\u200bword vault"))


class TestPlatformOutputs(_Base):
    def _platform(self, displays, bounds=(0, 0, 200, 80)):
        class Fake:
            def list_displays(self):
                return displays

            def virtual_screen_bounds(self):
                return bounds

        return sc._PlatformBackend(Fake())

    def test_malformed_display_refused_not_dropped(self):
        be = self._platform([
            {"left": 0, "top": 0, "width": 100, "height": 80,
             "primary": True},
            {"left": "bad", "top": 0, "width": 100, "height": 80}])
        with self.assertRaises(sc.CaptureFailed):
            be.outputs()
        be = self._platform([
            {"left": 0, "top": 0, "width": 100.9, "height": 80,
             "primary": True}])
        with self.assertRaises(sc.CaptureFailed):
            be.outputs()

    def test_string_displays_refused(self):
        with self.assertRaises(sc.CaptureFailed):
            self._platform("garbage").outputs()

    def test_bounds_fallback_width_is_exclusive(self):
        outputs = self._platform(None, bounds=(0, 0, 200, 80)).outputs()
        self.assertEqual(outputs[0]["width"], 200)
        self.assertEqual(outputs[0]["height"], 80)


class TestWrapperOutputs(_Base):
    def test_ok_and_primary_truthiness(self):
        import core.desktop.pywinctl_wrapper as pw

        listed = {"ok": "false", "monitors": [
            {"index": 1, "left": 0, "top": 0, "width": 100,
             "height": 80, "primary": "false", "name": "A"}]}
        with mock.patch.object(pw, "monitors",
                               lambda backend=None: listed):
            with self.assertRaises(sc.CaptureFailed):
                sc._DxcamBackend().outputs()
        listed = {"ok": True, "monitors": [
            {"index": 1, "left": 0, "top": 0, "width": 100,
             "height": 80, "primary": "false", "name": "A"}]}
        with mock.patch.object(pw, "monitors",
                               lambda backend=None: listed):
            outputs = sc._DxcamBackend().outputs()
        self.assertFalse(outputs[0]["primary"])


class TestLoopGeneration(_Base):
    def test_old_thread_cannot_write_into_new_loop(self):
        be = sc._ImageGrabBackend()
        be._size = (100, 80)
        release = threading.Event()
        calls = []

        def fake_grab(output, region):
            calls.append(output)
            if len(calls) == 1:
                release.wait(10)
                return np.full((80, 100, 3), 7, dtype=np.uint8)
            raise RuntimeError("grab failing")

        be.grab_frame = fake_grab
        self.assertTrue(sc.start_capture(
            backend=be, target_fps=240)["ok"])
        time.sleep(0.2)
        stopped = sc.stop_capture()
        self.assertFalse(stopped["ok"])
        self.assertTrue(sc.start_capture(
            backend=be, target_fps=240)["ok"])
        time.sleep(0.2)
        release.set()
        time.sleep(0.4)
        sc._LOOP["guard_checked_at"] = time.monotonic()
        got = sc.latest_frame()
        self.assertFalse(got["ok"], got.get("reason"))
        sc.stop_capture()

    def test_half_started_loop_cleaned_up(self):
        class Orphan(_Backend):
            def __init__(self):
                super().__init__()
                self.running = False

            def start_loop(self, output, region, target_fps):
                self.running = True
                raise RuntimeError("half started")

            def stop_loop(self):
                self.running = False

            def is_loop_running(self):
                return self.running

        be = Orphan()
        got = sc.start_capture(backend=be)
        self.assertFalse(got["ok"])
        self.assertFalse(be.running)


class TestSpanInjected(_Base):
    def test_span_uses_injected_grab_virtual(self):
        class Span(_Backend):
            def grab_virtual(self, bbox):
                left, top, right, bottom = bbox
                return np.zeros((bottom - top, right - left, 3),
                                dtype=np.uint8)

        got = sc.grab_virtual(bbox=(50, 0, 150, 80), backend=Span())
        self.assertTrue(got["ok"], got["reason"])
        self.assertEqual(got["backend"], "injected")

    def test_span_unknown_engine_refused_not_real_grab(self):
        got = sc.grab_virtual(bbox=(50, 0, 150, 80),
                              backend=_Backend())
        self.assertFalse(got["ok"])
        self.assertIn("different engine", got["reason"])

    def test_block_reason_shape_fail_closed(self):
        with mock.patch.object(
                capture_guard, "foreground_capture_block",
                lambda full_screen=False, bbox=None: True):
            got = sc.grab(backend=_Backend())
        self.assertFalse(got["ok"])
        self.assertIsInstance(got["reason"], str)
        self.assertIn("denylist", got["reason"])


class TestVisionExclusions(_Base):
    def test_string_processes_is_one_entry(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "vision_exclusions.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump({"processes": "slack",
                           "title_keywords": "payroll",
                           "regions": [[0, 0, 10, 10]]}, handle)
            rules = vision_exclusions.load_exclusions(path)
        self.assertEqual(rules["processes"], ["slack"])
        self.assertIsNotNone(vision_exclusions.user_exclusion_block(
            "slack.exe", "", None, rules))
        self.assertIsNotNone(vision_exclusions.user_exclusion_block(
            "chrome", "Payroll page", None, rules))

    def test_malformed_region_fails_closed(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "vision_exclusions.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump({"regions": [[0, 0, -10, 10]]}, handle)
            rules = vision_exclusions.load_exclusions(path)
        self.assertTrue(rules["malformed_entries"])
        self.assertIsNotNone(vision_exclusions.user_exclusion_block(
            "chrome", "News", (0, 0, 5, 5), rules))

    def test_block_shapes_never_crash(self):
        rules = {"processes": ["slack"], "title_keywords": [],
                 "regions": []}
        self.assertIsNotNone(vision_exclusions.user_exclusion_block(
            123, None, "garbage", rules))
        self.assertIsNone(vision_exclusions.user_exclusion_block(
            123, None, None, rules))


class TestScreenshotDestination(_Base):
    def test_broken_symlink_not_followed(self):
        with tempfile.TemporaryDirectory() as td:
            link = os.path.join(td, "shot.png")
            os.symlink(os.path.join(td, "outside.png"), link)
            dest = skills_screen_capture._destination(link, "region")
            self.assertEqual(dest.name, "shot_1.png")

    def test_directory_destination_refused(self):
        with tempfile.TemporaryDirectory() as td:
            dest = skills_screen_capture._destination(td, "region")
            self.assertIsInstance(dest, str)
            self.assertIn("folder", dest)

    def test_coerce_shapes(self):
        for bad in (float("inf"), float("nan"), 1.9, True, None,
                    "9" * 5000, 10 ** 5000):
            got = skills_screen_capture._coerce_int(bad, "x")
            self.assertIsInstance(got, str, bad)
        self.assertEqual(
            skills_screen_capture._coerce_int("12", "x"), 12)
        self.assertEqual(
            skills_screen_capture._coerce_int(12.0, "x"), 12)

    def test_capture_allowed_truthiness(self):
        with mock.patch.object(
                capture_guard, "ensure_capture_allowed",
                lambda kind: ("false", "not confirmed")):
            refused = skills_screen_capture._capture_allowed()
        self.assertIsNotNone(refused)
        self.assertIn("not confirmed", refused)


if __name__ == "__main__":
    unittest.main()
