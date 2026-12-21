import ctypes
import types
import unittest
from unittest import mock

from core import skills_desktop_tiling as tile
from core import skills_hands3_window_focus as focus_mod
from core import skills_hands3_window_manip as manip
from core.desktop import control_window as cw
from core.desktop import desktop_pilots as dp
from core.desktop import pywinctl_wrapper as pw


class _Rect:
    def __init__(self, left, top, right, bottom):
        self.left, self.top = left, top
        self.right, self.bottom = right, bottom


class _Mon:
    def __init__(self, primary=True, box=(0, 0, 1920, 1080),
                 work=(0, 0, 1920, 1040), name="DISPLAY1"):
        self.name = name
        self.isPrimary = primary
        self.box = _Rect(*box)
        self.workarea = _Rect(*work)


class _Win:
    def __init__(self, handle=1, title="App", left=0, top=0,
                 width=800, height=600):
        self._handle = handle
        self.title = title
        self.left, self.top = left, top
        self.width, self.height = width, height
        self.minimised = False
        self.maximised = False
        self.backend = None

    def getHandle(self):
        return self._handle

    def moveTo(self, x, y):
        self.left, self.top = x, y

    def resizeTo(self, w, h):
        self.width, self.height = w, h

    def minimize(self):
        self.minimised = True

    def maximize(self):
        self.maximised = True
        self.minimised = False

    def restore(self):
        self.minimised = False
        self.maximised = False

    def activate(self):
        self.backend.active = self

    def isMinimized(self):
        return self.minimised

    def isMaximized(self):
        return self.maximised


class _Backend:
    def __init__(self, wins, mons=None):
        self.wins = wins
        self.mons = mons if mons is not None else [_Mon()]
        self.active = None
        for win in wins:
            if isinstance(win, _Win):
                win.backend = self

    def list_windows(self):
        return list(self.wins)

    def active_window(self):
        return self.active

    def monitors(self):
        return list(self.mons)


MON = {"index": 1, "device": "DISPLAY1", "primary": True,
       "left": 0, "top": 0, "right": 1920, "bottom": 1080,
       "width": 1920, "height": 1080, "work_left": 0,
       "work_top": 0, "work_right": 1920, "work_bottom": 1040}
MON2 = {**MON, "index": 2, "device": "DISPLAY2", "primary": False,
        "left": 1920, "right": 3840, "work_left": 1920,
        "work_right": 3840}


class MonitorResolveTests(unittest.TestCase):
    def test_unique_name_and_monitor_number_resolve(self):
        mons = [dict(MON), dict(MON2)]
        target, err = manip._resolve_monitor("display2", mons, mons[0])
        self.assertEqual(target["index"], 2)
        self.assertEqual(err, "")
        target, err = manip._resolve_monitor("monitor 2", mons, mons[0])
        self.assertEqual(target["index"], 2)
        target, err = manip._resolve_monitor("display", mons, mons[0])
        self.assertIsNone(target)
        self.assertIn("more than one", err)

    def test_previous_cycles_back(self):
        mons = [dict(MON), dict(MON2)]
        target, _err = manip._resolve_monitor("previous", mons, mons[1])
        self.assertEqual(target["index"], 1)
        target, _err = manip._resolve_monitor("previous", mons, mons[0])
        self.assertEqual(target["index"], 2)

    def test_index_preserved_when_junk_entry_dropped(self):
        junk = {"device": "BROKEN", "width": "wide", "height": 1080}
        mons = [dict(MON), junk, dict(MON2)]
        target, _err = manip._resolve_monitor("2", mons, mons[0])
        self.assertEqual(target["device"], "DISPLAY2")
        target, _err = manip._resolve_monitor("next", mons, dict(MON2))
        self.assertEqual(target["index"], 1)

    def test_snap_and_move_unknown_monitor_refuse_plainly(self):
        class U32:
            pass

        with mock.patch.object(manip, "_is_windows", lambda: True), \
                mock.patch.object(manip, "_input_blocked", lambda: ""), \
                mock.patch.object(manip, "_user32", lambda: U32()), \
                mock.patch.object(manip, "_foreground_hwnd", lambda: 7), \
                mock.patch.object(manip, "_title_of", lambda hwnd: "App"), \
                mock.patch.object(manip, "_monitors",
                                  lambda: [dict(MON), dict(MON2)]), \
                mock.patch.object(manip, "_monitor_for_window",
                                  lambda hwnd, mons: None):
            self.assertIn("which monitor", manip.window_snap("left"))
            self.assertIn("which monitor",
                          manip.move_window_to_monitor("2"))


