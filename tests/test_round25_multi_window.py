import ctypes
import types
import unittest
from unittest import mock

from core import skills_hands3_window_manip as manip
from core import skills_network_display_input as snd
from core.desktop import control_window as cw
from core.desktop import desktop_pilots as dp
from core.desktop import pywinctl_wrapper as pw


class FakeDesk:
    def __init__(self, number, name):
        self.number = number
        self.name = name
        self.went = False
        self.env = None

    def go(self):
        self.went = True
        if self.env is not None:
            self.env.current = self


class FakeView:
    def __init__(self, hwnd):
        self.hwnd = hwnd
        self.pinned = True
        self.desk = None
        self.moves = 0

    def move(self, desk):
        self.moves += 1
        self.desk = desk

    def pin(self):
        self.pinned = True

    def unpin(self):
        self.pinned = False

    def is_pinned(self):
        return self.pinned

    def get_desktop(self):
        return self.desk


class DesktopEnv:
    def __init__(self, desks, current_index=0):
        self.desks = desks
        for desk in desks:
            desk.env = self
        self.current = desks[current_index]
        self.views = {}

        outer = self

        class FakeMod:
            @staticmethod
            def get_virtual_desktops():
                return list(outer.desks)

            @staticmethod
            def VirtualDesktop(current=False, number=None):
                return outer.current

            @staticmethod
            def AppView(hwnd):
                if hwnd not in outer.views:
                    outer.views[hwnd] = FakeView(hwnd)
                return outer.views[hwnd]

        self.mod = FakeMod

    def __enter__(self):
        dp._pyvda_override = self.mod
        return self

    def __exit__(self, *exc):
        dp._pyvda_override = None
        return False


class VirtualDesktopTests(unittest.TestCase):
    def test_exact_name_beats_substring(self):
        desks = [FakeDesk(1, "Work"), FakeDesk(2, "Workshop")]
        with DesktopEnv(desks, current_index=1):
            out = dp.virtual_desktop_switch("Work")
        self.assertIn("Switched to virtual desktop 1", out)
        self.assertTrue(desks[0].went)
        self.assertFalse(desks[1].went)

    def test_duplicate_exact_names_refuse_by_number(self):
        desks = [FakeDesk(1, "Work"), FakeDesk(2, "work")]
        with DesktopEnv(desks):
            out = dp.virtual_desktop_switch("Work")
        self.assertIn("More than one desktop is named", out)
        self.assertIn("give a number", out)

    def test_desktop_name_newline_cannot_forge_list_lines(self):
        desks = [FakeDesk(1, "Play\nForged line"), FakeDesk(2, "Work")]
        with DesktopEnv(desks):
            out = dp.virtual_desktop_list()
        self.assertNotIn("\nForged line", out)
        self.assertIn("Play Forged line", out)

    def test_switch_to_current_desktop_disclosed(self):
        desks = [FakeDesk(1, "Work"), FakeDesk(2, "Play")]
        with DesktopEnv(desks):
            out = dp.virtual_desktop_switch("1")
        self.assertIn("Already on virtual desktop 1", out)
        self.assertFalse(desks[0].went)

    def test_pin_already_pinned_disclosed(self):
        desks = [FakeDesk(1, "Work")]
        with DesktopEnv(desks) as env:
            env.views[7] = FakeView(7)
            out = dp.desktop_action("desktop_pin", "Notes",
                                    windows=[(7, "Notes")])
        self.assertIn("already pinned", out)

    def test_unpin_already_unpinned_disclosed(self):
        desks = [FakeDesk(1, "Work")]
        with DesktopEnv(desks) as env:
            view = FakeView(7)
            view.pinned = False
            env.views[7] = view
            out = dp.desktop_action("desktop_unpin", "Notes",
                                    windows=[(7, "Notes")])
        self.assertIn("already unpinned", out)

    def test_move_already_on_target_disclosed(self):
        desks = [FakeDesk(1, "Work"), FakeDesk(2, "Play")]
        with DesktopEnv(desks) as env:
            view = FakeView(7)
            view.pinned = False
            view.desk = desks[1]
            env.views[7] = view
            out = dp.desktop_action("desktop_move", "Notes @2",
                                    windows=[(7, "Notes")])
        self.assertIn("already on virtual desktop 2", out)
        self.assertEqual(view.moves, 0)

    def test_match_window_titles_cleaned_and_capped(self):
        windows = [(1, "A\nForged"), (2, "A B")]
        _h, _t, refusal = dp._match_window(windows, "A")
        self.assertNotIn("\nForged", refusal)
        many = [(i, f"W{i}") for i in range(1, 101)]
        _h, _t, refusal = dp._match_window(many, "W")
        self.assertIn("and 80 more", refusal)
        self.assertLess(len(refusal), 600)

    def test_identical_titles_advice_admits_title_cannot_distinguish(self):
        windows = [(1, "Notes"), (2, "Notes")]
        _h, _t, refusal = dp._match_window(windows, "Notes")
        self.assertIn("identical title", refusal)
        self.assertNotIn("exact full title", refusal)

    def test_broken_desktop_target_shapes_refuse(self):
        desks = [FakeDesk(1, "Work")]
        for spec in (True, 1.5, ["1"], {"n": 1}):
            with self.subTest(spec=spec):
                desk, err = dp._parse_desktop_target(spec, desks)
                self.assertIsNone(desk)
                self.assertIn("must be a number or a name", err)


