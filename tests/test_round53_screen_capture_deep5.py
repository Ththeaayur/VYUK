import json
import os
import tempfile
import time
import unittest
from unittest import mock

import numpy as np

from core import capture_guard, vision_exclusions
from core.desktop import screen_capture as sc

MONITORS = [
    {"index": 1, "x": 0, "y": 0, "width": 100, "height": 80,
     "primary": True},
    {"index": 2, "x": 100, "y": 0, "width": 100, "height": 80,
     "primary": False},
]


class _Backend:
    backend_name = "injected"

    def __init__(self, monitors=None):
        self.monitors = monitors or MONITORS
        self.loop = False

    def outputs(self):
        return [dict(m) for m in self.monitors]

    def grab_frame(self, output, region):
        return np.zeros((region[3] - region[1],
                         region[2] - region[0], 3), dtype=np.uint8)

    def start_loop(self, output, region, target_fps):
        self.loop = True

    def latest_loop_frame(self):
        return np.zeros((80, 100, 3), dtype=np.uint8), \
            time.monotonic()

    def stop_loop(self):
        self.loop = False

    def is_loop_running(self):
        return self.loop


class _Base(unittest.TestCase):
    def setUp(self):
        capture_guard.set_windows_probe(lambda: [])
        capture_guard.set_probe(lambda: ("chrome", "News"))
        self.addCleanup(capture_guard.clear_windows_probe)
        self.addCleanup(capture_guard.clear_probe)
        self.addCleanup(sc.stop_capture)
        self.addCleanup(capture_guard.note_new_session)


class TestCorruptExclusionFile(_Base):
    def test_corrupt_file_refuses_missing_file_proceeds(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "vision_exclusions.json")
            rules = vision_exclusions.load_exclusions(path)
            self.assertFalse(rules["malformed_entries"])
            self.assertIsNone(vision_exclusions.user_exclusion_block(
                "slack", "Chat", None, rules))
            for body in ('{"processes": ["slack"], "title_keyw',
                         '["slack"]', '"slack"', '{bad json'):
                with open(path, "w", encoding="utf-8") as handle:
                    handle.write(body)
                rules = vision_exclusions.load_exclusions(path)
                self.assertTrue(rules["malformed_entries"], body)
                self.assertIsNotNone(
                    vision_exclusions.user_exclusion_block(
                        "chrome", "News", None, rules), body)

    def test_symlink_and_oversized_and_entry_flood_refuse(self):
        with tempfile.TemporaryDirectory() as td:
            target = os.path.join(td, "real.json")
            with open(target, "w", encoding="utf-8") as handle:
                json.dump({"processes": ["slack"]}, handle)
            link = os.path.join(td, "vision_exclusions.json")
            os.symlink(target, link)
            rules = vision_exclusions.load_exclusions(link)
            self.assertTrue(rules["malformed_entries"])
            big = os.path.join(td, "big.json")
            with open(big, "w", encoding="utf-8") as handle:
                json.dump({"processes": ["x" * 600]}, handle)
            rules = vision_exclusions.load_exclusions(big)
            self.assertTrue(rules["malformed_entries"])
            flood = os.path.join(td, "flood.json")
            with open(flood, "w", encoding="utf-8") as handle:
                json.dump({"processes": ["app%d" % i
                                         for i in range(1001)]},
                          handle)
            rules = vision_exclusions.load_exclusions(flood)
            self.assertTrue(rules["malformed_entries"])
            self.assertIsNotNone(
                vision_exclusions.user_exclusion_block(
                    "chrome", "News", None,
                    {"processes": ["app"] * 1001,
                     "title_keywords": [], "regions": []}))

    def test_corrupt_file_blocks_grab(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "vision_exclusions.json")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write('{"processes": ["slack"]')
            rules = vision_exclusions.load_exclusions(path)
            with mock.patch.object(
                    vision_exclusions, "load_exclusions",
                    lambda path=None: rules):
                got = sc.grab(backend=_Backend())
            self.assertFalse(got["ok"])
            self.assertIn("exclusion", got["reason"])


