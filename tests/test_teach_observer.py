"""Teach-it-once, live capture — Phase 6 (Build plan §3).

Headless tests for ``core/teach_observer.py``. Every test drives
the mapper / validation / session with a fake event source, so
nothing here installs a Windows hook, reads UIA, or touches the
network. The real observer, real UIA targets, and real replay
are covered only by the Windows verification checklist in the
build plan — never by this suite.
"""

import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import teach_observer as teach  # noqa: E402
from core.brain import planner as planner_facade  # noqa: E402
from core.brain import planner_routines as routines  # noqa: E402
from core.brain import planner_storage as storage  # noqa: E402
from core.funnel.tools_registry import tools as registry  # noqa: E402


class FakeObserver:
    """Stand-in for WindowsInputObserver: start/stop only, the
    test feeds events through the session directly."""

    def __init__(self, on_event):
        self.on_event = on_event
        self.started = False
        self.stopped = False
        self.start_calls = 0

    def start(self):
        self.start_calls += 1
        self.started = True
        return ""

    def stop(self):
        self.stopped = True
        self.started = False


def _session(**kwargs):
    kwargs.setdefault("observer", FakeObserver(None))
    kwargs.setdefault("password_probe", lambda: None)
    saved = []
    kwargs.setdefault("save_routine_fn",
                      lambda name, actions: saved.append((name, actions))
                      or f"Routine '{name}' saved with "
                         f"{len(actions)} action(s).")
    session = teach.TeachSession("demo", **kwargs)
    session._saved = saved
    return session


def _type(session, text, window="Untitled - Notepad", control=None):
    for char in text:
        session.feed(teach.ObservedEvent(
            kind="char", text=char, window_title=window,
            control_name=control, source="keyboard"))


class TestMatchesTeachCommand(unittest.TestCase):
    def test_start_variants(self):
        self.assertEqual(teach.matches_teach_command("teach me"),
                         ("start", None))
        self.assertEqual(teach.matches_teach_command("teach me as morning setup"),
                         ("start", "morning setup"))
        self.assertEqual(teach.matches_teach_command("teach me to open notepad"),
                         ("start", None))
        self.assertEqual(teach.matches_teach_command("start teaching"),
                         ("start", None))
        self.assertEqual(teach.matches_teach_command("watch me do this"),
                         ("start", None))

    def test_stop_and_cancel_variants(self):
        self.assertEqual(teach.matches_teach_command("stop teaching"),
                         ("stop", None))
        self.assertEqual(teach.matches_teach_command("stop teaching as morning setup"),
                         ("stop", "morning setup"))
        self.assertEqual(teach.matches_teach_command("done teaching"),
                         ("stop", None))
        self.assertEqual(teach.matches_teach_command("cancel teaching"),
                         ("cancel", None))

    def test_non_matches_fall_through(self):
        for text in ("", "open notepad", "teach me a song",
                     "remember how to do this", "stop the music",
                     "teach me tomorrow"):
            self.assertIsNone(teach.matches_teach_command(text), text)


class TestObserverOnlyInExplicitSession(unittest.TestCase):
    def test_feed_before_start_is_ignored(self):
        session = _session()
        session.feed(teach.ObservedEvent(
            kind="click", control_name="Save", window_title="Notepad"))
        self.assertEqual(session.steps, [])

    def test_start_and_stop_cleanly(self):
        fake = FakeObserver(None)
        session = _session(observer=fake)
        self.assertEqual(session.start(), "")
        self.assertTrue(session.active)
        self.assertTrue(fake.started)
        result = session.stop()
        self.assertIn("nothing was recorded", result)
        self.assertFalse(session.active)
        self.assertTrue(fake.stopped)

    def test_real_observer_refuses_on_linux(self):
        # No injected observer: the real one is Windows-only.
        session = teach.TeachSession(
            "demo", password_probe=lambda: None)
        problem = session.start()
        self.assertIn("needs Windows", problem)
        self.assertFalse(session.active)
        self.assertFalse(teach.teach_session_active())

    def test_module_level_start_refuses_on_linux(self):
        result = teach.start_teach_session()
        self.assertIn("needs Windows", result)
        self.assertFalse(teach.teach_session_active())
        self.assertIn("isn't on", teach.stop_teach_session())

    def test_second_start_refused_while_active(self):
        session = _session(observer=FakeObserver(None))
        self.assertEqual(session.start(), "")
        self.assertIn("already on", session.start())
        session.cancel()