class WrapperSnapTests(unittest.TestCase):
    def test_snap_minimised_uses_restored_monitor(self):
        win = _Win(handle=5, left=-32000, top=-32000,
                   width=160, height=28)
        win.minimised = True

        def restore():
            win.minimised = False
            win.left, win.top = 2200, 100
            win.width, win.height = 800, 600

        win.restore = restore
        mons = [_Mon(True, (0, 0, 1920, 1080), (0, 0, 1920, 1040), "D1"),
                _Mon(False, (1920, 0, 3840, 1080),
                     (1920, 0, 3840, 1040), "D2")]
        out = pw.snap(5, "left", backend=_Backend([win], mons))
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["monitor"], 2)
        self.assertEqual(win.left, 1920)

    def test_partial_move_reports_actual_geometry(self):
        win = _Win(handle=6)

        def boom(width, height):
            raise RuntimeError("no resize")

        win.resizeTo = boom
        out = pw.move(6, 500, 400, 400, 300, backend=_Backend([win]))
        self.assertFalse(out["ok"])
        self.assertEqual(out["geometry"]["left"], 500)
        self.assertEqual(out["geometry"]["width"], 800)

    def test_resolve_refuses_when_a_window_was_skipped(self):
        bad = _Win(handle=7, title="App", left="x")
        good = _Win(handle=8, title="App")
        out = pw.resolve("App", backend=_Backend([bad, good]))
        self.assertFalse(out["ok"])
        self.assertIn("could not be read", out["reason"])


class _Desk:
    def __init__(self, number, name):
        self.number = number
        self.name = name

    def go(self):
        pass


class _FakePyvda:
    def __init__(self, desktops, current):
        self.desktops = desktops
        self.current = current
        self.view = None

    def get_virtual_desktops(self):
        return list(self.desktops)

    def VirtualDesktop(self, current=False):
        return self.current

    def AppView(self, hwnd=None):
        return self.view


class VirtualDesktopTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(setattr, dp, "_pyvda_override", None)

    def test_list_number_shapes_not_coerced_to_current(self):
        dp._pyvda_override = _FakePyvda(
            [_Desk(1.9, "A"), _Desk(True, "B"), _Desk(2, "C")],
            _Desk(1, "A"))
        out = dp.virtual_desktop_list()
        self.assertNotIn("(current)", out)

    def test_list_duplicate_numbers_mark_none_current(self):
        dp._pyvda_override = _FakePyvda(
            [_Desk(1, "A"), _Desk(1, "B")], _Desk(1, "A"))
        out = dp.virtual_desktop_list()
        self.assertNotIn("(current)", out)

    def test_list_capped_with_total(self):
        dp._pyvda_override = _FakePyvda(
            [_Desk(i + 1, f"D{i + 1}") for i in range(60)],
            _Desk(1, "D1"))
        out = dp.virtual_desktop_list()
        self.assertIn("60, showing first 50", out)
        self.assertEqual(out.count("• Desktop"), 50)

    def test_move_pinned_unreadable_refuses(self):
        class View:
            moved = False

            def is_pinned(self):
                raise RuntimeError("com gone")

            def move(self, desk):
                View.moved = True

        fake = _FakePyvda([_Desk(1, "A"), _Desk(2, "B")], _Desk(1, "A"))
        fake.view = View()
        dp._pyvda_override = fake
        out = dp.virtual_desktop_move(11, "2")
        self.assertIn("could not be read", out)
        self.assertFalse(View.moved)

    def test_split_move_exact_title_ambiguity_refuses(self):
        fake = _FakePyvda([_Desk(1, "A"), _Desk(2, "B")], _Desk(1, "A"))
        dp._pyvda_override = fake
        out = dp.desktop_action(
            "desktop_move", "Notes @2",
            windows=[(11, "Notes @2"), (12, "Notes")])
        self.assertIn("nothing was moved", out)


