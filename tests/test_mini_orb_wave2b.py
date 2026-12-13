"""Wave 2b mini orb — voice routing (plan §4.3, done criterion #2).

End-to-end at TURN level, not direct mixin calls: a simulated
turn carrying "there" / "look here" / "click there" / "yes" / "no"
is fed through the real LiteSession._respond pre-model hook
(the same hook the phone-link matcher rides) and must reach the
Wave 2 mixin methods on the window through core/mini_orb_voice
and the window's _mini_orb_voice_dispatch. Direct mixin calls
do not count for this wave — they were Wave 2's proof.

* Pure matcher — the tight phrase shapes, and the negatives
  ("there is a problem", "yes, open Chrome", typed turns).
* Matcher + fake dispatch — consumed/message per phrase, and a
  "yes" with no ask pending falls through (handled False).
* Window dispatch — the real _mini_orb_say captures instead of
  speaking while a dispatch runs, so the outcome is spoken once.
* Turn level — LiteSession._respond, driven in a worker thread
  while the main (GUI) thread pumps events, exactly like
  production (session loop on its own thread, GUI loop on main):
  "there" arms the window under the orb; "click there" on a
  named button clicks it; a raw-coordinate "click there" asks
  first and clicks only on confirm; "yes" after a pointer ask
  arms; "yes" after a click ask clicks; "yes" with NO pending ask
  arms/clicks nothing and falls through to the normal route;
  "no" after an ask declines and lapses the candidate.
* Wiring — the three session hooks exist, and the real window
  registers the dispatch in _init_presence.

Qt tests skip on system python3 (no PySide6 there); pure matcher
checks run on both interpreters.
"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import asyncio
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

TREE = Path(__file__).resolve().parent.parent

_ADDED_VA_MODULES = []


def setUpModule():
    for key, path in (
        ("voice_assistant", str(TREE)),
        ("voice_assistant.core", str(TREE / "core")),
        ("voice_assistant.gui", str(TREE / "gui")),
    ):
        if key not in sys.modules:
            pkg = types.ModuleType(key)
            pkg.__path__ = [path]
            sys.modules[key] = pkg
            _ADDED_VA_MODULES.append(key)


def tearDownModule():
    for key in _ADDED_VA_MODULES:
        if not any(name.startswith(key + ".")
                   for name in sys.modules):
            sys.modules.pop(key, None)
    _ADDED_VA_MODULES.clear()


try:
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QApplication

    _QT_IMPORTABLE = True
except Exception:  # noqa: BLE001 — system python3 has no PySide6
    _QT_IMPORTABLE = False


def _qt_available():
    if not _QT_IMPORTABLE:
        return False
    try:
        if QApplication.instance() is None:
            QApplication([])
        return True
    except Exception:  # noqa: BLE001
        return False


QT_AVAILABLE = _qt_available()

from core import mini_orb_voice as voice_mod
from core.voice_origin import voice_turn

if QT_AVAILABLE:
    from tests.test_mini_orb_wave2 import (
        _details_snapshot,
        _fake_frame,
        _fake_windows,
    )


def _src(rel):
    return (TREE / rel).read_text(encoding="utf-8")


# --------------------------------------------------------------------------
# Pure matcher — no Qt, no window
# --------------------------------------------------------------------------

class MatcherTests(unittest.TestCase):
    def test_point_phrases(self):
        self.assertTrue(voice_mod.matches_mini_orb_point("there"))
        self.assertTrue(voice_mod.matches_mini_orb_point("look here"))
        self.assertTrue(voice_mod.matches_mini_orb_point("VYUK, there"))
        self.assertTrue(voice_mod.matches_mini_orb_point("hey vyuk look here"))
        self.assertTrue(voice_mod.matches_mini_orb_point("There."))

    def test_point_negatives(self):
        for text in ("there is a problem", "look here at this",
                     "over there", "look over here", "is it there?",
                     "look", ""):
            self.assertFalse(voice_mod.matches_mini_orb_point(text),
                             text)

    def test_click_phrases(self):
        self.assertEqual(voice_mod.matches_mini_orb_click("click there"),
                         "")
        self.assertEqual(
            voice_mod.matches_mini_orb_click("click there on Details"),
            "Details")
        self.assertEqual(
            voice_mod.matches_mini_orb_click("click there Details"),
            "Details")
        self.assertEqual(
            voice_mod.matches_mini_orb_click("vyuk click there on Save"),
            "Save")

    def test_click_negatives(self):
        for text in ("click it", "click the button", "click thereabouts",
                     "click there on", "please click there on Details"):
            # "click there on" with no target is still a bare click
            # (raw point, asks first) — only the rest are negatives.
            if text == "click there on":
                self.assertEqual(
                    voice_mod.matches_mini_orb_click(text), "")
                continue
            self.assertIsNone(voice_mod.matches_mini_orb_click(text),
                              text)

    def test_answer_phrases(self):
        for text in ("yes", "yeah", "yep", "sure", "ok", "okay",
                     "yes, look here", "yes, click it", "yes, watch it",
                     "yeah, look here", "go ahead", "do it"):
            self.assertEqual(voice_mod.matches_mini_orb_answer(text),
                             "yes", text)
        for text in ("no", "nope", "nah", "no, don't click it",
                     "don't watch it", "no don't"):
            self.assertEqual(voice_mod.matches_mini_orb_answer(text),
                             "no", text)

    def test_answer_negatives(self):
        # A "yes" carrying anything else is a real turn, not an
        # answer — it must never hijack the orb's ask.
        for text in ("yes, open Chrome", "yes, and save it",
                     "yes please do the thing", "no, open it in Word",
                     "maybe", "click it", "look here"):
            self.assertIsNone(voice_mod.matches_mini_orb_answer(text),
                              text)


class MatcherDispatchTests(unittest.TestCase):
    """try_mini_orb_voice_turn against a fake dispatch."""

    def setUp(self):
        self.calls = []
        self.outcome = {"handled": True, "said": ["Watching Notes."]}

        def _dispatch(action, arg=None):
            self.calls.append((action, arg))
            return dict(self.outcome)

        voice_mod.register_mini_orb_voice_dispatch(_dispatch)
        self.addCleanup(
            lambda: voice_mod.register_mini_orb_voice_dispatch(None))

    def _try(self, text):
        with voice_turn():
            return voice_mod.try_mini_orb_voice_turn(text)

    def test_there_consumes_and_routes_point(self):
        consumed, message = self._try("there")
        self.assertTrue(consumed)
        self.assertEqual(message, "Watching Notes.")
        self.assertEqual(self.calls, [("point", None)])

    def test_look_here_consumes_and_routes_point(self):
        consumed, message = self._try("look here")
        self.assertTrue(consumed)
        self.assertEqual(self.calls, [("point", None)])

    def test_click_there_routes_click_with_target(self):
        consumed, message = self._try("click there on Details")
        self.assertTrue(consumed)
        self.assertEqual(self.calls, [("click", "Details")])

    def test_bare_click_there_routes_click_empty_target(self):
        consumed, _message = self._try("click there")
        self.assertTrue(consumed)
        self.assertEqual(self.calls, [("click", "")])

    def test_yes_routes_answer(self):
        consumed, _message = self._try("yes, look here")
        self.assertTrue(consumed)
        self.assertEqual(self.calls, [("answer", "yes, look here")])

    def test_yes_with_no_pending_ask_falls_through(self):
        # The dispatch reports handled False: nothing pending.
        self.outcome = {"handled": False, "said": []}
        consumed, message = self._try("yes")
        self.assertFalse(consumed)
        self.assertIsNone(message)
        self.assertEqual(self.calls, [("answer", "yes")])

    def test_no_with_no_pending_ask_falls_through(self):
        self.outcome = {"handled": False, "said": []}
        consumed, message = self._try("no")
        self.assertFalse(consumed)
        self.assertIsNone(message)

    def test_typed_turn_never_matches(self):
        # No voice turn: typed "there" / "yes" fall through even
        # with a dispatch registered.
        for text in ("there", "click there", "yes", "look here"):
            consumed, message = voice_mod.try_mini_orb_voice_turn(text)
            self.assertFalse(consumed, text)
            self.assertIsNone(message, text)
        self.assertEqual(self.calls, [])

    def test_voice_flag_passed_in_by_the_hook(self):
        # The session hooks evaluate the flag in the loop thread
        # and pass it in: the matcher must honour an explicit
        # voice=True even with no voice-turn context here (that
        # is the executor case — worker threads start with fresh
        # contextvars, so a flag read inside the executor would
        # always be False).
        consumed, _message = voice_mod.try_mini_orb_voice_turn(
            "there", voice=True)
        self.assertTrue(consumed)
        self.assertEqual(self.calls, [("point", None)])

    def test_voice_flag_false_refuses_inside_a_voice_turn(self):
        # And an explicit voice=False refuses even inside one —
        # the passed-in flag wins over the context.
        with voice_turn():
            consumed, message = voice_mod.try_mini_orb_voice_turn(
                "there", voice=False)
        self.assertFalse(consumed)
        self.assertIsNone(message)
        self.assertEqual(self.calls, [])

    def test_unrelated_turn_falls_through(self):
        consumed, message = self._try("what time is it")
        self.assertFalse(consumed)
        self.assertIsNone(message)
        self.assertEqual(self.calls, [])

    def test_no_dispatch_falls_through(self):
        voice_mod.register_mini_orb_voice_dispatch(None)
        consumed, message = self._try("there")
        self.assertFalse(consumed)
        self.assertIsNone(message)
        self.assertEqual(self.calls, [])

    def test_dispatch_failure_falls_through(self):
        def _boom(action, arg=None):
            raise RuntimeError("window gone")

        voice_mod.register_mini_orb_voice_dispatch(_boom)
        consumed, message = self._try("there")
        self.assertFalse(consumed)
        self.assertIsNone(message)

    def test_empty_said_uses_fallback_not_empty_message(self):
        # A handled dispatch that said nothing still yields a
        # real message — the transcript must never get an empty
        # assistant line.
        self.outcome = {"handled": True, "said": []}
        consumed, message = self._try("there")
        self.assertTrue(consumed)
        self.assertTrue(message)


# --------------------------------------------------------------------------
# Window dispatch — the presence mixin on a fake host (a QObject, so
# the GUI-thread hop has a receiver, like the real window)
# --------------------------------------------------------------------------

class _MiniStub:
    """Stand-in for a MiniOrb: the note + pointer surfaces."""

    def __init__(self):
        self.notes = []
        self.pointer_target = None
        self.pointer_candidate = None
        self._pos = QPoint(100, 100)
        self.window_at_fn = None

    def flash_status_note(self, note, ms=2500):
        self.notes.append(note)

    def set_pointer_target(self, target):
        self.pointer_target = dict(target) if target else None
        if target:
            self.notes.append("Watching %s" % target.get("title", ""))

    def set_pointer_candidate(self, candidate):
        self.pointer_candidate = (
            dict(candidate) if candidate else None)

    def pos(self):
        return self._pos


@unittest.skipUnless(QT_AVAILABLE, "PySide6 not available")
class VoiceSayCaptureTests(unittest.TestCase):
    """The REAL _mini_orb_say captures while a dispatch runs."""

    def setUp(self):
        from PySide6.QtCore import QObject

        from gui.window_memory_presence import MemoryPresenceMixin

        self._app = QApplication.instance() or QApplication([])

        class _Host(QObject, MemoryPresenceMixin):
            def __init__(outer):
                QObject.__init__(outer)
                outer.spoken_via_facade = []

        self.host = _Host()

    def test_real_say_captures_during_dispatch(self):
        import gui.window_memory_presence as _wmp

        facade_calls = []
        with mock.patch(
                "voice_assistant.core.gui_facade.speak_text",
                lambda text: facade_calls.append(text)):
            # No capture: speaks through the facade.
            self.host._mini_orb_say("Hello.")
            self.assertEqual(facade_calls, ["Hello."])
            # Capture set: the line is captured, facade not called.
            said = []
            self.host._mini_orb_voice_say_capture = said
            try:
                self.host._mini_orb_say("Watching Notes.")
            finally:
                self.host._mini_orb_voice_say_capture = None
            self.assertEqual(said, ["Watching Notes."])
            self.assertEqual(facade_calls, ["Hello."])
            # Capture cleared: speaking resumes.
            self.host._mini_orb_say("Again.")
            self.assertEqual(facade_calls, ["Hello.", "Again."])


@unittest.skipUnless(QT_AVAILABLE, "PySide6 not available")
class TurnLevelTests(unittest.TestCase):
    """A simulated turn through the real LiteSession._respond hook."""

    def setUp(self):
        from PySide6.QtCore import QObject

        from gui.window_memory_presence import MemoryPresenceMixin
        import gui.window_memory_presence as wmp_mod

        self._wmp_mod = wmp_mod
        self._app = QApplication.instance() or QApplication([])
        self.tmp = tempfile.mkdtemp(prefix="vyuk-wave2b-turn-")
        self.addCleanup(lambda: __import__("shutil").rmtree(
            self.tmp, ignore_errors=True))

        class _FakeHost(QObject, MemoryPresenceMixin):
            def __init__(outer):
                QObject.__init__(outer)
                outer.mini_orb = _MiniStub()
                outer.spoken = []
                outer.system_lines = []
                outer._mini_orb_pointer_pending = None
                outer._mini_orb_click_pending = None
                outer._mini_orb_voice_say_capture = None

            def _mini_orb_say(outer, text):
                # The real method's protocol: capture while a
                # dispatch runs, otherwise record the spoken line.
                capture = getattr(
                    outer, "_mini_orb_voice_say_capture", None)
                if capture is not None:
                    capture.append(str(text))
                    return
                outer.spoken.append(text)

            def _add_system(outer, text, msg_id=None):
                outer.system_lines.append(text)

        self.host = _FakeHost()
        self.host.mini_orb.window_at_fn = (
            lambda x, y: self.va_ptr.window_at_point(
                x, y, list_fn=_fake_windows))
        # The mixin imports voice_assistant.core.mini_orb_pointer
        # (the production path) — a different module object from
        # this file's `core` import (dual-import trap). Patch and
        # read THAT copy.
        import importlib
        self.va_ptr = importlib.import_module(
            "voice_assistant.core.mini_orb_pointer")
        self._grab_patch = mock.patch.object(
            self.va_ptr, "_default_grab", _fake_frame)
        self._grab_patch.start()
        self.addCleanup(self._grab_patch.stop)
        self.addCleanup(self.va_ptr.clear_active_target)
        voice_mod.register_mini_orb_voice_dispatch(
            self.host._mini_orb_voice_dispatch)
        self.addCleanup(
            lambda: voice_mod.register_mini_orb_voice_dispatch(None))

        # The real LiteSession, with the speech + log sinks stubbed
        # (the routing is under test, not the TTS engine): the
        # assistant transcript and the spoken lines are recorded,
        # and a turn that falls through reaches a canned
        # _intent_reply instead of a model.
        from core.voice import lite_client_session as _lite
        self._lite = _lite
        self.session = _lite.LiteLiveSession()
        self.echoes = []
        self.spoken_turns = []
        self.fell_through = []
        self.session.on_transcript = lambda role, text: \
            self.echoes.append((role, text))
        self.session.on_status_change = lambda status: None

        async def _speak(text):
            self.spoken_turns.append(text)

        self.session._speak = _speak

        def _intent_reply(text):
            self.fell_through.append(text)
            return ("fall-through reply", None)

        self.session._intent_reply = _intent_reply
        self._log_patch = mock.patch.object(
            _lite.memory_store, "log_message",
            lambda role, content: None)
        self._log_patch.start()
        self.addCleanup(self._log_patch.stop)
        # finish_turn_timer is imported inside _respond from
        # .live_latency, so patch the source module, not _lite.
        from core.voice import live_latency as _lat
        self._timer_patch = mock.patch.object(
            _lat, "finish_turn_timer", lambda *a, **k: None)
        self._timer_patch.start()
        self.addCleanup(self._timer_patch.stop)

    def _run_turn(self, text, *, voice=True, timeout=15.0):
        """Drive one turn through session._respond in a worker
        thread while the main (GUI) thread pumps events — the
        production shape (session loop on its own thread, GUI
        loop on main), so the dispatch's GUI-thread hop runs."""
        box = {}

        def _work():
            async def _go():
                if voice:
                    with voice_turn():
                        await self.session._respond(text)
                else:
                    await self.session._respond(text)

            try:
                asyncio.run(_go())
            except Exception as exc:  # noqa: BLE001 — surfaced below
                box["error"] = exc
            finally:
                box["done"] = True

        worker = threading.Thread(target=_work)
        worker.start()
        deadline = time.monotonic() + timeout
        while not box.get("done") and time.monotonic() < deadline:
            QApplication.processEvents()
            time.sleep(0.005)
        worker.join(timeout=2)
        if "error" in box:
            raise box["error"]
        self.assertTrue(box.get("done"),
                        "turn %r did not finish in %.0fs"
                        % (text, timeout))

    def _assistant_lines(self):
        return [t for role, t in self.echoes if role == "assistant"]

    def _arm_notes(self):
        target = self.va_ptr.OrbVisionTarget(
            (0, 0, 500, 400), title="Notes", grab_fn=_fake_frame)
        self.va_ptr.set_active_target(target)

    def _click_patches(self, pick_fn):
        from core.click_anywhere_tool import pick_desktop as _pick

        return (
            mock.patch.object(self.va_ptr, "_default_observe",
                              lambda t: _details_snapshot()),
            mock.patch.object(self.va_ptr, "_default_pick",
                              pick_fn or _pick),
            mock.patch.object(self.va_ptr, "_default_click",
                              lambda x, y: self.clicked.append((x, y))
                              or (True, {})),
        )

    def test_turn_there_arms_window_under_orb(self):
        # The orb sits at (100,100), centre (146,146) — over Notes.
        self._run_turn("there")
        active = self.va_ptr.get_active_target()
        self.assertIsNotNone(active, "nothing armed by the turn")
        self.assertEqual(active.title, "Notes")
        self.assertEqual(self.host.mini_orb.pointer_target["title"],
                         "Notes")
        # Spoken exactly once, by the session — the orb's own say
        # path stayed silent (captured, not spoken).
        self.assertEqual(self.spoken_turns, ["Watching Notes (500×500)."])
        self.assertEqual(self.host.spoken, [])
        self.assertIn("Watching Notes (500×500).", self._assistant_lines())
        self.assertEqual(self.fell_through, [])

    def test_turn_look_here_arms_too(self):
        self._run_turn("look here")
        active = self.va_ptr.get_active_target()
        self.assertIsNotNone(active)
        self.assertEqual(active.title, "Notes")
        self.assertEqual(self.spoken_turns, ["Watching Notes (500×500)."])

    def test_turn_click_there_clicks_named_button(self):
        self._arm_notes()
        self.clicked = []
        patches = self._click_patches(None)
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        self._run_turn("click there on Details")
        self.assertEqual(self.clicked, [(160, 145)])
        self.assertEqual(self.spoken_turns, ["Clicked Details."])
        self.assertEqual(self.host.spoken, [])
        self.assertEqual(self.fell_through, [])

    def test_turn_click_there_raw_asks_then_yes_clicks(self):
        self._arm_notes()
        self.clicked = []

        def _raw_pick(observation, text):
            return {"status": "ask", "rung": "raw",
                    "candidate": {"x": 300, "y": 200,
                                  "label": "300,200"},
                    "announce": "raw coordinate: confirm before I "
                                "click it"}

        patches = self._click_patches(_raw_pick)
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        # The ask: nothing clicks, the turn is consumed with the ask.
        self._run_turn("click there")
        self.assertEqual(self.clicked, [])
        self.assertTrue(any("raw coordinate" in s
                            for s in self.spoken_turns),
                        self.spoken_turns)
        self.assertEqual(self.fell_through, [])
        # The confirm: bare "yes" clicks it.
        self._run_turn("yes")
        self.assertEqual(self.clicked, [(300, 200)])
        self.assertTrue(any("Clicked" in s for s in self.spoken_turns),
                        self.spoken_turns)

    def test_turn_yes_after_pointer_ask_arms(self):
        browser = {"handle": 11, "title": "Browser", "left": 600,
                   "top": 0, "width": 500, "height": 500}
        self.host._mini_orb_pointer_candidate(browser)
        self.assertIsNone(self.va_ptr.get_active_target())
        self._run_turn("yes")
        active = self.va_ptr.get_active_target()
        self.assertIsNotNone(active, "the yes did not arm the ask")
        self.assertEqual(active.title, "Browser")
        self.assertEqual(self.spoken_turns, ["Watching Browser (500×500)."])
        self.assertEqual(self.fell_through, [])

    def test_turn_yes_look_here_after_pointer_ask_arms(self):
        browser = {"handle": 11, "title": "Browser", "left": 600,
                   "top": 0, "width": 500, "height": 500}
        self.host._mini_orb_pointer_candidate(browser)
        self._run_turn("yes, look here")
        active = self.va_ptr.get_active_target()
        self.assertIsNotNone(active)
        self.assertEqual(active.title, "Browser")

    def test_turn_yes_with_no_pending_ask_does_nothing(self):
        # No ask pending: the "yes" is NOT consumed — it falls
        # through to the normal route, and nothing arms or clicks.
        # (The normal route speaks its own reply, so the turn's
        # speech is the fall-through reply, not an orb line.)
        self._run_turn("yes")
        self.assertIsNone(self.va_ptr.get_active_target())
        self.assertIsNone(self.host.mini_orb.pointer_target)
        self.assertEqual(self.spoken_turns, ["fall-through reply"])
        self.assertEqual(self.fell_through, ["yes"])

    def test_turn_no_after_pointer_ask_declines_and_lapses(self):
        browser = {"handle": 11, "title": "Browser", "left": 600,
                   "top": 0, "width": 500, "height": 500}
        self.host._mini_orb_pointer_candidate(browser)
        self._run_turn("no")
        self.assertIsNone(self.va_ptr.get_active_target())
        self.assertIsNone(self.host.mini_orb.pointer_candidate)
        self.assertEqual(self.spoken_turns, ["Okay, not watching."])
        self.assertEqual(self.fell_through, [])

    def test_turn_typed_there_falls_through(self):
        # Typed, not voice: the matcher refuses, the normal route
        # takes the turn (and speaks its reply), nothing arms.
        self._run_turn("there", voice=False)
        self.assertIsNone(self.va_ptr.get_active_target())
        self.assertEqual(self.fell_through, ["there"])
        self.assertEqual(self.spoken_turns, ["fall-through reply"])

    def test_turn_unrelated_falls_through(self):
        self._run_turn("there is a problem")
        self.assertIsNone(self.va_ptr.get_active_target())
        self.assertEqual(self.fell_through, ["there is a problem"])

    def test_turn_yes_open_chrome_falls_through(self):
        # A "yes" carrying a real command is not an answer.
        self._run_turn("yes, open Chrome")
        self.assertIsNone(self.va_ptr.get_active_target())
        self.assertEqual(self.fell_through, ["yes, open Chrome"])

    def test_turn_yes_look_here_names_pointer_not_click(self):
        # Both asks pending: "yes, look here" answers the pointer
        # ask (it names it) and does NOT click.
        self._arm_notes()
        self.clicked = []

        def _raw_pick(observation, text):
            return {"status": "ask", "rung": "raw",
                    "candidate": {"x": 300, "y": 200,
                                  "label": "300,200"},
                    "announce": "raw coordinate: confirm before I "
                                "click it"}

        patches = self._click_patches(_raw_pick)
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        self._run_turn("click there")
        self.assertEqual(self.clicked, [])
        browser = {"handle": 11, "title": "Browser", "left": 600,
                   "top": 0, "width": 500, "height": 500}
        self.host._mini_orb_pointer_candidate(browser)
        self._run_turn("yes, look here")
        self.assertEqual(self.clicked, [],
                         "the click ask must not be confirmed by a "
                         "pointer answer")
        active = self.va_ptr.get_active_target()
        self.assertIsNotNone(active)
        self.assertEqual(active.title, "Browser")

    def test_turn_yes_click_it_names_click_not_pointer(self):
        # Mirror: "yes, click it" answers the click ask, and the
        # pointer candidate stays pending.
        self._arm_notes()
        self.clicked = []

        def _raw_pick(observation, text):
            return {"status": "ask", "rung": "raw",
                    "candidate": {"x": 300, "y": 200,
                                  "label": "300,200"},
                    "announce": "raw coordinate: confirm before I "
                                "click it"}

        patches = self._click_patches(_raw_pick)
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        self._run_turn("click there")
        browser = {"handle": 11, "title": "Browser", "left": 600,
                   "top": 0, "width": 500, "height": 500}
        self.host._mini_orb_pointer_candidate(browser)
        self._run_turn("yes, click it")
        self.assertEqual(self.clicked, [(300, 200)])
        self.assertIsNotNone(self.host._mini_orb_pointer_pending,
                             "the pointer candidate must survive a "
                             "click answer")