class TestEventToToolMapping(unittest.TestCase):
    def _started(self, **kwargs):
        session = _session(**kwargs)
        self.assertEqual(session.start(), "")
        return session

    def test_click_with_control_maps_to_uia_click(self):
        session = self._started()
        session.feed(teach.ObservedEvent(
            kind="click", x=10, y=20, control_name="Save",
            control_type="Button", window_title="Notepad",
            source="mouse"))
        self.assertEqual(session.steps, [{
            "tool": "uia_click_control",
            "args": {"name": "Save", "window_title": "Notepad"},
            "verify": {"kind": "ok"},
        }])
        session.cancel()

    def test_typed_chars_flush_to_one_type_step(self):
        session = self._started()
        _type(session, "hello")
        session.feed(teach.ObservedEvent(
            kind="hotkey", keys="enter", source="keyboard"))
        self.assertEqual(session.steps, [
            {"tool": "type_text", "args": {"text": "hello"},
             "verify": {"kind": "ok"}},
            {"tool": "press_hotkey", "args": {"keys": "enter"},
             "verify": {"kind": "ok"}},
        ])
        session.cancel()

    def test_typed_text_into_named_field_uses_uia_type(self):
        session = self._started()
        _type(session, "quarterly report", control="Search")
        session.feed(teach.ObservedEvent(
            kind="hotkey", keys="enter", source="keyboard"))
        self.assertEqual(session.steps[0]["tool"], "uia_type_text")
        self.assertEqual(session.steps[0]["args"]["name"], "Search")
        self.assertEqual(session.steps[0]["args"]["text"],
                         "quarterly report")
        session.cancel()

    def test_hotkey_and_launch_and_focus_map(self):
        session = self._started()
        session.feed(teach.ObservedEvent(
            kind="hotkey", keys="ctrl+s", source="keyboard"))
        session.feed(teach.ObservedEvent(
            kind="launch", app_name="notepad",
            window_title="Untitled - Notepad", source="window"))
        session.feed(teach.ObservedEvent(
            kind="focus", window_title="Calculator", source="window"))
        self.assertEqual(
            [s["tool"] for s in session.steps],
            ["press_hotkey", "launch_application", "window_control"])
        self.assertEqual(session.steps[1]["args"],
                         {"app_name": "notepad"})
        self.assertEqual(session.steps[2]["args"],
                         {"action": "focus",
                          "title_substring": "Calculator"})
        session.cancel()

    def test_three_step_task_maps_in_order(self):
        session = self._started()
        session.feed(teach.ObservedEvent(
            kind="launch", app_name="notepad", source="window"))
        session.feed(teach.ObservedEvent(
            kind="click", x=5, y=5, control_name="Text editor",
            window_title="Untitled - Notepad", source="mouse"))
        _type(session, "shopping list")
        result = session.stop()
        self.assertIn("saved with 3 action(s)", result)
        name, actions = session._saved[0]
        self.assertEqual(name, "demo")
        self.assertEqual([a["tool"] for a in actions],
                         ["launch_application", "uia_click_control",
                          "type_text"])
        self.assertEqual(actions[2]["args"], {"text": "shopping list"})