class CleanAndMatchTests(unittest.TestCase):
    def test_bidi_and_zero_width_stripped_from_echoes(self):
        evil = "Bank\u202egnp.exe\u200b\u2066x\ufeff"
        for cleaned in (cw._clean_title(evil),
                        pw._clean_place_text(evil),
                        manip._clean_spec(evil),
                        tile._clean_tile_title(evil),
                        focus_mod._clean_focus_text(evil),
                        dp._clean_text(evil)):
            self.assertNotIn("\u202e", cleaned)
            self.assertNotIn("\u200b", cleaned)
            self.assertNotIn("\u2066", cleaned)
            self.assertNotIn("\ufeff", cleaned)

    def test_unicode_exact_match_beats_substring(self):
        windows = [(11, "Cafe\u0301 Notes"), (12, "Cafe\u0301 Notes Extra")]
        with mock.patch(
                "core.desktop.control._enum_windows",
                lambda: list(windows)):
            picked, err = manip._pick_window("café notes")
        self.assertEqual(err, "")
        self.assertEqual(picked[0], 11)

    def test_casefold_match(self):
        out = pw.resolve(
            "strasse",
            backend=_Backend([_Win(handle=3, title="Straße")]))
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["handle"], 3)


class ControlShapeTests(unittest.TestCase):
    def cw_env(self, fake, windows):
        patches = [
            mock.patch.object(cw, "_routed_backend", lambda: None),
            mock.patch.object(cw, "_is_windows", lambda: True),
            mock.patch.object(cw, "_input_blocked", lambda: None),
            mock.patch.object(cw, "_enum_windows",
                              lambda: list(windows)),
            mock.patch.object(
                ctypes, "windll",
                types.SimpleNamespace(user32=fake), create=True),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_close_posted_string_false_not_sent(self):
        fake = types.SimpleNamespace(
            GetForegroundWindow=lambda: 99,
            IsIconic=lambda hwnd: False,
            PostMessageW=lambda hwnd, msg, a, b: "false",
            IsWindow=lambda hwnd: 0)
        self.cw_env(fake, [(11, "App")])
        out = cw.window_control("close", "App")
        self.assertIn("Could not send", out)
        self.assertNotIn("Closed window", out)

    def test_close_iswindow_junk_not_closed(self):
        fake = types.SimpleNamespace(
            GetForegroundWindow=lambda: 99,
            IsIconic=lambda hwnd: False,
            PostMessageW=lambda hwnd, msg, a, b: 1,
            IsWindow=lambda hwnd: "false",
            IsWindowVisible=lambda hwnd: 1)
        self.cw_env(fake, [(11, "App")])
        with mock.patch("time.sleep", lambda seconds: None):
            out = cw.window_control("close", "App")
        self.assertNotIn("Closed window", out)

    def test_move_wrapper_ok_string_false_not_moved(self):
        fake = types.SimpleNamespace(
            GetForegroundWindow=lambda: 99,
            IsIconic=lambda hwnd: False)
        self.cw_env(fake, [(11, "App")])
        result = {"ok": "false", "reason": "refused",
                  "geometry": {"left": 1, "top": 2,
                               "width": 3, "height": 4}}
        with mock.patch.object(pw, "move", lambda *a: result):
            out = cw.window_control("move", "App", left=1, top=2)
        self.assertIn("Could not move", out)
        self.assertNotIn("Moved window", out)


class FocusByTextTests(unittest.TestCase):
    def focus_env(self, centres, windows=None, rects=None):
        windows = windows or [(11, "Notes")]
        rects = rects or {11: (0, 0, 800, 600)}
        state = {"fg": 99}

        class U32:
            def IsIconic(self, hwnd):
                return False

            def ShowWindow(self, hwnd, cmd):
                pass

            def SetForegroundWindow(self, hwnd):
                state["fg"] = hwnd
                return True

            def GetForegroundWindow(self):
                return state["fg"]

        patches = [
            mock.patch.object(focus_mod, "_is_windows", lambda: True),
            mock.patch.object(focus_mod, "_input_blocked", lambda: ""),
            mock.patch.object(focus_mod, "_user32", lambda: U32()),
            mock.patch.object(focus_mod, "_foreground_hwnd",
                              lambda: state["fg"]),
            mock.patch.object(focus_mod, "_monitors", lambda: []),
            mock.patch.object(focus_mod, "_grab_desktop_frame",
                              lambda: (object(), "")),
            mock.patch.object(focus_mod, "_window_rect",
                              lambda hwnd: rects.get(hwnd)),
            mock.patch.object(focus_mod, "_ocr_words_in_rect",
                              lambda frame, rect, mons: ([], "")),
            mock.patch.object(focus_mod, "_phrase_centres",
                              lambda words, phrase: list(centres)),
            mock.patch.object(focus_mod, "_restore_foreground",
                              lambda user32, original: None),
            mock.patch("core.desktop.control._enum_windows",
                       lambda: list(windows)),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        return state

    def test_centre_outside_window_not_trusted(self):
        self.focus_env([(5000, 5000)])
        out = focus_mod.focus_window_by_text("hello")
        self.assertIn("none shows", out)
        self.assertNotIn("Brought", out)

    def test_success_names_unchecked_minimised(self):
        windows = [(11, "Notes"), (12, "Other")]
        self.focus_env([(100, 100)], windows=windows,
                       rects={11: (0, 0, 800, 600),
                              12: (0, 0, 800, 600)})
        orig = focus_mod._user32

        class U32:
            def IsIconic(self, hwnd):
                return hwnd == 12

            def ShowWindow(self, hwnd, cmd):
                pass

            def SetForegroundWindow(self, hwnd):
                self.fg = hwnd
                return True

            def GetForegroundWindow(self):
                return getattr(self, "fg", 99)

        with mock.patch.object(focus_mod, "_user32", lambda: U32()):
            out = focus_mod.focus_window_by_text("hello")
        self.assertIn("Brought 'Notes'", out)
        self.assertIn("minimised window(s) weren't checked", out)

    def test_many_centres_capped_in_reply(self):
        centres = [(10 + i, 10 + i) for i in range(30)]
        self.focus_env(centres)
        out = focus_mod.focus_window_by_text("hello")
        self.assertIn("29 more place(s)", out)
        self.assertIn("and 24 more", out)
        self.assertLess(len(out), 500)


class TilingTests(unittest.TestCase):
    def test_tiny_area_refuses_without_moving(self):
        windows = [{"hwnd": i + 1, "title": f"W{i + 1}",
                    "minimized": False, "maximized": False}
                   for i in range(12)]
        moved = []
        with mock.patch.object(tile, "_is_windows", lambda: True), \
                mock.patch.object(tile, "_open_windows",
                                  lambda: list(windows)), \
                mock.patch.object(
                    tile, "_work_area",
                    lambda: {"left": 0, "top": 0,
                             "width": 200, "height": 200}), \
                mock.patch.object(
                    tile, "_place_window",
                    lambda win, cell: moved.append(win) or cell):
            out = tile.tile_windows("columns")
        self.assertIn("too small", out)
        self.assertEqual(moved, [])

    def test_success_names_primary_monitor(self):
        windows = [{"hwnd": 1, "title": "App",
                    "minimized": False, "maximized": False}]
        with mock.patch.object(tile, "_is_windows", lambda: True), \
                mock.patch.object(tile, "_open_windows",
                                  lambda: list(windows)), \
                mock.patch.object(
                    tile, "_work_area",
                    lambda: {"left": 0, "top": 0,
                             "width": 1920, "height": 1040}), \
                mock.patch.object(tile, "_place_window",
                                  lambda win, cell: dict(cell)):
            out = tile.tile_windows("grid")
        self.assertIn("on the primary monitor", out)


if __name__ == "__main__":
    unittest.main()
