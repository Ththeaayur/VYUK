"""Ask about my screen — Phase 1 (Build plan §2).

Headless tests for ``core/screen_qa.py``. Every test injects fake
providers, so nothing here captures a screen, imports Tesseract,
or touches the network. The default (real) providers are covered
only by the Windows verification checklist in the build plan —
never by this suite.
"""

import contextlib
import os
import sys
import types
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core import screen_qa  # noqa: E402
import core as _core_pkg  # noqa: E402

FAKE_WINDOW = "Untitled - Notepad"
FAKE_LINES = (
    "Shopping list\n"
    "Milk\n"
    "Total amount: $42.00\n"
    "Meeting at 3pm with Priya\n"
)
FAKE_CONTROLS = ["Save (Button)", "Pay Now (Button)", "Close (Button)"]


def _fake_capture(data=b"\x89PNG"):
    def capture():
        return data
    return capture


def _fake_ocr(text=FAKE_LINES, note=""):
    def ocr(_data):
        return text, note
    return ocr


def _fake_window(title=FAKE_WINDOW):
    def window():
        return title
    return window


def _fake_controls(controls=None):
    controls = FAKE_CONTROLS if controls is None else controls

    def get_controls():
        return list(controls)
    return get_controls


@contextlib.contextmanager
def _patched_guard(fake):
    """Patch capture_guard where the engine looks for it.

    The engine does ``from . import capture_guard``: once the
    real module has been imported anywhere in the process it is
    bound as an attribute of the ``core`` package, so patching
    ``sys.modules`` alone is not enough — patch both, and
    restore both.
    """
    had_attr = hasattr(_core_pkg, "capture_guard")
    old_attr = getattr(_core_pkg, "capture_guard", None)
    old_mod = sys.modules.get("core.capture_guard")
    _core_pkg.capture_guard = fake
    sys.modules["core.capture_guard"] = fake
    try:
        yield
    finally:
        if had_attr:
            _core_pkg.capture_guard = old_attr
        else:
            try:
                delattr(_core_pkg, "capture_guard")
            except AttributeError:
                pass
        if old_mod is None:
            sys.modules.pop("core.capture_guard", None)
        else:
            sys.modules["core.capture_guard"] = old_mod


def _answer(question, **providers):
    providers.setdefault("capture", _fake_capture())
    providers.setdefault("ocr", _fake_ocr())
    providers.setdefault("window", _fake_window())
    providers.setdefault("controls", _fake_controls())
    return screen_qa.answer_screen_question(question, **providers)


class CaptureBlockedError(RuntimeError):
    """Stand-in for capture_guard.CaptureBlockedError. The engine
    matches the denylist error by class name, so this fake must
    carry the same name."""


class TestMatchesScreenQuestion(unittest.TestCase):
    def test_describe_variants(self):
        for text in (
            "what's on my screen?",
            "whats on my screen",
            "what is on the screen?",
            "what does my screen say?",
            "read my screen",
            "what am I looking at?",
            "describe my screen",
        ):
            self.assertEqual(screen_qa.matches_screen_question(text),
                             "", text)

    def test_ask_variants_extract_question(self):
        self.assertEqual(
            screen_qa.matches_screen_question(
                "ask my screen: what is the total amount?"),
            "what is the total amount")
        self.assertEqual(
            screen_qa.matches_screen_question(
                "what's on my screen that says total"),
            "total")
        self.assertEqual(
            screen_qa.matches_screen_question(
                "on my screen, when is the meeting"),
            "when is the meeting")

    def test_non_matches_fall_through(self):
        for text in (
            "",
            "open notepad",
            "what time is it?",
            "what's on my screen tomorrow",
            "what's on television tonight",
            "ask me about my screen",
            "screenshot this",
        ):
            self.assertIsNone(screen_qa.matches_screen_question(text),
                              text)


class TestAnswerDescribeMode(unittest.TestCase):
    def test_quotes_window_and_lines(self):
        answer = _answer("")
        self.assertIn(FAKE_WINDOW, answer)
        self.assertIn("Total amount: $42.00", answer)
        self.assertIn("Milk", answer)
        self.assertIn("Save (Button)", answer)

    def test_ocr_note_shown_when_no_text(self):
        answer = _answer("", ocr=_fake_ocr(text="", note=(
            "OCR ran, but no readable text was found on screen.")))
        self.assertIn("no readable text was found", answer)
        self.assertIn(FAKE_WINDOW, answer)

    def test_window_failure_does_not_sink_answer(self):
        def bad_window():
            raise RuntimeError("no window")
        answer = _answer("", window=bad_window)
        self.assertIn("Total amount: $42.00", answer)