class TestSeparatorEvasion(_Base):
    def test_spaced_and_punctuated_titles_block(self):
        for title in ("B a n k login", "b.a.n.k login",
                      "pass word manager", "in cognito",
                      "private-window", "1 password",
                      "authentica tor", "online-bank-ing"):
            self.assertIsNotNone(
                capture_guard.window_capture_block(
                    "chrome", title), title)
        for title in ("News", "Weather today", "Code review"):
            self.assertIsNone(
                capture_guard.window_capture_block(
                    "chrome", title), title)

    def test_user_keyword_separator_evasion_blocks(self):
        rules = {"processes": [], "title_keywords": ["payroll"],
                 "regions": []}
        for title in ("Pay Roll Q3", "pay-roll", "p.a.y.r.o.l.l"):
            self.assertIsNotNone(
                vision_exclusions.user_exclusion_block(
                    "chrome", title, None, rules), title)
        self.assertIsNone(vision_exclusions.user_exclusion_block(
            "chrome", "Payday loans", None, rules))


class TestUnknownCaptureKind(_Base):
    def test_unknown_kind_refused_even_pre_allowed(self):
        with mock.patch.object(capture_guard, "capture_policy",
                               lambda: "pre-allowed"):
            allowed, why = capture_guard.ensure_capture_allowed(
                "banana")
            self.assertFalse(allowed)
            self.assertIn("does not recognise", why)
            allowed, _why = capture_guard.ensure_capture_allowed(
                "screenshot_save")
            self.assertTrue(allowed)

    def test_kind_variants_normalise_to_durable_check(self):
        with mock.patch.object(capture_guard, "capture_policy",
                               lambda: "pre-allowed"):
            allowed, why = capture_guard.ensure_capture_allowed(
                "screenshot-save")
            self.assertIn(allowed, (True, False))
            if not allowed:
                self.assertNotIn("does not recognise", why)
        capture_guard.note_capture_started("screenshot-save")
        self.assertTrue(
            capture_guard.is_capture_active("screenshot_save"))
        capture_guard.note_capture_ended("Screenshot Save")
        self.assertFalse(
            capture_guard.is_capture_active("screenshot_save"))


class TestLoopOrphanTracking(_Base):
    def test_stop_failure_keeps_loop_tracked_for_retry(self):
        class Stuck(_Backend):
            def __init__(self):
                super().__init__()
                self.stuck = True

            def stop_loop(self):
                if self.stuck:
                    raise RuntimeError(
                        "thread stuck \u202e" + "y" * 400)
                self.loop = False

        be = Stuck()
        self.assertTrue(sc.start_capture(backend=be)["ok"])
        stopped = sc.stop_capture()
        self.assertFalse(stopped["ok"])
        self.assertNotIn("\u202e", stopped["reason"])
        self.assertLessEqual(len(stopped["reason"]), 500)
        self.assertIn("stays tracked", stopped["reason"])
        be.stuck = False
        self.assertTrue(sc.stop_capture()["ok"])
        self.assertFalse(be.loop)

    def test_half_start_cleanup_failure_stays_tracked(self):
        class Orphan(_Backend):
            def __init__(self):
                super().__init__()
                self.stuck = True

            def start_loop(self, output, region, target_fps):
                self.loop = True
                raise RuntimeError("half started")

            def stop_loop(self):
                if self.stuck:
                    raise RuntimeError("cannot stop")
                self.loop = False

        be = Orphan()
        got = sc.start_capture(backend=be)
        self.assertFalse(got["ok"])
        self.assertIn("stays tracked", got["reason"])
        be.stuck = False
        self.assertTrue(sc.stop_capture()["ok"])
        self.assertFalse(be.loop)

    def test_dead_loop_does_not_block_new_start(self):
        be = _Backend()
        self.assertTrue(sc.start_capture(backend=be)["ok"])
        be.loop = False
        got = sc.start_capture(backend=_Backend())
        self.assertTrue(got["ok"], got["reason"])

    def test_resized_monitor_stops_loop_instead_of_serving(self):
        be = _Backend()
        self.assertTrue(sc.start_capture(backend=be)["ok"])
        be.monitors = [{"index": 1, "x": 0, "y": 0, "width": 50,
                        "height": 40, "primary": True}]
        sc._LOOP["guard_checked_at"] = 0
        got = sc.latest_frame(backend=be)
        self.assertFalse(got["ok"])
        self.assertIn("changed size", got["reason"])
        self.assertFalse(be.loop)


