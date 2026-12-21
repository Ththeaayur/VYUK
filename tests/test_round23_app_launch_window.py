import ctypes
import sys
import types
import unittest
from unittest import mock

from core.desktop import control_system as cs
from core.desktop import control_window as cw
from core.desktop import pywinctl_wrapper as pw
from core.funnel import tools_handlers_capture_launch as cl
from core.funnel import tools_handlers_frame_launch as fl


class FakeUser32:
    def __init__(self):
        self.fg = 99
        self.show = []
        self.iconic = set()
        self.zoomed = set()
        self.alive = {11, 22}
        self.visible = {11, 22}
        self.raise_iconic = False
        self.raise_zoomed = False

    def ShowWindow(self, hwnd, cmd):
        self.show.append((hwnd, cmd))
        if cmd == 6:
            self.iconic.add(hwnd)
        elif cmd == 9:
            self.iconic.discard(hwnd)
            self.zoomed.discard(hwnd)
        elif cmd == 3:
            self.zoomed.add(hwnd)
        return True

    def SetForegroundWindow(self, hwnd):
        self.fg = hwnd
        return True

    def GetForegroundWindow(self):
        return self.fg

    def IsIconic(self, hwnd):
        if self.raise_iconic:
            raise OSError("unreadable")
        return hwnd in self.iconic

    def IsZoomed(self, hwnd):
        if self.raise_zoomed:
            raise OSError("unreadable")
        return hwnd in self.zoomed

    def PostMessageW(self, hwnd, msg, w, l):
        return 1

    def IsWindow(self, hwnd):
        return hwnd in self.alive

    def IsWindowVisible(self, hwnd):
        return hwnd in self.visible

    def GetWindowTextLengthW(self, hwnd):
        return 0


def window_env(test, windows, fake):
    patches = [
        mock.patch.object(cw, "_routed_backend", lambda: None),
        mock.patch.object(cw, "_is_windows", lambda: True),
        mock.patch.object(cw, "_input_blocked", lambda: None),
        mock.patch.object(cw, "_enum_windows", lambda: list(windows)),
        mock.patch.object(cw, "note_expected_foreground", lambda: None),
        mock.patch.object(ctypes, "windll",
                          types.SimpleNamespace(user32=fake),
                          create=True),
    ]
    for patcher in patches:
        patcher.start()
        test.addCleanup(patcher.stop)
    return fake


class LaunchEvidenceTests(unittest.TestCase):
    def evidence(self, target, titles, foreground=""):
        import core.desktop.control as control
        import core.tool_outcome as outcome
        with mock.patch.object(outcome, "process_running",
                               return_value=(False, "no")), \
                mock.patch.object(control, "_foreground_title",
                                  return_value=foreground), \
                mock.patch.object(
                    control, "_enum_windows",
                    return_value=[(i + 1, t)
                                  for i, t in enumerate(titles)]):
            return fl._launch_evidence(target, 0)

    def test_alias_stems_match_real_titles(self):
        cases = [
            ("taskmgr.exe", "Task Manager"),
            ("ms-settings:", "Settings"),
            ("obs64.exe", "OBS Studio"),
            ("msedge.exe", "News - Microsoft Edge"),
            ("wt.exe", "Windows Terminal"),
            ("code.cmd", "main.py - Visual Studio Code"),
            ("powerpnt.exe", "Deck - PowerPoint"),
            ("calc.exe", "Calculator"),
        ]
        for target, title in cases:
            with self.subTest(target=target):
                self.assertEqual(
                    self.evidence(target, [title]), "window")

    def test_whole_phrase_only(self):
        self.assertIsNone(
            self.evidence("winword.exe", ["Password manager"]))
        self.assertIsNone(
            self.evidence("code.cmd", ["decode.py - Notepad"]))

    def test_preexisting_window_is_not_evidence(self):
        import core.desktop.control as control
        import core.tool_outcome as outcome
        with mock.patch.object(outcome, "process_running",
                               return_value=(False, "no")), \
                mock.patch.object(control, "_foreground_title",
                                  return_value="Mail"), \
                mock.patch.object(
                    control, "_enum_windows",
                    return_value=[(1, "Spotify"), (2, "Mail")]):
            self.assertIsNone(fl._launch_evidence(
                "spotify.exe", 0, before_titles={"Spotify"},
                before_foreground="Mail"))
            self.assertEqual(fl._launch_evidence(
                "spotify.exe", 0, before_titles=set(),
                before_foreground="Mail"), "window")

    def test_existing_window_brought_to_front_is_evidence(self):
        import core.desktop.control as control
        import core.tool_outcome as outcome
        with mock.patch.object(outcome, "process_running",
                               return_value=(False, "no")), \
                mock.patch.object(control, "_foreground_title",
                                  return_value="Spotify"), \
                mock.patch.object(
                    control, "_enum_windows",
                    return_value=[(1, "Spotify")]):
            self.assertEqual(fl._launch_evidence(
                "spotify.exe", 0, before_titles={"Spotify"},
                before_foreground="Mail"), "window")
            self.assertIsNone(fl._launch_evidence(
                "spotify.exe", 0, before_titles={"Spotify"},
                before_foreground="Spotify"))


