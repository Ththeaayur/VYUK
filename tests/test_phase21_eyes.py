"""Phase 21 §9 — continuous eyes mode. The classifier and the
describer are pure (no capture, no cloud); the loop is driven
with fake capture/evidence/speak callables, and the voice
handlers with a fake loop through p21._PHASE21_INJECT. Nothing
here touches the real screen.
"""

import io
import json
import tempfile
import time
import unittest
from pathlib import Path

from core import phase21_tools as p21
from core.eyes import (
    EyesLoop,
    classify_eyes_change,
    describe_eyes_change,
    normalize_eyes_evidence,
)


def _frame(grey):
    """A tiny PNG frame of one grey level (0 black, 255 white)."""
    from PIL import Image

    image = Image.new("L", (64, 64), grey)
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


def _ev(window="Notepad", app="", dialog=False, notification="",
        focused_text="", ocr_text="", controls=None, **extra):
    evidence = {"window": window, "app": app, "dialog": dialog,
                "notification": notification,
                "focused_text": focused_text, "ocr_text": ocr_text,
                "controls": controls or []}
    evidence.update(extra)
    return normalize_eyes_evidence(evidence)


class ClassifyTests(unittest.TestCase):
    def test_identical_is_noise(self):
        before = _ev(window="Notepad", ocr_text="hello")
        self.assertEqual(classify_eyes_change(before, before), [])

    def test_new_window(self):
        before = _ev(window="Notepad")
        after = _ev(window="Calculator")
        kinds = classify_eyes_change(before, after)
        self.assertEqual([k["kind"] for k in kinds], ["new_window"])
        self.assertEqual(kinds[0]["detail"], "Calculator")

    def test_new_dialog(self):
        before = _ev(window="Word - report.docx")
        after = _ev(window="Save changes?", dialog=True)
        kinds = classify_eyes_change(before, after)
        self.assertEqual([k["kind"] for k in kinds], ["new_dialog"])

    def test_foreground_app_change(self):
        before = _ev(window="Inbox", app="Chrome")
        after = _ev(window="report.docx", app="Word")
        kinds = classify_eyes_change(before, after)
        self.assertIn("foreground_app_change",
                      [k["kind"] for k in kinds])

    def test_notification(self):
        before = _ev(window="Notepad")
        after = _ev(window="Notepad", notification="Download finished")
        kinds = classify_eyes_change(before, after)
        self.assertEqual([k["kind"] for k in kinds], ["notification"])

    def test_button_enabled_needs_structured_controls(self):
        before = _ev(window="Form", controls=[
            {"name": "Submit", "role": "button", "enabled": False}])
        after = _ev(window="Form", controls=[
            {"name": "Submit", "role": "button", "enabled": True}])
        kinds = classify_eyes_change(before, after)
        self.assertEqual([k["kind"] for k in kinds],
                         ["button_enabled"])
        # Line-based controls carry no enabled state: the kind
        # cannot fire from them, and must not be faked.
        before = _ev(window="Form",
                     controls=["• Submit (Button)"])
        after = _ev(window="Form",
                    controls=["• Submit (Button)", "• Cancel (Button)"])
        self.assertEqual(classify_eyes_change(before, after), [])

    def test_focused_text_and_text_change(self):
        before = _ev(window="Notepad", focused_text="hello",
                     ocr_text="hello")
        after = _ev(window="Notepad", focused_text="hello world",
                    ocr_text="hello world")
        kinds = classify_eyes_change(before, after)
        self.assertIn("focused_text", [k["kind"] for k in kinds])
        # text_change is level 3 only: excluded from the default
        # list, present when the caller asks for it.
        self.assertNotIn("text_change", [k["kind"] for k in kinds])
        kinds = classify_eyes_change(
            before, after,
            kinds=["focused_text", "text_change"])
        self.assertIn("text_change", [k["kind"] for k in kinds])

    def test_first_frame_is_baseline_not_change(self):
        self.assertEqual(classify_eyes_change(None, _ev()), [])

    def test_kinds_filter_is_the_editable_list(self):
        before = _ev(window="Notepad")
        after = _ev(window="Calculator")
        self.assertEqual(
            classify_eyes_change(before, after, kinds=["notification"]),
            [])


