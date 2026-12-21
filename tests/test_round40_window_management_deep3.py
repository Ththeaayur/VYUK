import ctypes
import types
import unittest
from unittest import mock

from core import skills_desktop_tiling as tile
from core import skills_hands3_window_focus as focus_mod
from core import skills_hands3_window_manip as manip
from core import skills_network_display_input as snd
from core import tool_outcome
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


class StillMinimisedClaimTests(unittest.TestCase):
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

    def test_control_focus_still_minimised_not_claimed(self):
        fake = types.SimpleNamespace(
            GetForegroundWindow=lambda: 11,
            IsIconic=lambda hwnd: True,
            IsZoomed=lambda hwnd: False,
            ShowWindow=lambda hwnd, cmd: True,
            SetForegroundWindow=lambda hwnd: True)
        self.cw_env(fake, [(11, "App")])
        out = cw.window_control("focus", "App")
        self.assertIn("still minimized", out)
        self.assertNotIn("Focused window", out)

    def test_control_maximise_zoomed_and_iconic_not_already(self):
        state = {"iconic": True, "zoomed": True}
        calls = []

        def show(hwnd, cmd):
            calls.append(cmd)
            if cmd == 9:
                state["iconic"] = False
                state["zoomed"] = False
            if cmd == 3:
                state["zoomed"] = True
                state["iconic"] = False
            return True

        fake = types.SimpleNamespace(
            GetForegroundWindow=lambda: 99,
            IsIconic=lambda hwnd: state["iconic"],
            IsZoomed=lambda hwnd: state["zoomed"],
            ShowWindow=show)
        self.cw_env(fake, [(11, "App")])
        out = cw.window_control("maximize", "App")
        self.assertIn("Maximized window", out)
        self.assertNotIn("already maximized", out)
        self.assertEqual(calls, [9, 3])

    def test_snap_still_minimised_not_claimed(self):
        class U32:
            def ShowWindow(self, hwnd, cmd):
                pass

            def IsZoomed(self, hwnd):
                return False

            def IsIconic(self, hwnd):
                return True

            def SetWindowPos(self, *args):
                return 1

        with mock.patch.object(manip, "_is_windows", lambda: True), \
                mock.patch.object(manip, "_input_blocked",
                                  lambda: ""), \
                mock.patch.object(manip, "_user32", lambda: U32()), \
                mock.patch.object(manip, "_foreground_hwnd",
                                  lambda: 7), \
                mock.patch.object(manip, "_title_of",
                                  lambda hwnd: "App"), \
                mock.patch.object(manip, "_monitors",
                                  lambda: [dict(MON)]), \
                mock.patch.object(manip, "_window_rect",
                                  lambda hwnd: (0, 0, 960, 1040)):
            out = manip.window_snap("left")
        self.assertIn("could not be restored", out)
        self.assertNotIn("Snapped", out)

    def test_snap_maximise_still_iconic_not_claimed(self):
        class U32:
            def ShowWindow(self, hwnd, cmd):
                pass

            def IsZoomed(self, hwnd):
                return True

            def IsIconic(self, hwnd):
                return True

        with mock.patch.object(manip, "_is_windows", lambda: True), \
                mock.patch.object(manip, "_input_blocked",
                                  lambda: ""), \
                mock.patch.object(manip, "_user32", lambda: U32()), \
                mock.patch.object(manip, "_foreground_hwnd",
                                  lambda: 7), \
                mock.patch.object(manip, "_title_of",
                                  lambda hwnd: "App"), \
                mock.patch.object(manip, "_monitors",
                                  lambda: [dict(MON)]):
            out = manip.window_snap("maximise")
        self.assertIn("does not appear maximised", out)

    def test_move_to_monitor_still_minimised_not_claimed(self):
        class U32:
            def ShowWindow(self, hwnd, cmd):
                pass

            def IsZoomed(self, hwnd):
                return False

            def IsIconic(self, hwnd):
                return True

            def SetWindowPos(self, *args):
                return 1

        with mock.patch.object(manip, "_is_windows", lambda: True), \
                mock.patch.object(manip, "_input_blocked",
                                  lambda: ""), \
                mock.patch.object(manip, "_user32", lambda: U32()), \
                mock.patch.object(manip, "_foreground_hwnd",
                                  lambda: 7), \
                mock.patch.object(manip, "_title_of",
                                  lambda hwnd: "App"), \
                mock.patch.object(
                    manip, "_monitors",
                    lambda: [dict(MON), dict(MON2)]), \
                mock.patch.object(
                    manip, "_window_rect",
                    lambda hwnd: (100, 100, 900, 700)):
            out = manip.move_window_to_monitor("2")
        self.assertIn("could not be restored", out)
        self.assertNotIn("Moved", out)

    def test_wrapper_string_state_not_success(self):
        class StringState(_Win):
            def isMinimized(self):
                return "false"

            def isMaximized(self):
                return "false"

        win = StringState()
        got = pw.minimise(1, backend=_Backend([win]))
        self.assertFalse(got["ok"])
        got = pw.maximise(1, backend=_Backend([win]))
        self.assertFalse(got["ok"])

    def test_wrapper_bool_active_handle_not_handle_one(self):
        win = _Win(handle=1)
        backend = _Backend([win])
        backend.active = _Win(handle=True)
        win.activate = lambda: None
        got = pw.focus(1, backend=backend)
        self.assertFalse(got["ok"])