class StartAppsTests(unittest.TestCase):
    def setUp(self):
        fl._START_APPS_CACHE.update(
            {"fetched_at": None, "apps": []})
        self.addCleanup(fl._START_APPS_CACHE.update,
                        {"fetched_at": None, "apps": []})

    def test_failure_is_not_cached(self):
        calls = []

        def boom(*args, **kwargs):
            calls.append(1)
            raise OSError("powershell missing")

        with mock.patch.object(sys, "platform", "win32"), \
                mock.patch.object(fl.subprocess, "run", boom):
            self.assertEqual(fl._start_apps_inventory(), [])
            self.assertEqual(fl._start_apps_inventory(), [])
        self.assertEqual(len(calls), 2)
        self.assertIsNone(fl._START_APPS_CACHE["fetched_at"])

    def test_dedupe_and_appid_validation(self):
        payload = (
            '[{"Name":"Camera","AppID":"A!App"},'
            '{"Name":"Camera","AppID":"A!App"},'
            '{"Name":"Bad","AppID":"has space"},'
            '{"Name":"Quote","AppID":"a\\"b"},'
            '{"Name":"Store","AppID":"S!App"}]')

        def run(*args, **kwargs):
            return types.SimpleNamespace(
                returncode=0, stdout=payload, stderr="")

        with mock.patch.object(sys, "platform", "win32"), \
                mock.patch.object(fl.subprocess, "run", run):
            apps = fl._start_apps_inventory()
        self.assertEqual(
            apps,
            [{"name": "Camera", "appid": "A!App"},
             {"name": "Store", "appid": "S!App"}])


class LaunchHandlerTests(unittest.TestCase):
    def handler(self):
        return cl.ToolHandlersCaptureLaunchMixin.__new__(
            cl.ToolHandlersCaptureLaunchMixin)

    def test_non_string_name_and_arguments_refuse(self):
        h = self.handler()
        self.assertIn("No application name", h._tool_launch_app(123))
        self.assertIn("not text",
                      h._tool_launch_app("notepad", arguments=5))

    def launch(self, proc, was_running, verify=None):
        h = self.handler()
        with mock.patch.object(cl.shutil, "which",
                               return_value="/tmp/fakeapp.exe"), \
                mock.patch.object(cl.subprocess, "Popen",
                                  return_value=proc), \
                mock.patch.object(cl, "_verify_launch",
                                  return_value=verify), \
                mock.patch.object(cl, "_process_already_running",
                                  return_value=was_running), \
                mock.patch.object(cl, "_launch_snapshot",
                                  return_value=(set(), None)):
            return h._tool_launch_app("fakeapp")

    def test_instant_exit_is_failure(self):
        proc = types.SimpleNamespace(poll=lambda: 3)
        out = self.launch(proc, was_running=False)
        self.assertIn("exited immediately", out)
        self.assertIn("exit code 3", out)

    def test_already_running_named(self):
        proc = types.SimpleNamespace(poll=lambda: 0)
        out = self.launch(proc, was_running=True)
        self.assertIn("already running", out)

    def test_ambiguous_same_name_names_appids(self):
        h = self.handler()
        apps = [{"name": "Camera", "appid": "A!App"},
                {"name": "Camera", "appid": "B!App"}]
        with mock.patch.object(sys, "platform", "win32"), \
                mock.patch.object(cl.shutil, "which",
                                  return_value=None), \
                mock.patch.object(cl, "_start_apps_inventory",
                                  return_value=apps):
            out = h._tool_launch_app("camera")
        self.assertIn("2 apps are all named 'Camera'", out)
        self.assertIn("A!App", out)
        self.assertIn("nothing was launched", out)


