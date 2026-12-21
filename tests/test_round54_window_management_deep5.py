import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import skills_desktop_layouts as lay
from core import skills_hands3_capture_scroll as cap
from core import skills_hands3_window_focus as foc
from core import skills_hands3_window_manip as manip
from core.desktop import pywinctl_wrapper as pw

MON = {"index": 1, "device": "DISPLAY1", "primary": True,
       "left": 0, "top": 0, "right": 1920, "bottom": 1080,
       "width": 1920, "height": 1080, "work_left": 0,
       "work_top": 0, "work_right": 1920, "work_bottom": 1040}
MON2 = {**MON, "index": 2, "device": "DISPLAY2", "primary": False,
        "left": 1920, "right": 3840, "work_left": 1920,
        "work_right": 3840}


class FakeUser32:
    def __init__(self, iconic=0, zoomed=0):
        self.iconic = iconic
        self.zoomed = zoomed
        self.moves = []
        self.shown = []

    def IsIconic(self, hwnd):
        return self.iconic

    def IsZoomed(self, hwnd):
        return self.zoomed

    def ShowWindow(self, hwnd, cmd):
        self.shown.append(cmd)
        if cmd == 9:
            self.iconic = 0
            self.zoomed = 0
        if cmd == 6:
            self.iconic = 1
        if cmd == 3:
            self.zoomed = 1
        return 1

    def SetWindowPos(self, hwnd, z, left, top, width, height, flags):
        self.moves.append((left, top, width, height))
        return 1