class WrapperShapeTests(unittest.TestCase):
    def test_list_handle_shapes_skipped_not_crash(self):
        wins = [_Win(handle=[1]), _Win(handle=True),
                _Win(handle=1), _Win(handle=2)]
        got = pw.list_windows(backend=_Backend(wins))
        self.assertEqual(
            [w["handle"] for w in got["windows"]], [1, 2])
        self.assertEqual(got["skipped"], 2)

    def test_list_geometry_shapes_skipped(self):
        wins = [_Win(handle=1, left=10 ** 30),
                _Win(handle=2, left=100.9),
                _Win(handle=3, width=0),
                _Win(handle=4, height=0),
                _Win(handle=5)]
        got = pw.list_windows(backend=_Backend(wins))
        self.assertEqual(
            [w["handle"] for w in got["windows"]], [5])
        self.assertEqual(got["skipped"], 4)

    def test_resize_string_geometry_fails_as_dict(self):
        win = _Win()
        win.left = "100"
        got = pw.resize(1, 900, 700, backend=_Backend([win]))
        self.assertFalse(got["ok"])

    def test_move_unexpected_resize_not_hidden(self):
        class Resizing(_Win):
            def moveTo(self, x, y):
                self.left, self.top = x, y
                self.width = 400

        got = pw.move(1, 100, 100, backend=_Backend([Resizing()]))
        self.assertFalse(got["ok"])
        self.assertIn("move_did_not_land", got["reason"])

    def test_non_list_backend_shapes_fail_honestly(self):
        backend = _Backend([])
        backend.list_windows = lambda: "App"
        backend.monitors = lambda: "DISPLAY1"
        got = pw.list_windows(backend=backend)
        self.assertFalse(got["ok"])
        self.assertEqual(got["windows"], [])