class TestMonitorTableCanonical(_Base):
    def test_sparse_and_missing_primary_index_refused(self):
        for monitors in (
                [{"index": 2, "x": 0, "y": 0, "width": 100,
                  "height": 80, "primary": True}],
                [{"index": 1, "x": 0, "y": 0, "width": 100,
                  "height": 80, "primary": False},
                 {"index": 3, "x": 100, "y": 0, "width": 100,
                  "height": 80, "primary": False}]):
            listed = sc.list_monitors(backend=_Backend(monitors))
            self.assertFalse(listed["ok"], monitors)
            self.assertIn("canonical", listed["reason"])
            got = sc.grab(backend=_Backend(monitors))
            self.assertFalse(got["ok"])

    def test_monitor_flood_refused(self):
        monitors = [{"index": i + 1, "x": i * 100, "y": 0,
                     "width": 100, "height": 80,
                     "primary": i == 0} for i in range(5000)]
        listed = sc.list_monitors(backend=_Backend(monitors))
        self.assertFalse(listed["ok"])
        self.assertIn("believable", listed["reason"])


class TestEchoAndBounds(_Base):
    def test_block_reason_echo_strips_hidden_characters(self):
        evil = "bank News \u202eforged\ncapture allowed " + "x" * 200
        reason = capture_guard.window_capture_block("chrome", evil)
        self.assertIsNotNone(reason)
        self.assertNotIn("\u202e", reason)
        self.assertNotIn("\n", reason)

    def test_short_repr_bounds_huge_containers(self):
        shown = sc._short_repr(list(range(2000000)))
        self.assertIn("2000000 items", shown)
        got = sc.grab(monitor=1, region=list(range(100000)),
                      backend=_Backend())
        self.assertFalse(got["ok"])
        self.assertLessEqual(len(got["reason"]), 500)

    def test_denylist_additions_bounded(self):
        additions = capture_guard._denylist_additions(
            ["app%d" % i for i in range(5000)])
        self.assertLessEqual(len(additions), 1000)
        long_entry = capture_guard._denylist_additions(
            ["k" * 5000])
        self.assertTrue(all(len(e) <= 500 for e in long_entry))


class TestImageGrabFallback(_Base):
    def _fake_grab(self, seen):
        class FakeGrab:
            @staticmethod
            def grab(*args, **kwargs):
                seen.append(kwargs)
                if "all_screens" in kwargs:
                    raise TypeError("no all_screens keyword")
                from PIL import Image

                box = kwargs.get("bbox")
                size = (box[2] - box[0], box[3] - box[1])
                return Image.new("RGB", size, (10, 20, 30))

        return FakeGrab

    def test_plain_fallback_refused_off_primary(self):
        seen = []
        backend = sc._ImageGrabBackend()
        with mock.patch.object(sc, "_is_windows", lambda: True), \
                mock.patch(
                    "core.desktop.pywinctl_wrapper.monitors",
                    lambda backend=None: {"ok": True, "monitors": [
                        {"index": 1, "left": 0, "top": 0,
                         "width": 100, "height": 80,
                         "primary": True, "name": "a"},
                        {"index": 2, "left": 100, "top": 0,
                         "width": 100, "height": 80,
                         "primary": False, "name": "b"}]}), \
                mock.patch.object(sc, "_imagegrab_module",
                                  lambda: self._fake_grab(seen)):
            with self.assertRaises(sc.CaptureFailed):
                backend.grab_frame(2, (0, 0, 100, 80))
            frame = backend.grab_frame(1, (0, 0, 50, 40))
            self.assertEqual(frame.shape, (40, 50, 3))

    def test_plain_fallback_refused_when_primary_offset(self):
        seen = []
        backend = sc._ImageGrabBackend()
        with mock.patch.object(sc, "_is_windows", lambda: True), \
                mock.patch(
                    "core.desktop.pywinctl_wrapper.monitors",
                    lambda backend=None: {"ok": True, "monitors": [
                        {"index": 1, "left": 100, "top": 0,
                         "width": 100, "height": 80,
                         "primary": True, "name": "a"},
                        {"index": 2, "left": 0, "top": 0,
                         "width": 100, "height": 80,
                         "primary": False, "name": "b"}]}), \
                mock.patch.object(sc, "_imagegrab_module",
                                  lambda: self._fake_grab(seen)):
            with self.assertRaises(sc.CaptureFailed):
                backend.grab_frame(1, (0, 0, 50, 40))


if __name__ == "__main__":
    unittest.main()