class TestAmbiguousEventsHalt(unittest.TestCase):
    def test_click_with_no_control_halts_without_guessing(self):
        session = _session(observer=FakeObserver(None))
        self.assertEqual(session.start(), "")
        reason = session.feed(teach.ObservedEvent(
            kind="click", x=400, y=300, control_name=None,
            window_title="Notepad", source="mouse"))
        self.assertIn("no identifiable control", reason)
        self.assertIn("400", reason)
        self.assertFalse(session.active)
        self.assertEqual(session.steps, [])
        self.assertEqual(session._saved, [])

    def test_unmapped_key_halts_without_guessing(self):
        session = _session(observer=FakeObserver(None))
        self.assertEqual(session.start(), "")
        reason = session.feed(teach.ObservedEvent(
            kind="hotkey", keys="vk-999", source="keyboard"))
        self.assertIn("no funnel-tool equivalent", reason)
        self.assertFalse(session.active)
        self.assertEqual(session._saved, [])

    def test_halted_session_saves_nothing_on_stop(self):
        session = _session(observer=FakeObserver(None))
        self.assertEqual(session.start(), "")
        session.feed(teach.ObservedEvent(
            kind="click", x=1, y=1, control_name=None, source="mouse"))
        self.assertIn("isn't on", session.stop())


class TestPasswordAndCredentialRefusal(unittest.TestCase):
    def test_password_field_click_refuses_and_stores_nothing(self):
        fake = FakeObserver(None)
        session = _session(observer=fake)
        self.assertEqual(session.start(), "")
        _type(session, "hello")
        reason = session.feed(teach.ObservedEvent(
            kind="click", x=10, y=10, control_name="Password",
            is_password_field=True, source="mouse"))
        self.assertIn("password field", reason)
        self.assertFalse(session.active)
        self.assertTrue(fake.stopped)
        self.assertEqual(session.steps, [])
        self.assertEqual(session._saved, [])

    def test_password_probe_refusal_at_flush_stores_nothing(self):
        session = _session(
            observer=FakeObserver(None),
            password_probe=lambda: (
                "Refused: the focused field looks like a password "
                "field — I won't type into it."))
        self.assertEqual(session.start(), "")
        _type(session, "hunter2")
        reason = session.feed(teach.ObservedEvent(
            kind="hotkey", keys="enter", source="keyboard"))
        self.assertIn("password field", reason)
        self.assertFalse(session.active)
        self.assertEqual(session._saved, [])

    def test_credential_shaped_text_refuses_and_stores_nothing(self):
        session = _session(observer=FakeObserver(None))
        self.assertEqual(session.start(), "")
        _type(session, "my password is hunter2")
        reason = session.feed(teach.ObservedEvent(
            kind="hotkey", keys="enter", source="keyboard"))
        self.assertIn("credential", reason)
        self.assertFalse(session.active)
        self.assertEqual(session._saved, [])

    def test_cancel_discards_everything(self):
        session = _session(observer=FakeObserver(None))
        self.assertEqual(session.start(), "")
        _type(session, "hello")
        self.assertIn("cancelled", session.cancel())
        self.assertEqual(session.steps, [])
        self.assertEqual(session._saved, [])