class LayoutStoreTests(unittest.TestCase):
    def test_sanitise_rejects_false_minimized_and_huge_geometry(self):
        base = {"title": "App", "left": 0, "top": 0,
                "width": 800, "height": 600}
        self.assertIsNone(lay._sanitise_window(
            {**base, "minimized": "false"}))
        self.assertIsNone(lay._sanitise_window(
            {**base, "left": 10 ** 30}))
        self.assertIsNone(lay._sanitise_window(
            {**base, "title": "A" * 5000}))
        kept = lay._sanitise_window({**base, "minimized": True})
        self.assertTrue(kept["minimized"])

    def test_sanitise_layouts_keys_caps_and_case_duplicates(self):
        window = {"title": "App", "left": 0, "top": 0,
                  "width": 10, "height": 10}
        raw = {
            "Desk": {"saved_at": "x\nForged", "windows": [window] * 150},
            "desk": {"saved_at": "", "windows": []},
            "Evil\nName": {"saved_at": "", "windows": []},
            "Long" * 30: {"saved_at": "", "windows": []},
        }
        layouts, dropped = lay._sanitise_layouts(raw)
        self.assertEqual(list(layouts), ["Desk"])
        self.assertEqual(len(layouts["Desk"]["windows"]), 100)
        self.assertNotIn("\n", layouts["Desk"]["saved_at"])
        self.assertGreaterEqual(dropped, 53)

    def test_load_duplicate_keys_and_symlink_are_corrupt(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "layouts.json"
            path.write_text(
                '{"Desk": {"windows": []}, "Desk": {"windows": []}}',
                encoding="utf-8")
            self.assertEqual(lay._load_layouts(path), ({}, 0, True))
            target = Path(tmp) / "target.json"
            target.write_text("{}", encoding="utf-8")
            link = Path(tmp) / "link.json"
            link.symlink_to(target)
            self.assertEqual(lay._load_layouts(link), ({}, 0, True))

    def test_name_hidden_characters_refuse_and_saved_at_echo_clean(self):
        self.assertIsNotNone(lay._name_error("Desk\nForged"))
        self.assertIsNotNone(lay._name_error("\u202e\u200b"))
        shown = lay._fmt_saved_at("x\nForged \u202e" + "y" * 500)
        self.assertNotIn("\n", shown)
        self.assertNotIn("\u202e", shown)
        self.assertLessEqual(len(shown), 64)


class LayoutRestoreTests(unittest.TestCase):
    def _store(self, tmp, payload):
        path = Path(tmp) / "layouts.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path

    def test_restore_recorded_minimized_reminimises_and_names_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._store(tmp, {"Desk": {
                "saved_at": "2026-01-01T00:00:00",
                "windows": [{"title": "App", "left": 10, "top": 10,
                             "width": 800, "height": 600,
                             "minimized": True}]}})
            current = [{"hwnd": 7, "title": "App", "left": 0,
                        "top": 0, "width": 800, "height": 600,
                        "minimized": False}]
            seen = {}

            def apply(win, rect, want_minimized=None):
                seen["want"] = want_minimized
                return {**rect, "_minimized": True}

            with mock.patch.object(lay, "_is_windows", lambda: True), \
                    mock.patch.object(lay, "_layouts_path", lambda: path), \
                    mock.patch.object(lay, "_current_windows",
                                      lambda: current), \
                    mock.patch.object(lay, "_apply_window_restore", apply):
                out = lay.restore_window_layout("Desk")
            self.assertTrue(seen["want"])
            self.assertIn("Restored 1 of 1", out)
            self.assertIn("minimised as saved", out)

    def test_confirm_minimized_state_mismatch_not_restored(self):
        wanted = {"left": 0, "top": 0, "width": 10, "height": 10,
                  "minimized": True}
        actual = {"left": 0, "top": 0, "width": 10, "height": 10,
                  "_minimized": False}
        ok, line = lay._confirm_restore("App", wanted, actual)
        self.assertFalse(ok)
        self.assertIn("could not be minimised", line)
        ok, _line = lay._confirm_restore("App", wanted, {"left": "0"})
        self.assertFalse(ok)

    def test_plan_and_summarise_junk_shapes_and_caps(self):
        plan = lay._plan_restore(
            [{"title": "App", "left": 0, "top": 0,
              "width": 10, "height": 10}],
            [{"title": "App"}, "junk",
             {"hwnd": True, "title": "App"}])
        self.assertEqual(plan[0]["status"], "missing")
        results = [{"title": f"W{i}", "status": "missing"}
                   for i in range(30)]
        out = lay._summarise_restore("Desk", results)
        self.assertIn("and 10 more", out)
        self.assertLess(len(out), 1200)

    def test_save_junk_current_case_variant_and_rewrite_disclosure(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._store(tmp, {
                "Desk": {"saved_at": "", "windows": []},
                "Bad": {"windows": "nope"}})
            current = [{"hwnd": True, "title": 123, "left": "x"},
                       {"hwnd": 7, "title": "App", "left": 0,
                        "top": 0, "width": 800, "height": 600,
                        "minimized": False}]
            with mock.patch.object(lay, "_is_windows", lambda: True), \
                    mock.patch.object(lay, "_layouts_path", lambda: path), \
                    mock.patch.object(lay, "_current_windows",
                                      lambda: current):
                out = lay.save_window_layout("desk")
                self.assertIn("already exists", out)
                out = lay.save_window_layout("Morning")
            self.assertIn("Saved layout 'Morning'", out)
            self.assertIn("could not be read and were not recorded", out)
            self.assertIn("removed from the layouts file by this save",
                          out)
            stored = json.loads(path.read_text(encoding="utf-8"))
            self.assertNotIn("Bad", stored)

    def test_list_capped_with_total(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._store(tmp, {
                f"L{i}": {"saved_at": "", "windows": []}
                for i in range(80)})
            with mock.patch.object(lay, "_layouts_path", lambda: path):
                out = lay.list_window_layouts()
            self.assertIn("Saved window layouts (80):", out)
            self.assertIn("And 30 more layouts.", out)
            self.assertLessEqual(out.count("\n"), 52)


class SnapMoveMonitorTests(unittest.TestCase):
    def _snap_env(self, mon, user32=None):
        user32 = user32 or FakeUser32()
        patches = [
            mock.patch.object(manip, "_is_windows", lambda: True),
            mock.patch.object(manip, "_input_blocked", lambda: ""),
            mock.patch.object(manip, "_user32", lambda: user32),
            mock.patch.object(manip, "_foreground_hwnd", lambda: 7),
            mock.patch.object(manip, "_title_of", lambda hwnd: "App"),
            mock.patch.object(manip, "_monitors", lambda: [mon]),
            mock.patch.object(manip, "_monitor_for_window",
                              lambda hwnd, monitors: mon),
            mock.patch.object(manip, "_window_rect",
                              lambda hwnd: (0, 0, 960, 1040)),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        return user32

    def test_snap_inverted_or_string_work_area_refuses_without_moving(self):
        for mon in ({**MON, "work_left": 1000, "work_right": 500},
                    {**MON, "work_left": "0"},
                    {**MON, "index": "1"}):
            user32 = self._snap_env(mon)
            out = manip.window_snap("left")
            self.assertIn("which monitor", out)
            self.assertEqual(user32.moves, [])
            self.doCleanups()

    def test_snap_tiny_cell_refuses_before_restore(self):
        tiny = {**MON, "right": 120, "width": 120,
                "work_right": 120, "bottom": 100, "height": 100,
                "work_bottom": 100}
        user32 = self._snap_env(tiny, FakeUser32(iconic=1))
        out = manip.window_snap("left")
        self.assertIn("too small to snap", out)
        self.assertEqual(user32.shown, [])
        self.assertEqual(user32.moves, [])

    def test_move_already_on_echo_clean_and_geometry_checked_first(self):
        evil = {**MON2, "device": "Evil\nForged \u202e" + "x" * 300}
        user32 = FakeUser32()
        with mock.patch.object(manip, "_is_windows", lambda: True), \
                mock.patch.object(manip, "_input_blocked", lambda: ""), \
                mock.patch.object(manip, "_user32", lambda: user32), \
                mock.patch.object(manip, "_foreground_hwnd", lambda: 7), \
                mock.patch.object(manip, "_title_of", lambda hwnd: "App"), \
                mock.patch.object(manip, "_monitors",
                                  lambda: [dict(MON), evil]), \
                mock.patch.object(manip, "_monitor_for_window",
                                  lambda hwnd, monitors: evil):
            out = manip.move_window_to_monitor("2")
        self.assertIn("already on monitor 2", out)
        self.assertNotIn("\n", out)
        self.assertNotIn("\u202e", out)
        self.assertLess(len(out), 320)

    def test_resolve_monitor_hidden_only_and_match_key(self):
        mons = [dict(MON), dict(MON2)]
        target, err = manip._resolve_monitor("\u200b", mons, mons[0])
        self.assertIsNone(target)
        self.assertIn("no visible characters", err)
        target, err = manip._resolve_monitor(
            "DISPLAY2\u200b", mons, mons[0])
        self.assertEqual(target["index"], 2)
        self.assertEqual(err, "")


class FakeWindow:
    def __init__(self, handle=7, title="App", left=300, top=200,
                 width=900, height=600, minimised=False,
                 maximised=False):
        self.handle = handle
        self.title = title
        self.left = left
        self.top = top
        self.width = width
        self.height = height
        self.minimised = minimised
        self.maximised = maximised
        self.moves = []

    def getHandle(self):
        return self.handle

    def isMinimized(self):
        return self.minimised

    def isMaximized(self):
        return self.maximised

    def restore(self):
        self.minimised = False
        self.maximised = False
        self.left, self.top = 300, 200
        self.width, self.height = 900, 600

    def maximize(self):
        self.maximised = True
        self.minimised = False
        self.left, self.top = 0, 0
        self.width, self.height = 1920, 1040

    def minimize(self):
        self.minimised = True

    def moveTo(self, left, top):
        self.moves.append((left, top))
        self.left, self.top = left, top

    def resizeTo(self, width, height):
        self.width, self.height = width, height

    def activate(self):
        self.minimised = False


class FakeMonitor:
    name = "DISPLAY1"
    isPrimary = True

    class box:
        left = 0
        top = 0
        width = 1920
        height = 1080

    class workarea:
        left = 0
        top = 0
        right = 1920
        bottom = 1040


class FakeBackend:
    def __init__(self, window, monitors=None):
        self.window = window
        self._monitors = monitors or [FakeMonitor()]

    def list_windows(self):
        return [self.window]

    def active_window(self):
        return self.window

    def monitors(self):
        return list(self._monitors)


class WrapperTests(unittest.TestCase):
    def test_place_resize_only_maximised_keeps_restored_position(self):
        window = FakeWindow(left=0, top=0, width=1920, height=1040,
                            maximised=True)
        out = pw.window_place("App", width=800, height=500,
                              backend=FakeBackend(window))
        self.assertIn("(300, 200, 800x500)", out)
        self.assertEqual(window.moves, [])

    def test_snap_tiny_third_refuses(self):
        class TinyMonitor(FakeMonitor):
            class box:
                left = 0
                top = 0
                width = 120
                height = 100

            class workarea:
                left = 0
                top = 0
                right = 120
                bottom = 100

        window = FakeWindow(left=0, top=0, width=120, height=100)
        result = pw.snap(7, "center-third",
                         backend=FakeBackend(window, [TinyMonitor()]))
        self.assertFalse(result["ok"])
        self.assertIn("too small to snap", result["reason"])
        self.assertEqual(window.moves, [])

    def test_focus_restored_flag_only_when_restore_unminimises(self):
        window = FakeWindow(minimised=True)
        window.restore = lambda: None
        result = pw.focus(7, backend=FakeBackend(window))
        self.assertTrue(result["ok"])
        self.assertFalse(result["restored"])

    def test_set_state_only_needs_the_action_method(self):
        class RestoreOnly(FakeWindow):
            @property
            def minimize(self):
                raise AssertionError("minimize must not be read")

        window = RestoreOnly(maximised=True)
        result = pw.restore(7, backend=FakeBackend(window))
        self.assertTrue(result["ok"])
        self.assertEqual(result["state"], "normal")


class FocusTextTests(unittest.TestCase):
    def test_hidden_only_and_overlong_phrase_refuse(self):
        self.assertIn("Tell me what text",
                      foc.focus_window_by_text("\u200b\u202e"))
        self.assertIn("too long",
                      foc.focus_window_by_text("word " * 60))

    def test_hint_match_key_casefold_and_hidden(self):
        self.assertEqual(foc._match_key("STRASSE"), "strasse")
        self.assertIn("strasse", foc._match_key("Die Straße"))
        self.assertEqual(foc._match_key("My\u200b App"), "my app")

    def test_cheatsheet_echo_clean_and_junk_exe(self):
        with mock.patch.object(foc, "_is_windows", lambda: True), \
                mock.patch.object(foc, "_foreground_process_name",
                                  lambda: ["evil"]), \
                mock.patch("core.desktop.control._foreground_title",
                           lambda: "Evil\nForged \u202e" + "x" * 500):
            out = foc.hotkey_cheatsheet()
        self.assertNotIn("\nForged", out.splitlines()[0])
        self.assertNotIn("\u202e", out)
        self.assertNotIn("x" * 201, out)

    def test_phrase_centres_junk_words_and_cap(self):
        self.assertEqual(cap._phrase_centres("hello", "hello"), [])
        words = [{"text": "Hello", "left": 0, "top": 0,
                  "right": 10, "bottom": 10},
                 {"text": "hello", "left": "x", "top": 0,
                  "right": 10, "bottom": 10},
                 "junk"]
        self.assertEqual(cap._phrase_centres(words, "hello"),
                         [(5, 5)])
        many = [{"text": "hi", "left": i * 20, "top": 0,
                 "right": i * 20 + 10, "bottom": 10}
                for i in range(300)]
        self.assertEqual(len(cap._phrase_centres(many, "hi")), 100)


if __name__ == "__main__":
    unittest.main()