class WrapperMonitorEchoTests(unittest.TestCase):
    def test_duplicate_primary_demoted(self):
        mons = [_Mon(name="A"),
                _Mon(box=(1920, 0, 3840, 1080),
                     work=(1920, 0, 3840, 1040), name="B")]
        got = pw._list_monitors(_Backend([_Win()], mons=mons))
        primaries = [m for m in got if m["primary"]]
        self.assertEqual(len(primaries), 1)

    def test_monitor_geometry_shapes_dropped(self):
        mons = [_Mon(box=(True, 0, 1920, 1080)),
                _Mon(box=(0, 0, 10 ** 12, 1080),
                     work=(0, 0, 10 ** 12, 1040)),
                _Mon(work=(-100, 0, 1920, 1040)),
                _Mon(name="Good")]
        got = pw._list_monitors(_Backend([_Win()], mons=mons))
        self.assertEqual(len(got), 1)

    def test_resolve_echo_bounded_and_clean(self):
        got = pw.resolve("x" * 100000 + "\nForged",
                         backend=_Backend([_Win()]))
        self.assertFalse(got["ok"])
        self.assertLess(len(got["reason"]), 400)
        self.assertNotIn("\n", got["reason"])

    def test_snap_bad_position_echo_clean(self):
        got = pw.snap(1, ["left"], backend=_Backend([_Win()]))
        self.assertFalse(got["ok"])
        self.assertIsNone(got["position"])
        self.assertLess(len(got["reason"]), 400)