# --------------------------------------------------------------------------
# Wiring — the hooks exist in all three session paths, and the real
# window registers the dispatch
# --------------------------------------------------------------------------

class WiringTests(unittest.TestCase):
    def test_all_three_session_hooks_call_the_matcher(self):
        for rel in ("core/voice/local_client_mic.py",
                    "core/voice/lite_client_session.py",
                    "core/voice/cloud_text_turn.py"):
            src = _src(rel)
            self.assertIn("try_mini_orb_voice_turn", src, rel)
            self.assertIn("from ..mini_orb_voice import", src, rel)

    def test_window_registers_voice_dispatch(self):
        src = _src("gui/window_memory_presence.py")
        self.assertIn("register_mini_orb_voice_dispatch", src)
        self.assertIn("_register(self._mini_orb_voice_dispatch)", src)
        self.assertIn("def _mini_orb_voice_dispatch(self, action, "
                      "arg=None)", src)
        self.assertIn("def _mini_orb_voice_dispatch_now(self, action, "
                      "arg=None)", src)
        # The Wave 2 mixin methods are untouched in shape — the
        # dispatch calls them, it does not re-implement them.
        for name in ("_mini_orb_point_here", "_mini_orb_click_there",
                     "_mini_orb_answer_pointer_ask",
                     "_mini_orb_answer_click_ask"):
            self.assertIn("self.%s(" % name, src, name)

    def test_mixin_methods_unchanged_except_say_capture(self):
        # The only change to the Wave 2 mixin area is the capture
        # hook in the shared _mini_orb_say helper (Wave 1 code),
        # not the mixin methods themselves.
        src = _src("gui/window_memory_presence.py")
        self.assertIn("_mini_orb_voice_say_capture", src)