class TestFieldValidation(unittest.TestCase):
    def test_valid_steps_pass(self):
        steps = [
            {"tool": "launch_application",
             "args": {"app_name": "notepad"}},
            {"tool": "uia_click_control",
             "args": {"name": "Save", "window_title": "Notepad"}},
            {"tool": "type_text", "args": {"text": "hello"}},
        ]
        self.assertEqual(
            teach.validate_taught_steps(
                steps, known_tools={
                    "launch_application", "uia_click_control",
                    "type_text", "press_hotkey", "window_control",
                    "uia_type_text"}),
            [])

    def test_each_bad_step_names_step_and_reason(self):
        steps = [
            {"tool": "type_text", "args": {"text": "  "}},
            {"tool": "no_such_tool", "args": {}},
            {"tool": "launch_application",
             "args": {"app_name": "notepad; rm -rf /"}},
            {"tool": "uia_click_control", "args": {"name": ""}},
            {"tool": "press_hotkey", "args": {"keys": "vk-999"}},
            {"tool": "type_text",
             "args": {"text": "my password is hunter2"}},
        ]
        problems = teach.validate_taught_steps(
            steps, known_tools={
                "launch_application", "uia_click_control",
                "type_text", "press_hotkey", "window_control",
                "uia_type_text"})
        self.assertEqual(len(problems), 6)
        for index in range(1, 7):
            self.assertTrue(
                any(p.startswith(f"step {index} ") for p in problems),
                problems)
        self.assertIn("credential", problems[5])

    def test_stop_refuses_to_save_a_bad_step(self):
        session = _session(observer=FakeObserver(None))
        self.assertEqual(session.start(), "")
        # White-box: a mapped step that fails validation.
        session.steps.append(
            {"tool": "type_text", "args": {"text": ""},
             "verify": {"kind": "ok"}})
        result = session.stop()
        self.assertIn("NOT saved", result)
        self.assertIn("step 1", result)
        self.assertIn("no text to type", result)
        self.assertEqual(session._saved, [])

    def test_unknown_tool_refused_by_live_registry_fallback(self):
        problems = teach.validate_taught_steps(
            [{"tool": "no_such_tool", "args": {}}],
            known_tools={"type_text"})
        self.assertEqual(len(problems), 1)
        self.assertIn("not a registered tool", problems[0])


class TestSaveAndReplayViaRoutinePath(unittest.TestCase):
    """A taught routine is saved with save_routine and replayed
    with run_routine — the existing routine path, no second store."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._path = pathlib.Path(self._tmp.name) / "routines.json"
        self._patches = [
            mock.patch.object(storage, "_ROUTINES_PATH", self._path),
            mock.patch.object(routines, "_ROUTINES_PATH", self._path),
            # _load_routines resolves the path through the planner
            # facade at call time (planner_storage B23 live-read).
            mock.patch.object(
                planner_facade, "_ROUTINES_PATH", self._path),
        ]
        for patch in self._patches:
            patch.start()

    def tearDown(self):
        for patch in self._patches:
            patch.stop()
        self._tmp.cleanup()

    def _teach_three_steps(self):
        session = teach.TeachSession(
            "morning notes", observer=FakeObserver(None),
            password_probe=lambda: None,
            save_routine_fn=routines.save_routine)
        self.assertEqual(session.start(), "")
        session.feed(teach.ObservedEvent(
            kind="launch", app_name="notepad", source="window"))
        session.feed(teach.ObservedEvent(
            kind="click", x=5, y=5, control_name="Text editor",
            window_title="Untitled - Notepad", source="mouse"))
        _type(session, "shopping list")
        result = session.stop()
        self.assertIn("saved with 3 action(s)", result)
        return result

    def test_taught_routine_replays_via_run_routine(self):
        self._teach_three_steps()
        calls = []

        def _fake_execute(tool, args, **_kwargs):
            calls.append((tool, args))
            return {"status": "success", "result": "ok"}

        with mock.patch.object(registry, "execute", _fake_execute):
            receipt = teach.replay_taught_routine("morning notes")
        self.assertIn("all 3 action(s) completed", receipt)
        self.assertEqual(
            [tool for tool, _args in calls],
            ["launch_application", "uia_click_control", "type_text"])
        self.assertEqual(calls[2][1], {"text": "shopping list"})

    def test_replay_halts_on_step_failure(self):
        self._teach_three_steps()
        calls = []

        def _failing_execute(tool, args, **_kwargs):
            calls.append(tool)
            if tool == "uia_click_control":
                return {"status": "error",
                        "message": "no control named 'Text editor'"}
            return {"status": "success", "result": "ok"}

        with mock.patch.object(registry, "execute", _failing_execute):
            receipt = teach.replay_taught_routine("morning notes")
        self.assertIn("stopped at step 2", receipt)
        self.assertNotIn("type_text", calls)

    def test_saved_routine_is_listed_by_list_routines(self):
        self._teach_three_steps()
        self.assertIn("morning notes", routines.list_routines())


if __name__ == "__main__":
    unittest.main()