class ControlWindowShapeTests(unittest.TestCase):
    def env(self, windows, fg=99):
        fake = types.SimpleNamespace(
            GetForegroundWindow=lambda: fg,
            IsIconic=lambda hwnd: False,
            IsZoomed=lambda hwnd: False,
            ShowWindow=lambda hwnd, cmd: True,
            SetForegroundWindow=lambda hwnd: True)
        patches = [
            mock.patch.object(cw, "_routed_backend", lambda: None),
            mock.patch.object(cw, "_is_windows", lambda: True),
            mock.patch.object(cw, "_input_blocked", lambda: None),
            mock.patch.object(cw, "_enum_windows",
                              lambda: windows),
            mock.patch.object(
                ctypes, "windll",
                types.SimpleNamespace(user32=fake), create=True),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_non_string_titles_and_duplicates_sanitised(self):
        self.env([(11, None), (12, 123), (13, "App"),
                  (13, "App"), (True, "Bool"), "junk"])
        out = cw.window_control("list")
        self.assertIn("Open windows (1)", out)
        out = cw.window_control("focus", "App")
        self.assertNotIn("matches", out)

    def test_geometry_echo_bounded(self):
        self.env([(11, "App")])
        out = cw.window_control("move", "App",
                                left="x" * 100000, top=0)
        self.assertLess(len(out), 400)
        out = cw.window_control("move", "App",
                                left=10 ** 5000, top=0)
        self.assertLess(len(out), 400)
        self.assertIn("between", out)

    def test_listable_window_flag_shapes(self):
        fake = types.SimpleNamespace(
            IsWindowVisible=lambda hwnd: "false",
            GetWindowLongW=lambda hwnd, idx: 0)
        self.assertFalse(cw._is_listable_window(fake, None, 5))
        fake = types.SimpleNamespace(
            IsWindowVisible=lambda hwnd: 1,
            GetWindowLongW=lambda hwnd, idx: "0")
        self.assertFalse(cw._is_listable_window(fake, None, 5))

    def test_bool_foreground_not_focused_mark(self):
        self.env([(1, "App")], fg=True)
        out = cw.window_control("list")
        self.assertNotIn("currently focused", out)


class ManipShapeTests(unittest.TestCase):
    def test_pick_echo_bounded_and_title_shapes(self):
        with mock.patch(
                "core.desktop.control._enum_windows",
                lambda: [(1, None), (2, "Other"), (2, "Other")]):
            picked, err = manip._pick_window("x" * 100000)
        self.assertIsNone(picked)
        self.assertLess(len(err), 400)

    def test_resolve_monitor_empty_and_current_shapes(self):
        target, err = manip._resolve_monitor("next", [],
                                             {"index": 1})
        self.assertIsNone(target)
        self.assertIn("Could not read", err)
        mons = [dict(MON), dict(MON2)]
        target, err = manip._resolve_monitor(
            "next", mons, {"index": 0})
        self.assertEqual(target["index"], 2)
        target, err = manip._resolve_monitor(
            "main", [{**MON, "primary": "false"}, dict(MON2)],
            mons[0])
        self.assertEqual(target["index"], 1)
        self.assertIsNot(target["primary"], True)

    def test_pin_toggle_string_success_not_counted(self):
        styles = {11: 0x8}

        class U32:
            def GetWindowLongW(self, hwnd, idx):
                return styles[hwnd]

            def IsWindow(self, hwnd):
                return 1

            def SetWindowPos(self, hwnd, *args):
                styles[hwnd] = 0
                return "false"

        with mock.patch.object(manip, "_is_windows", lambda: True), \
                mock.patch.object(manip, "_input_blocked",
                                  lambda: ""), \
                mock.patch.object(manip, "_user32", lambda: U32()), \
                mock.patch("core.desktop.control._enum_windows",
                           lambda: [(11, "App"), (11, "App")]):
            out = manip.window_pin_toggle_all()
        self.assertIn("refused", out)
        self.assertNotIn("Unpinned 1", out)

    def test_monitor_for_window_duplicate_device_geometry(self):
        mons = [dict(MON), {**MON2, "device": "DISPLAY1"}]
        with mock.patch.object(manip, "_is_windows", lambda: True), \
                mock.patch.object(
                    manip, "_window_rect",
                    lambda hwnd: (2000, 100, 2800, 700)):
            got = manip._monitor_for_window(7, mons)
        self.assertEqual(got["index"], 2)


class TilingShapeTests(unittest.TestCase):
    def tile_env(self, windows, area=None, place=None):
        if area is None:
            area = {"left": 0, "top": 0, "width": 1920,
                    "height": 1040}
        if place is None:
            place = lambda win, cell: dict(cell)
        patches = [
            mock.patch.object(tile, "_is_windows", lambda: True),
            mock.patch.object(tile, "_open_windows",
                              lambda: windows),
            mock.patch.object(tile, "_work_area", lambda: area),
            mock.patch.object(tile, "_place_window", place),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_duplicate_and_junk_entries_counted_once(self):
        windows = [
            {"hwnd": 1, "title": "App", "minimized": False,
             "maximized": False},
            {"hwnd": 1, "title": "App", "minimized": False,
             "maximized": False},
            "junk",
            {"hwnd": True, "title": "Bool", "minimized": False,
             "maximized": False},
        ]
        self.tile_env(windows)
        out = tile.tile_windows("grid")
        self.assertIn("Tiled 1 window", out)

    def test_string_minimized_not_counted_restored(self):
        windows = [{"hwnd": 1, "title": "App",
                    "minimized": "false", "maximized": False}]
        self.tile_env(windows)
        out = tile.tile_windows("grid")
        self.assertIn("Tiled 1 window", out)
        self.assertNotIn("restored to be tiled", out)

    def test_zero_work_area_not_tiled(self):
        windows = [{"hwnd": 1, "title": "App",
                    "minimized": False, "maximized": False}]
        self.tile_env(windows, area={"left": 0, "top": 0,
                                     "width": 0, "height": 0})
        out = tile.tile_windows("grid")
        self.assertIn("couldn't read", out)
        self.assertNotIn("Tiled 1", out)

    def test_malformed_actual_rect_named_not_crash(self):
        windows = [{"hwnd": 1, "title": "App",
                    "minimized": False, "maximized": False}]
        self.tile_env(windows,
                      place=lambda win, cell: {"left": "x"})
        out = tile.tile_windows("grid")
        self.assertIn("Tiled 0 of 1", out)
        self.assertIn("couldn't be moved", out)


class _Desk:
    def __init__(self, number, name=""):
        self.number = number
        self.name = name

    def go(self):
        pass


class _View:
    def __init__(self, mod):
        self.mod = mod

    def is_pinned(self):
        return self.mod.pinned

    def pin(self):
        self.mod.pinned = True

    def unpin(self):
        self.mod.pinned = False

    def move(self, desk):
        self.mod.moved_to = desk
        self.mod.view_desktop = desk

    def get_desktop(self):
        return self.mod.view_desktop


class _Mod:
    def __init__(self):
        self.desks = [_Desk(1, "Main"), _Desk(2, "Work")]
        self.pinned = False
        self.view_desktop = self.desks[0]
        self.moved_to = None

    def get_virtual_desktops(self):
        return list(self.desks)

    def VirtualDesktop(self, current=False):
        return self.desks[0]

    def AppView(self, hwnd):
        return _View(self)


class VirtualDesktopShapeTests(unittest.TestCase):
    def setUp(self):
        self.mod = _Mod()
        dp._pyvda_override = self.mod

    def tearDown(self):
        dp._pyvda_override = None

    def test_duplicate_desktop_number_refused(self):
        self.mod.desks = [_Desk(1, "Main"), _Desk(1, "Copy")]
        out = dp.virtual_desktop_switch("1")
        self.assertIn("More than one desktop is numbered", out)

    def test_desktop_number_shapes_not_truncated(self):
        self.mod.desks = [_Desk(True, "Bool"), _Desk(1.9, "Float")]
        out = dp.virtual_desktop_switch("1")
        self.assertIn("no virtual desktop 1", out)
        self.assertEqual(dp._desk_label(_Desk(1.9, "A")), "A")

    def test_huge_int_spec_refuses_short(self):
        out = dp.virtual_desktop_switch(10 ** 5000)
        self.assertLess(len(out), 200)
        self.assertIn("too long", out)

    def test_pin_string_state_unverified(self):
        class StringView(_View):
            def is_pinned(self):
                return "false"

            def pin(self):
                pass

        self.mod.AppView = lambda hwnd: StringView(self.mod)
        out = dp.virtual_desktop_pin(7, pin=True)
        self.assertIn("unverified", out)
        self.assertNotIn("already pinned", out)

    def test_pinned_window_move_refused_honestly(self):
        self.mod.pinned = True
        out = dp.virtual_desktop_move(7, "2")
        self.assertIn("already shows on all", out)
        self.assertIsNone(self.mod.moved_to)

    def test_match_window_duplicate_hwnd_once(self):
        hwnd, title, refusal = dp._match_window(
            [(11, "Notes"), (11, "Notes"), (True, "Notes"),
             (12, None)], "Notes")
        self.assertEqual(hwnd, 11)
        self.assertIsNone(refusal)

    def test_desktop_action_move_names_actual_desktop(self):
        out = dp.desktop_action("desktop_move", "Notes @Wor",
                                windows=[(11, "Notes")])
        self.assertIn("Work", out)
        self.assertNotIn("desktop Wor.", out)


class AlwaysOnTopTests(unittest.TestCase):
    def test_find_windows_shapes_and_echo(self):
        with mock.patch(
                "core.desktop.control._enum_windows",
                lambda: [(1, None), (2, "Other"), (2, "Other")]):
            matches, err = snd._find_windows("x" * 100000)
        self.assertEqual(matches, [])
        self.assertLess(len(err), 400)

    def test_setwindowpos_string_false_refused(self):
        fake = types.SimpleNamespace(
            SetWindowPos=lambda *args: "false")
        with mock.patch.object(snd, "_is_windows", lambda: True), \
                mock.patch.object(
                    snd, "_pick_window",
                    lambda title: ((11, "App"), "")), \
                mock.patch.object(
                    ctypes, "windll",
                    types.SimpleNamespace(user32=fake),
                    create=True):
            out = snd.window_always_on_top("App", on=True)
        self.assertIn("refused", out)

    def test_window_topmost_shapes_unverified(self):
        fake = types.SimpleNamespace(
            IsWindow=lambda hwnd: "false",
            GetWindowLongW=lambda hwnd, idx: 0x8)
        with mock.patch("sys.platform", "win32"), \
                mock.patch.object(
                    ctypes, "windll",
                    types.SimpleNamespace(user32=fake),
                    create=True):
            got, _evidence = tool_outcome.window_topmost(11)
            bad, _evidence = tool_outcome.window_topmost(True)
        self.assertIsNone(got)
        self.assertIsNone(bad)


class FocusByTextShapeTests(unittest.TestCase):
    def run_focus(self, windows, fake, words=None, phrase="report",
                  hint="", block=None):
        rects = {11: (0, 0, 800, 600), 22: (900, 0, 1700, 600)}
        if words is None:
            words = [{"text": "report", "left": 100, "top": 100,
                      "right": 200, "bottom": 140}]
        patches = [
            mock.patch.object(focus_mod, "_is_windows",
                              lambda: True),
            mock.patch.object(focus_mod, "_user32", lambda: fake),
            mock.patch.object(focus_mod, "_foreground_hwnd",
                              lambda: fake.fg),
            mock.patch.object(focus_mod, "_window_rect",
                              lambda hwnd: rects.get(hwnd)),
            mock.patch.object(focus_mod, "_input_blocked",
                              lambda: None),
            mock.patch.object(focus_mod, "_grab_desktop_frame",
                              lambda: (object(), None)),
            mock.patch.object(
                focus_mod, "_ocr_words_in_rect",
                lambda frame, rect, monitors=None: (words, None)),
            mock.patch.object(focus_mod, "_title_of",
                              lambda hwnd: "Other"),
            mock.patch("core.desktop.control._enum_windows",
                       lambda: windows),
            mock.patch("core.capture_guard.window_capture_block",
                       lambda proc, title: block),
        ]
        for patcher in patches:
            patcher.start()
        try:
            return focus_mod.focus_window_by_text(phrase, hint)
        finally:
            for patcher in patches:
                patcher.stop()

    def fake(self, iconic=None):
        fake = types.SimpleNamespace(fg=99, show=[], setfg=[])
        fake.IsIconic = lambda hwnd: (
            iconic(hwnd) if iconic else False)
        fake.ShowWindow = lambda hwnd, cmd: fake.show.append(
            (hwnd, cmd))
        fake.SetForegroundWindow = lambda hwnd: (
            setattr(fake, "fg", hwnd), fake.setfg.append(hwnd))
        fake.GetForegroundWindow = lambda: fake.fg
        return fake

    def test_maximised_window_not_restored_to_focus(self):
        fake = self.fake()
        out = self.run_focus([(11, "Notes")], fake)
        self.assertIn("Brought 'Notes'", out)
        self.assertEqual(fake.show, [])

    def test_duplicate_hwnd_not_false_ambiguity(self):
        fake = self.fake()
        out = self.run_focus(
            [(11, "Notes"), (11, "Notes"), (12, None),
             (True, "Notes")], fake)
        self.assertIn("Brought 'Notes'", out)

    def test_string_iconic_state_unchecked_named(self):
        fake = self.fake(iconic=lambda hwnd: "false")
        out = self.run_focus([(11, "Notes")], fake)
        self.assertIn("minimised state", out)
        self.assertIn("none shows", out)
        self.assertEqual(fake.setfg, [])

    def test_capture_block_false_does_not_block(self):
        fake = self.fake()
        out = self.run_focus([(11, "Notes")], fake, block=False)
        self.assertIn("Brought 'Notes'", out)

    def test_phrase_echo_bounded(self):
        fake = self.fake()
        out = self.run_focus([(11, "Notes")], fake,
                             phrase="x" * 100000,
                             words=[{"text": "nothing",
                                     "left": 0, "top": 0,
                                     "right": 10, "bottom": 10}])
        self.assertLess(len(out), 600)


if __name__ == "__main__":
    unittest.main()