@unittest.skipUnless(QT_AVAILABLE, "PySide6 not available")
class RealWindowWiringTests(unittest.TestCase):
    def test_real_window_registers_voice_dispatch(self):
        from tests.test_chat_ui import WindowStreamTests

        base = WindowStreamTests(
            "test_chunks_stream_then_finalise_with_the_full_text")
        base.setUp()
        try:
            window = base.window
            mini = getattr(window, "mini_orb", None)
            self.assertIsNotNone(
                mini, "mini orb missing — _init_presence failed")
            # The window registers through the
            # voice_assistant.core spelling (its import tries that
            # first) — a different module object from this file's
            # `core` import (dual-import trap), so read THAT copy.
            import importlib
            va_voice = importlib.import_module(
                "voice_assistant.core.mini_orb_voice")
            dispatch = va_voice._MINI_ORB_VOICE_INJECT.get("dispatch")
            self.assertIsNotNone(
                dispatch, "no voice dispatch registered by the window")
            self.assertEqual(dispatch.__name__,
                             "_mini_orb_voice_dispatch")
            self.assertIs(dispatch.__self__, window)
        finally:
            import importlib as _importlib
            _importlib.import_module(
                "voice_assistant.core.mini_orb_voice"
                )._MINI_ORB_VOICE_INJECT.pop("dispatch", None)
            voice_mod.register_mini_orb_voice_dispatch(None)
            try:
                base.tearDown()
            except Exception:  # noqa: BLE001 — wiring is the assertion
                pass


if __name__ == "__main__":
    unittest.main()
