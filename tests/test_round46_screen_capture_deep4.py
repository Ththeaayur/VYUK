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

    def __init__(self, stamp=None, flip=None):
        self.stamp = stamp
        self.flip = flip
        self.loop = False

    def outputs(self):
        return [dict(m) for m in MONITORS]

    def grab_frame(self, output, region):
        if self.flip is not None:
            self.flip()
        return np.zeros((region[3] - region[1],
                         region[2] - region[0], 3), dtype=np.uint8)

    def start_loop(self, output, region, target_fps):
        self.loop = True

    def latest_loop_frame(self):
        stamp = self.stamp if self.stamp is not None \
            else time.monotonic()
        return np.zeros((80, 100, 3), dtype=np.uint8), stamp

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


class TestUnidentifiedWindow(_Base):
    def test_unidentified_visible_window_blocks_full_screen(self):
        for entry in ((None, None, (0, 0, 100, 80)),
                      (123, 456, (0, 0, 100, 80)),
                      (None, "", (0, 0, 100, 80)),
                      {"process": 123, "title": None}):
            capture_guard.set_windows_probe(
                lambda entry=entry: [entry])
            self.assertIsNotNone(
                capture_guard.foreground_capture_block(
                    full_screen=True), entry)
            self.assertIsNotNone(
                capture_guard.foreground_capture_block(
                    bbox=(0, 0, 50, 50)), entry)

    def test_unidentified_off_region_does_not_block(self):
        capture_guard.set_windows_probe(
            lambda: [(None, None, (500, 500, 600, 600))])
        self.assertIsNone(capture_guard.foreground_capture_block(
            bbox=(0, 0, 50, 50)))

    def test_identified_window_still_proceeds(self):
        capture_guard.set_windows_probe(
            lambda: [("chrome", None, (0, 0, 100, 80)),
                     (None, "Notes", (0, 0, 100, 80))])
        self.assertIsNone(capture_guard.foreground_capture_block(
            full_screen=True))


class TestBboxShapes(_Base):
    def test_inverted_bbox_still_checks_overlap(self):
        capture_guard.set_windows_probe(
            lambda: [("1password", "Vault", (0, 0, 100, 100))])
        for bbox in ((50, 50, 0, 0), (100, 100, 0, 0),
                     ("a", "b", "c", "d"),
                     (0, 0, float("nan"), 10), [0, 0, 50]):
            self.assertIsNotNone(
                capture_guard.foreground_capture_block(bbox=bbox),
                bbox)


class TestEvasionFolding(_Base):
    def test_homoglyph_and_combining_titles_block(self):
        for title in ("1p\u0430ssword", "incognit\u043e",
                      "bank\u0301", "B\u0430nk login",
                      "passw\u043erd manager"):
            self.assertIsNotNone(
                capture_guard.window_capture_block("chrome", title),
                title)

    def test_process_variants_block(self):
        for proc in ("bitwarden-desktop", "authy-desktop",
                     "proton-pass", "1Password8",
                     "keeper-password-manager", "1password (1)",
                     "enpass_beta"):
            self.assertIsNotNone(
                capture_guard.window_capture_block(proc, ""), proc)
        for proc in ("notepad", "keepassxc-helper-app",
                     "authenticator-app"):
            blocked = capture_guard.window_capture_block(proc, "")
            if proc == "keepassxc-helper-app":
                self.assertIsNotNone(blocked)
            elif proc == "authenticator-app":
                self.assertIsNone(blocked)
            else:
                self.assertIsNone(blocked)


class TestConfigStatusShapes(_Base):
    def test_status_never_crashes_on_config_shapes(self):
        for cfg in (123, {"evil": 1}, b"evil", ["evil", 5]):
            with mock.patch.object(
                    capture_guard, "_config_value",
                    lambda name, default=None, cfg=cfg:
                    cfg if name == "capture_denylist_processes"
                    else default):
                status = capture_guard.denylist_config_status()
            self.assertTrue(status["defaults_intact"])
            self.assertTrue(all(
                isinstance(e, str)
                for e in status["configured_processes"]))


class TestUserExclusionsEveryWindow(_Base):
    def _rules(self):
        return {"processes": ["slack"],
                "title_keywords": ["payroll"], "regions": [],
                "malformed_entries": False}

    def test_excluded_non_foreground_window_blocks_region(self):
        capture_guard.set_windows_probe(lambda: [
            ("chrome", "News", (0, 0, 100, 80)),
            ("slack", "Chat", (100, 0, 200, 80))])
        with mock.patch.object(
                vision_exclusions, "load_exclusions",
                lambda path=None: self._rules()):
            got = sc.grab(monitor=2, backend=_Backend())
            self.assertFalse(got["ok"])
            self.assertIn("slack", got["reason"])
            got = sc.grab_virtual(bbox=(100, 0, 200, 80),
                                  backend=_Backend())
            self.assertFalse(got["ok"])
            got = sc.grab(monitor=1, backend=_Backend())
            self.assertTrue(got["ok"], got["reason"])

    def test_duplicate_keys_and_non_string_entries_malformed(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "vision_exclusions.json")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(
                    '{"processes": ["slack"], "processes": []}')
            rules = vision_exclusions.load_exclusions(path)
            self.assertTrue(rules["malformed_entries"])
            with open(path, "w", encoding="utf-8") as handle:
                json.dump({"processes": [123]}, handle)
            rules = vision_exclusions.load_exclusions(path)
            self.assertTrue(rules["malformed_entries"])
            self.assertIsNotNone(
                vision_exclusions.user_exclusion_block(
                    "chrome", "News", None, rules))

    def test_exclusion_keyword_homoglyph_blocks(self):
        rules = {"processes": [], "title_keywords": ["payroll"],
                 "regions": []}
        self.assertIsNotNone(vision_exclusions.user_exclusion_block(
            "chrome", "P\u0430yroll page", None, rules))


class TestFrameHonesty(_Base):
    def test_grab_rechecks_guard_after_pixels(self):
        state = {"fg": ("chrome", "News")}
        capture_guard.set_probe(lambda: state["fg"])

        def flip():
            state["fg"] = ("1password", "Vault")

        got = sc.grab(backend=_Backend(flip=flip))
        self.assertFalse(got["ok"])
        self.assertIn("denylist", got["reason"])

    def test_latest_pre_start_and_stale_frames_refused(self):
        be = _Backend(stamp=max(0.001, time.monotonic() - 60))
        self.assertTrue(sc.start_capture(backend=be)["ok"])
        sc._LOOP["guard_checked_at"] = time.monotonic()
        got = sc.latest_frame()
        self.assertFalse(got["ok"])
        self.assertTrue(
            "before this loop" in got["reason"]
            or "30 seconds" in got["reason"], got["reason"])


if __name__ == "__main__":
    unittest.main()