class TestAnswerGroundedMode(unittest.TestCase):
    def test_matching_line_quoted(self):
        answer = _answer("what is the total amount")
        self.assertIn("Total amount: $42.00", answer)
        # Non-matching lines are not quoted in grounded mode.
        self.assertNotIn("Shopping list", answer)

    def test_matching_control_named(self):
        answer = _answer("where is the pay button")
        self.assertIn("Pay Now (Button)", answer)

    def test_not_found_names_what_was_there(self):
        answer = _answer("what is the wifi password")
        self.assertIn("I couldn't find that on your screen.", answer)
        self.assertIn("Total amount: $42.00", answer)
        self.assertIn(FAKE_WINDOW, answer)

    def test_stopwords_do_not_match_everything(self):
        # "what is the" alone carries no grounding signal.
        answer = _answer("what is the")
        self.assertIn("I couldn't find that on your screen.", answer)


class TestAnswerFailurePaths(unittest.TestCase):
    def test_denylisted_capture_refused_verbatim(self):
        def blocked_capture():
            raise CaptureBlockedError(
                "That window can't be captured — it's on the "
                "private list.")
        answer = _answer("", capture=blocked_capture)
        self.assertEqual(
            answer,
            "That window can't be captured — it's on the private "
            "list.")

    def test_generic_capture_failure_named(self):
        def broken_capture():
            raise RuntimeError("display driver vanished")
        answer = _answer("", capture=broken_capture)
        self.assertIn("Screen capture failed", answer)
        self.assertIn("display driver vanished", answer)

    def test_empty_capture(self):
        answer = _answer("", capture=_fake_capture(data=b""))
        self.assertEqual(answer, "Screen capture returned no data.")

    def test_ocr_failure_removes_ocr_only(self):
        def broken_ocr(_data):
            raise RuntimeError("tesseract crashed")
        answer = _answer("", ocr=broken_ocr)
        self.assertIn("Text reading failed on this screen.", answer)
        self.assertIn("Save (Button)", answer)

    def test_sensitive_text_refused_verbatim(self):
        fake_guard = types.ModuleType("core.capture_guard")
        fake_guard.check_text = lambda text: (
            "That text looks like private identity details, so "
            "I won't read it out.")
        with _patched_guard(fake_guard):
            answer = _answer("what is the total amount")
        self.assertIn("private identity details", answer)
        self.assertNotIn("Total amount", answer)

    def test_safety_check_failure_fails_closed(self):
        fake_guard = types.ModuleType("core.capture_guard")

        def _raise(_text):
            raise RuntimeError("guard store unreadable")
        fake_guard.check_text = _raise
        with _patched_guard(fake_guard):
            answer = _answer("what is the total amount")
        self.assertIn("safety check could not run", answer)
        self.assertNotIn("Total amount", answer)

    def test_answer_never_raises(self):
        def bad_everything():
            raise RuntimeError("everything is broken")
        answer = screen_qa.answer_screen_question(
            "anything", capture=bad_everything, ocr=bad_everything,
            window=bad_everything, controls=bad_everything)
        self.assertIsInstance(answer, str)
        self.assertTrue(answer)


class TestAnswerShaping(unittest.TestCase):
    def test_long_lines_truncated(self):
        long_text = "x" * 500 + "\n"
        answer = _answer("", ocr=_fake_ocr(text=long_text))
        self.assertIn("…", answer)
        self.assertLess(len(answer), 500 + len(FAKE_WINDOW) + 500)

    def test_controls_given_as_string_are_split(self):
        answer = _answer(
            "", controls=lambda: "Save (Button)\nClose (Button)")
        self.assertIn("Save (Button)", answer)

    def test_empty_screen_says_so(self):
        answer = _answer(
            "", ocr=_fake_ocr(text="", note=""),
            window=lambda: "", controls=lambda: [])
        self.assertIn("couldn't read anything", answer)


if __name__ == "__main__":
    unittest.main()