class DescribeTests(unittest.TestCase):
    def test_dialog_sentence_names_buttons(self):
        before = _ev(window="Word")
        after = _ev(window="Save changes?", dialog=True, controls=[
            "• Save (Button)", "• Don't save (Button)",
            "• Cancel (Button)"])
        kinds = classify_eyes_change(before, after)
        sentence = describe_eyes_change(kinds, before, after)
        self.assertIn("A dialog appeared: 'Save changes?'", sentence)
        self.assertIn("Save", sentence)
        self.assertIn("Cancel", sentence)

    def test_unreadable_region_says_so(self):
        before = _ev(window="Notepad", ocr_text="a")
        after = _ev(window="Notepad", ocr_text="b",
                    ocr_note="Tesseract is not installed.")
        kinds = classify_eyes_change(before, after,
                                     kinds=["text_change"])
        sentence = describe_eyes_change(kinds, before, after)
        self.assertIn("can't read", sentence)

    def test_low_confidence_ocr_is_hedged(self):
        before = _ev(window="Notepad", focused_text="a")
        after = _ev(window="Notepad", focused_text="hello",
                    ocr_low_confidence=True)
        kinds = classify_eyes_change(before, after,
                                     kinds=["focused_text"])
        sentence = describe_eyes_change(kinds, before, after)
        self.assertIn("It looks like it says", sentence)

    def test_nothing_to_say_is_empty(self):
        self.assertEqual(describe_eyes_change([], _ev(), _ev()), "")


class LoopTests(unittest.TestCase):
    def _loop(self, frames, evidences, **kw):
        self.frames = list(frames)
        self.evidences = list(evidences)
        self.evidence_calls = 0
        self.spoken = []
        self.stop = False
        self.typing = False

        def capture():
            return self.frames.pop(0) if self.frames else self.frames[-1]

        def evidence(_frame):
            self.evidence_calls += 1
            return self.evidences.pop(0)

        loop = EyesLoop(
            capture=capture, evidence=evidence,
            speak=self.spoken.append,
            should_stop=lambda: self.stop,
            user_typing=lambda: self.typing,
            interval_s=0.05, **kw)
        return loop

    def test_unchanged_frame_skips_evidence(self):
        black = _frame(0)
        loop = self._loop([black, black],
                          [_ev(window="Notepad")])
        self.assertIn("baseline", loop.tick())
        result = loop.tick()
        self.assertEqual(result["kinds"], [])
        # The cheap check is the whole point: no evidence call
        # (no OCR) when the frame did not change.
        self.assertEqual(self.evidence_calls, 1)
        self.assertEqual(self.spoken, [])

    def test_dialog_change_speaks_once(self):
        black, white = _frame(0), _frame(255)
        loop = self._loop(
            [black, white, white],
            [_ev(window="Word"),
             _ev(window="Save changes?", dialog=True, controls=[
                 "• Save (Button)", "• Cancel (Button)"])])
        loop.tick()
        result = loop.tick()
        self.assertEqual(result["kinds"], ["new_dialog"])
        self.assertEqual(len(self.spoken), 1)
        self.assertIn("A dialog appeared", self.spoken[0])
        # The static dialog is described once: the next tick
        # sees the same frame and says nothing.
        self.assertEqual(loop.tick()["kinds"], [])
        self.assertEqual(len(self.spoken), 1)

    def test_progress_bar_silence(self):
        # The frame changes (a bar advancing) but nothing in
        # the evidence is meaningful: silence is the pass.
        black, white = _frame(0), _frame(255)
        loop = self._loop([black, white],
                          [_ev(window="Installer", ocr_text="50%"),
                           _ev(window="Installer", ocr_text="51%")])
        loop.tick()
        result = loop.tick()
        self.assertEqual(result["kinds"], [])
        self.assertEqual(self.spoken, [])

    def test_verbosity_one_holds_focused_text(self):
        black, white = _frame(0), _frame(255)
        loop = self._loop(
            [black, white],
            [_ev(window="Notepad", focused_text="a"),
             _ev(window="Notepad", focused_text="ab")],
            verbosity=1)
        loop.tick()
        result = loop.tick()
        self.assertEqual(result.get("held"), "verbosity")
        self.assertEqual(self.spoken, [])
        # Verbosity 2 speaks it.
        loop.set_verbosity(2)
        loop._baseline_frame = black
        loop._baseline_evidence = _ev(window="Notepad",
                                      focused_text="a")
        self.frames = [white]
        self.evidences = [_ev(window="Notepad", focused_text="ab")]
        result = loop.tick()
        self.assertEqual(len(self.spoken), 1)

    def test_stop_word_every_tick(self):
        loop = self._loop([_frame(0)], [_ev()])
        loop.tick()
        self.stop = True
        self.assertTrue(loop.tick().get("stopped"))

    def test_typing_holds_speech(self):
        black, white = _frame(0), _frame(255)
        loop = self._loop(
            [black, white],
            [_ev(window="Word"),
             _ev(window="Save changes?", dialog=True)])
        loop.tick()
        self.typing = True
        result = loop.tick()
        self.assertEqual(result.get("held"), "owner typing")
        self.assertEqual(self.spoken, [])

    def test_pause_then_resume_rebaselines(self):
        black, white = _frame(0), _frame(255)
        loop = self._loop([black, white, white],
                          [_ev(window="Word"),
                           _ev(window="Save changes?", dialog=True)])
        loop.tick()
        loop.pause(1)
        self.assertTrue(loop.tick().get("paused"))
        self.assertEqual(self.evidence_calls, 1)
        loop.paused_until = 0.0
        # After the pause the changed frame is the new baseline:
        # no flood of stale changes.
        self.assertIn("baseline", loop.tick())
        self.assertEqual(self.spoken, [])

    def test_screen_unavailable_is_an_error_not_stale(self):
        loop = self._loop([b""],
                          [_ev()])
        result = loop.tick()
        self.assertIn("unavailable", result["error"])
        self.assertEqual(self.spoken, [])

    def test_start_stop_thread(self):
        black = _frame(0)
        loop = self._loop([black], [_ev(window="Notepad")])
        ok, _message = loop.start()
        self.assertTrue(ok)
        time.sleep(0.2)
        self.assertTrue(loop.ticks >= 1)
        ok, _message = loop.stop()
        self.assertTrue(ok)
        self.assertFalse(loop.running)
        self.assertEqual(self.spoken, [])