class EnumerationTests(unittest.TestCase):
    def fake_user32(self, visible=True, exstyle=0):
        return types.SimpleNamespace(
            IsWindowVisible=lambda hwnd: visible,
            GetWindowLongW=lambda hwnd, idx: exstyle)

    def test_tool_window_not_listable(self):
        user32 = self.fake_user32(exstyle=0x00000080)
        self.assertFalse(cw._is_listable_window(user32, None, 5))

    def test_tool_window_with_appwindow_listable(self):
        user32 = self.fake_user32(exstyle=0x00000080 | 0x00040000)
        self.assertTrue(cw._is_listable_window(user32, None, 5))

    def test_cloaked_window_not_listable(self):
        def dwm(hwnd, attr, ref, size):
            ref._obj.value = 1
            return 0

        dwmapi = types.SimpleNamespace(DwmGetWindowAttribute=dwm)
        self.assertFalse(
            cw._is_listable_window(self.fake_user32(), dwmapi, 5))

    def test_uncloaked_window_listable(self):
        def dwm(hwnd, attr, ref, size):
            ref._obj.value = 0
            return 0

        dwmapi = types.SimpleNamespace(DwmGetWindowAttribute=dwm)
        self.assertTrue(
            cw._is_listable_window(self.fake_user32(), dwmapi, 5))

    def test_hidden_window_not_listable(self):
        self.assertFalse(cw._is_listable_window(
            self.fake_user32(visible=False), None, 5))