class WindowControlTests(unittest.TestCase):
    def test_non_string_action_and_title_refuse(self):
        self.assertIn("Unknown window action",
                      cw.window_control(123))
        self.assertIn("must be text",
                      cw.window_control("focus", 5))

    def test_backend_geometry_refuses_plainly(self):
        backend = types.SimpleNamespace(
            window_control=lambda action, title_substring="": "ok")
        with mock.patch.object(cw, "_routed_backend",
                               return_value=backend):
            out = cw.window_control("move", "Notes", left=1, top=2)
        self.assertIn("only available on Windows", out)

    def test_focus_keeps_maximized_window_maximized(self):
        fake = window_env(self, [(11, "Notes")], FakeUser32())
        fake.zoomed.add(11)
        out = cw.window_control("focus", "Notes")
        self.assertIn("Focused window", out)
        self.assertNotIn((11, 9), fake.show)
        self.assertIn(11, fake.zoomed)

    def test_focus_restores_minimized_and_notes_it(self):
        fake = window_env(self, [(11, "Notes")], FakeUser32())
        fake.iconic.add(11)
        out = cw.window_control("focus", "Notes")
        self.assertIn("restored from minimized", out)
        self.assertIn((11, 9), fake.show)

    def test_focus_already_focused(self):
        fake = window_env(self, [(11, "Notes")], FakeUser32())
        fake.fg = 11
        out = cw.window_control("focus", "Notes")
        self.assertIn("already the focused window", out)
        self.assertEqual(fake.show, [])

    def test_minimize_unverified_and_already(self):
        fake = window_env(self, [(11, "Notes")], FakeUser32())
        fake.raise_iconic = True
        out = cw.window_control("minimize", "Notes")
        self.assertIn("could not be read back", out)
        fake.raise_iconic = False
        fake.iconic.add(11)
        out = cw.window_control("minimize", "Notes")
        self.assertIn("already minimized", out)

    def test_maximize_unverified_and_already(self):
        fake = window_env(self, [(11, "Notes")], FakeUser32())
        fake.raise_zoomed = True
        out = cw.window_control("maximize", "Notes")
        self.assertIn("could not be read back", out)
        fake.raise_zoomed = False
        fake.zoomed.add(11)
        out = cw.window_control("maximize", "Notes")
        self.assertIn("already maximized", out)

    def test_close_hidden_window_names_tray(self):
        fake = window_env(self, [(11, "Chat")], FakeUser32())
        fake.visible.discard(11)
        with mock.patch("time.sleep", lambda s: None):
            out = cw.window_control("close", "Chat")
        self.assertIn("no longer on screen", out)
        self.assertIn("tray", out)

    def test_list_titles_cannot_forge_lines(self):
        window_env(self, [(11, "Evil\nForged"), (22, "Mail")],
                   FakeUser32())
        out = cw.window_control("list")
        self.assertIn("Evil Forged", out)
        self.assertNotIn("\nForged", out)

    def test_geometry_bounds(self):
        _geom, problem = cw._window_geometry_args(
            "move", 10 ** 9, 0, None, None)
        self.assertIn("between -65536 and 65536", problem)
        _geom, problem = cw._window_geometry_args(
            "resize", None, None, 10 ** 9, 10)
        self.assertIn("between -65536 and 65536", problem)
        geom, problem = cw._window_geometry_args(
            "move", -1920, 0, 800, 600)
        self.assertIsNone(problem)
        self.assertEqual(geom["left"], -1920)


class CloseApplicationTests(unittest.TestCase):
    def fake_psutil(self, terminated):
        fake = types.ModuleType("psutil")

        class Proc:
            def __init__(self, pid, name):
                self.info = {"pid": pid, "name": name}

            def terminate(self):
                terminated.append(self.info["pid"])

            def is_running(self):
                return False

            def name(self):
                return "python.exe"

        fake.process_iter = lambda attrs=None: iter(
            [Proc(4242, "notepad.exe")])
        fake.Process = lambda pid: Proc(pid, "python.exe")
        fake.wait_procs = lambda procs, timeout=2: (procs, [])
        return fake

    def test_confirm_must_be_true(self):
        terminated = []
        with mock.patch.object(cs, "_routed_backend",
                               return_value=None), \
                mock.patch.dict(sys.modules,
                                {"psutil": self.fake_psutil(
                                    terminated)}):
            for confirm in ("false", "yes", 1, None):
                out = cs.close_application(
                    "notepad", confirm=confirm)
                self.assertIn("needs confirmation", out)
                self.assertIn("unsaved work", out)
            self.assertEqual(terminated, [])
            out = cs.close_application("notepad", confirm=True)
        self.assertEqual(terminated, [4242])
        self.assertIn("Confirmed closed", out)

    def test_open_path_confirm_must_be_true(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "x.exe"
            target.write_bytes(b"")
            out = cs.open_path(str(target), confirm="false")
        self.assertIn("Blocked", out)


class GeometryWrapperTests(unittest.TestCase):
    def test_move_rejects_bad_geometry_without_backend(self):
        for args in [(float("inf"), 0), (True, 0), ("x", 0),
                     (10 ** 9, 0), (0, 0, 100)]:
            with self.subTest(args=args):
                out = pw.move(1, *args)
                self.assertFalse(out["ok"])
                self.assertIn("bad_geometry", out["reason"])

    def test_resize_rejects_bad_geometry(self):
        for args in [(0, 10), (10.5, 10), (float("nan"), 10),
                     (10 ** 9, 10)]:
            with self.subTest(args=args):
                out = pw.resize(1, *args)
                self.assertFalse(out["ok"])
                self.assertIn("bad_geometry", out["reason"])

    def test_window_place_title_must_be_text(self):
        self.assertIn("give its title as text",
                      pw.window_place(5, position="left"))

    def test_snap_and_monitor_non_string(self):
        from core import skills_hands3_window_manip as manip
        self.assertIn("Unknown snap position",
                      manip.window_snap(5))
        self.assertIn("Which monitor",
                      manip.move_window_to_monitor(5))


if __name__ == "__main__":
    unittest.main()