class FakeLoop:
    """The handler tests' loop: same method surface as EyesLoop."""

    def __init__(self):
        self._running = False
        self.verbosity = 1
        self.kinds = ["new_window", "new_dialog", "notification",
                      "foreground_app_change", "button_enabled",
                      "focused_text"]
        self.changes_seen = 2
        self.spoken = ["A dialog appeared: 'Save changes?'."]

    def status(self):
        return {"running": self._running, "verbosity": self.verbosity,
                "kinds": list(self.kinds), "ticks": 10,
                "changes_seen": self.changes_seen,
                "spoken_count": len(self.spoken),
                "last_sentence": self.spoken[-1] if self.spoken else "",
                "last_error": "", "paused": False}

    def start(self):
        if self._running:
            return False, "already on"
        self._running = True
        return True, "on"

    def stop(self):
        was = self._running
        self._running = False
        return True, "Eyes off." if was else "was not running."

    def set_verbosity(self, level):
        if level not in (1, 2, 3):
            return False, "Verbosity is 1, 2, or 3."
        self.verbosity = level
        return True, "verbosity %d" % level

    def set_kinds(self, kinds):
        self.kinds = list(kinds)
        return True, "kinds set"

    def add_kind(self, kind):
        if kind not in self.kinds:
            self.kinds.append(kind)
        return True, "added"

    def remove_kind(self, kind):
        self.kinds = [k for k in self.kinds if k != kind]
        return True, "removed"

    def pause(self, minutes=1):
        return True, "quiet"


class HandlerTests(unittest.TestCase):
    def setUp(self):
        self._saved = dict(p21._PHASE21_INJECT)
        self._tmp = tempfile.TemporaryDirectory()
        self._saved_data_dir = p21._DATA_DIR
        p21._DATA_DIR = Path(self._tmp.name)
        self.fake = FakeLoop()
        p21._PHASE21_INJECT["eyes_loop"] = lambda: self.fake
        p21._EYES["loop"] = None
        p21._EYES["stop_requested"] = False

    def tearDown(self):
        p21._PHASE21_INJECT.clear()
        p21._PHASE21_INJECT.update(self._saved)
        p21._DATA_DIR = self._saved_data_dir
        p21._EYES["loop"] = None
        p21._EYES["stop_requested"] = False
        self._tmp.cleanup()

    def test_eyes_on_off_status(self):
        result = json.loads(p21.eyes_on_handler())
        self.assertTrue(result["ok"], result)
        self.assertIn("Eyes on", result["message"])
        self.assertTrue(self.fake._running)
        result = json.loads(p21.eyes_status_handler())
        self.assertIn("Eyes mode is on", result["message"])
        self.assertIn("Save changes?", result["message"])
        result = json.loads(p21.eyes_off_handler())
        self.assertIn("Eyes off", result["message"])
        self.assertFalse(self.fake._running)

    def test_eyes_on_twice_refuses(self):
        p21.eyes_on_handler()
        result = json.loads(p21.eyes_on_handler())
        self.assertIn("already on", result["message"])

    def test_verbosity_and_kinds_persist(self):
        p21.eyes_on_handler()
        result = json.loads(p21.eyes_set_verbosity_handler(3))
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.fake.verbosity, 3)
        result = json.loads(p21.eyes_kinds_handler("remove",
                                                    "notification"))
        self.assertTrue(result["ok"], result)
        self.assertNotIn("notification", self.fake.kinds)
        saved = json.loads(
            (Path(self._tmp.name) / "phase21-eyes.json").read_text())
        self.assertEqual(saved["verbosity"], 3)
        self.assertNotIn("notification", saved["kinds"])

    def test_verbosity_invalid(self):
        result = json.loads(p21.eyes_set_verbosity_handler(9))
        self.assertFalse(result["ok"])


if __name__ == "__main__":
    unittest.main()