class WindowControlIdentityTests(unittest.TestCase):
    def env(self, windows, fg=99, iconic=()):
        fake = types.SimpleNamespace(
            GetForegroundWindow=lambda: fg,
            IsIconic=lambda hwnd: hwnd in iconic)
        patches = [
            mock.patch.object(cw, "_routed_backend", lambda: None),
            mock.patch.object(cw, "_is_windows", lambda: True),
            mock.patch.object(cw, "_input_blocked", lambda: None),
            mock.patch.object(cw, "_enum_windows",
                              lambda: list(windows)),
            mock.patch.object(ctypes, "windll",
                              types.SimpleNamespace(user32=fake),
                              create=True),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_list_marks_focused_and_minimized(self):
        self.env([(11, "Notes"), (22, "Mail")], fg=11, iconic={22})
        out = cw.window_control("list")
        self.assertIn("Notes (currently focused)", out)
        self.assertIn("Mail (minimized)", out)

    def test_identical_exact_titles_advice(self):
        self.env([(11, "Notes"), (22, "Notes")], fg=11)
        out = cw.window_control("focus", "Notes")
        self.assertIn("identical title", out)
        self.assertIn("currently focused", out)
        self.assertNotIn("exact full title", out)


class AlwaysOnTopShapeTests(unittest.TestCase):
    def test_on_string_false_refuses(self):
        out = snd.window_always_on_top("Notes", on="false")
        self.assertIn("plain yes or no", out)

    def test_on_truthy_number_refuses(self):
        out = snd.window_always_on_top("Notes", on=1)
        self.assertIn("plain yes or no", out)

    def test_find_windows_non_string_refuses_plainly(self):
        matches, err = snd._find_windows(123)
        self.assertEqual(matches, [])
        self.assertIn("as text", err)

    def test_manip_pick_non_string_refuses_plainly(self):
        picked, err = manip._pick_window(123)
        self.assertIsNone(picked)
        self.assertIn("as text", err)


class BulkUnpinTests(unittest.TestCase):
    def test_one_raising_window_does_not_sink_the_bulk(self):
        styles = {11: 0x8, 22: 0x8, 33: 0x8}

        class FakeUser32:
            GetWindowLongW = staticmethod(
                lambda hwnd, idx: styles[hwnd])

            @staticmethod
            def SetWindowPos(hwnd, after, x, y, w, h, flags):
                if hwnd == 22:
                    raise OSError("boom")
                styles[hwnd] = 0
                return True

        fake = FakeUser32()
        windows = [(11, "Alpha"), (22, "Beta\nForged"), (33, "Gamma")]
        with mock.patch.object(manip, "_is_windows", lambda: True), \
                mock.patch.object(manip, "_input_blocked",
                                  lambda: None), \
                mock.patch.object(manip, "_user32", lambda: fake), \
                mock.patch("core.desktop.control._enum_windows",
                           lambda: list(windows)):
            out = manip.window_pin_toggle_all()
        self.assertIn("Unpinned 2", out)
        self.assertIn("refused to unpin 1", out)
        self.assertIn("Beta Forged", out)
        self.assertNotIn("\nForged", out)


class PyWinCtlListTests(unittest.TestCase):
    class Win:
        def __init__(self, handle, title, left=0):
            self._handle = handle
            self.title = title
            self.left = left
            self.top = 0
            self.width = 100
            self.height = 100

        def getHandle(self):
            return self._handle

    class Backend:
        def __init__(self, windows):
            self.windows = windows

        def list_windows(self):
            return list(self.windows)

        def monitors(self):
            return []

        def active_window(self):
            return None

    def test_one_bad_window_does_not_kill_the_list(self):
        backend = self.Backend([
            self.Win(1, "Broken", left=float("nan")),
            self.Win(2, "Good"),
        ])
        out = pw.list_windows(backend=backend)
        self.assertTrue(out["ok"])
        self.assertEqual([w["title"] for w in out["windows"]], ["Good"])
        self.assertEqual(out["skipped"], 1)

    def test_none_title_reads_empty_and_duplicate_handles_dedupe(self):
        backend = self.Backend([
            self.Win(1, None), self.Win(1, "Copy"), self.Win(2, "B")])
        out = pw.list_windows(backend=backend)
        self.assertEqual([w["title"] for w in out["windows"]], ["", "B"])
        self.assertEqual(out["skipped"], 1)

    def test_resolve_exact_match_is_case_insensitive(self):
        backend = self.Backend([
            self.Win(1, "Notepad"), self.Win(2, "Notepad Pro")])
        out = pw.resolve("notepad", backend=backend)
        self.assertTrue(out["ok"])
        self.assertEqual(out["handle"], 1)


if __name__ == "__main__":
    unittest.main()
