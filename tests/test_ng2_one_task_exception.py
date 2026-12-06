"""NG-2 (audit 5): the one-task capture exception grant, wired into
the voice confirm path.

Audit 5 found grant_one_task_exception() with zero production
callers: a one-time allow for a denylisted capture (e.g. 1Password
in the foreground) could never be exercised. The fix wires the
grant into confirm_gate.request_confirmation, asked from the voice
screen-read path (VisionManager.capture_native_image with
allow_one_task_ask=True, reached by screen_look / take_screenshot /
ask_screen / the OCR first attempt), with exactly one retry.

The loop these tests prove, end to end through the funnel:
  denylisted-foreground read ASKS by voice -> an explicit yes grants
  exactly one read -> the next identical request asks again.

Safety pins (the point of the feature):
  * only a literal yes grants (no / silence / no handler = no grant,
    no read);
  * the grant is consumed on first use, never remembered;
  * the Aadhaar/OTP refusal set stays purpose-blind — an exception
    never opens those classes, and a grant spent on a refused
    content read does not linger;
  * a grant is never transferred to a different window if the
    foreground moves while the owner answers;
  * the PF-17 user exclusion list still refuses absolutely after a
    grant (it is the owner's own list, never opened by a one-task
    grant);
  * background callers never ask (allow_one_task_ask defaults False).

Stdlib unittest only. The capture backend is faked (the
test_c7_crop_producer pattern: a 200x100 PIL frame through the
routed backend), the foreground is faked through
capture_guard.set_probe, and the human is faked through a scripted
confirm_gate handler — the same stand-in the journey base uses
(lambda n, s: True). pytesseract is NOT installed in this cell, so
the ocr_screen tool itself returns its "not available" line before
capturing; the OCR leg is proven at the _ocr_captures level instead
(capture only, no pytesseract needed).

Test hygiene (the guest rule, test_desktopreach): any test driving
a look tool clears taint with injection.clear_taint(force=True) in
setUp/tearDown — screen text is a soft-taint source.
"""

import unittest

from PIL import Image

from core import capture_guard
from core import confirm_gate
from core import injection
from core.desktop import control as _control
from core.desktop import vision_manager as _vm
from core.funnel import rule_of_two as _rule_of_two
from core.funnel import tools_handlers as _th
from core.funnel import tools_handlers_capture_launch as _th_m2
from core.funnel.tools_handlers_limits import reset_tool_budget
from core.funnel.tools_registry import tools


def setUpModule():  # noqa: N802 -- unittest module hook
    """The funnel's safety budget (120 calls / 60 s) is
    process-global: this suite executes tools through the funnel,
    so it starts from a clean window (the documented rule in
    reset_tool_budget) instead of tripping on previous suites'
    dispatches. Same for the Rule-of-Two session legs (A: tainted
    screen reads, C: state-changing/egress calls) — this suite
    exercises both, so it starts with a clean budget."""
    reset_tool_budget()
    _rule_of_two.reset_for_tests()


def tearDownModule():  # noqa: N802 -- unittest module hook
    """Leave no budget window, no taint, and no Rule-of-Two legs
    behind for the next suite: this suite leaves legs A and C
    (measured) and a later suite's B leg would complete the
    forbidden union and refuse that suite's calls with
    not_confirmed."""
    reset_tool_budget()
    _rule_of_two.reset_for_tests()
    _clear_taint()


def _clear_taint():
    try:
        injection.clear_taint(force=True)
    except Exception:  # noqa: BLE001 — hygiene only
        pass


class _ScriptedHandler:
    """A confirm_gate handler answering from a script, recording
    each ask as (tool_name, summary). `swap` is an optional
    callable run before answering (used to move the foreground
    mid-ask)."""

    def __init__(self, answers, swap=None):
        self.answers = list(answers)
        self.calls = []
        self.swap = swap

    def __call__(self, tool_name, summary):
        self.calls.append((tool_name, summary))
        if self.swap is not None:
            self.swap()
        if self.answers:
            return self.answers.pop(0)
        return False


class _FakeBackend:
    """The routed-backend fake (test_c7_crop_producer pattern):
    capture_native_image serves a real 200x100 PIL frame, so the
    real denylist gate + ask + retry run on Linux."""

    def __init__(self):
        frame = Image.new("RGB", (200, 100))
        frame.putdata([(x % 256, y % 256, (x + y) % 256)
                       for y in range(100) for x in range(200)])
        self._frame = frame
        self._old_routed = _vm._routed_backend
        self._old_raw = _vm._backend_raw_full_frame

    def __enter__(self):
        frame = self._frame
        _vm._routed_backend = lambda: object()
        _vm._backend_raw_full_frame = lambda backend: (frame.copy(),
                                                       None)
        return self

    def __exit__(self, *exc):
        _vm._routed_backend = self._old_routed
        _vm._backend_raw_full_frame = self._old_raw
        return False


class _LookStubs:
    """The look-tool seams downstream of the capture
    (test_desktopreach pattern, both bindings): the frame sink
    cannot receive a frame in a test, OCR is stubbed to a known
    line so a successful read is positively assertable, and the
    active-window line is fixed. These sit BELOW the capture, so
    stubbing them never bypasses the ask logic."""

    def __init__(self):
        self._saved = []

    def __enter__(self):
        self._saved = [
            (_th, "_deliver_frame", _th._deliver_frame),
            (_th, "_ocr_captured_frame", _th._ocr_captured_frame),
            (_th, "_marks_suffix", _th._marks_suffix),
            (_th_m2, "_deliver_frame", _th_m2._deliver_frame),
            (_th_m2, "_ocr_captured_frame",
             _th_m2._ocr_captured_frame),
            (_th_m2, "_marks_suffix", _th_m2._marks_suffix),
            (_control, "get_active_window",
             _control.get_active_window),
        ]
        _th._deliver_frame = lambda data, mime: ("unavailable", None)
        _th._ocr_captured_frame = lambda data: "Hello world"
        _th._marks_suffix = lambda: ""
        _th_m2._deliver_frame = lambda data, mime: ("unavailable", None)
        _th_m2._ocr_captured_frame = lambda data: "Hello world"
        _th_m2._marks_suffix = lambda: ""
        _control.get_active_window = lambda: "Fake Window"
        return self

    def __exit__(self, *exc):
        for module, name, value in self._saved:
            setattr(module, name, value)
        return False


class NG2Base(unittest.TestCase):
    """Common hygiene: fake foreground, no handler, no grants, no
    taint, fake backend."""

    def setUp(self):
        _clear_taint()
        capture_guard.clear_probe()
        capture_guard._ONE_TASK_EXCEPTIONS.clear()
        self._old_handler = confirm_gate._handler
        confirm_gate.clear_handler()

    def tearDown(self):
        confirm_gate.register_handler(self._old_handler)
        capture_guard.clear_probe()
        capture_guard._ONE_TASK_EXCEPTIONS.clear()
        _clear_taint()

    def _set_foreground(self, proc, title):
        capture_guard.set_probe(lambda: (proc, title))

    def _set_handler(self, handler):
        confirm_gate.register_handler(handler)
        return handler


class GuardTests(NG2Base):
    """The grant half at the guard level: scope, ask, grant, and
    the Aadhaar/OTP wall."""

    def test_scope_names_denylisted_process(self):
        self._set_foreground("1Password.exe", "1Password")
        self.assertEqual(
            capture_guard.denylisted_foreground_scope(), "1password")
        # Title keywords overlap ("1password" vs "password vault",
        # "online banking" vs "online bank" vs "bank"), so a title
        # scope is any matching keyword — all are valid grant
        # scopes for that window.
        self._set_foreground("chrome.exe", "1Password Vault")
        self.assertIn(
            capture_guard.denylisted_foreground_scope(),
            {"1password", "password vault"})
        self._set_foreground("chrome.exe", "Online Banking")
        self.assertIn(
            capture_guard.denylisted_foreground_scope(),
            {"online banking", "online bank", "bank"})
        self._set_foreground("notepad.exe", "Untitled")
        self.assertIsNone(capture_guard.denylisted_foreground_scope())
        capture_guard.set_probe(lambda: (None, None))
        self.assertIsNone(capture_guard.denylisted_foreground_scope())

    def test_request_asks_and_grants_on_explicit_yes(self):
        self._set_foreground("1Password.exe", "1Password")
        handler = self._set_handler(_ScriptedHandler([True]))
        granted, scope = capture_guard.request_one_task_exception()
        self.assertTrue(granted)
        self.assertEqual(scope, "1password")
        self.assertEqual(len(handler.calls), 1)
        tool_name, summary = handler.calls[0]
        self.assertIn("one-time", tool_name)
        self.assertIn("1Password", summary)
        self.assertIn("1password",
                      capture_guard._ONE_TASK_EXCEPTIONS)
        # The grant is live for the span gate, exactly once.
        decision, _ = capture_guard.evidence_span_decision(
            "screenshot", "some text", need="banking")
        self.assertEqual(decision, "allow")
        decision, _ = capture_guard.evidence_span_decision(
            "screenshot", "some text", need="banking")
        self.assertEqual(decision, "deny")

    def test_no_grant_on_no(self):
        self._set_foreground("1Password.exe", "1Password")
        handler = self._set_handler(_ScriptedHandler([False]))
        granted, reason = capture_guard.request_one_task_exception()
        self.assertFalse(granted)
        self.assertEqual(len(handler.calls), 1)
        self.assertEqual(capture_guard._ONE_TASK_EXCEPTIONS, set())
        decision, _ = capture_guard.evidence_span_decision(
            "screenshot", "some text", need="banking")
        self.assertEqual(decision, "deny")

    def test_no_grant_on_silence_no_handler(self):
        # Silence is a denial, not a grant: no handler registered.
        self._set_foreground("1Password.exe", "1Password")
        granted, _reason = capture_guard.request_one_task_exception()
        self.assertFalse(granted)
        self.assertEqual(capture_guard._ONE_TASK_EXCEPTIONS, set())

    def test_no_ask_when_foreground_safe(self):
        self._set_foreground("notepad.exe", "Untitled")
        handler = self._set_handler(_ScriptedHandler([True]))
        granted, _reason = capture_guard.request_one_task_exception()
        self.assertFalse(granted)
        self.assertEqual(handler.calls, [])

    def test_exception_never_opens_aadhaar_otp(self):
        # The refusal set is purpose-blind: a granted exception
        # for the denylisted window does not let an OTP (or an
        # Aadhaar number) through, and the spent grant does not
        # linger into a later silent allow.
        self._set_foreground("1Password.exe", "1Password")
        self.assertTrue(
            capture_guard.grant_one_task_exception("1password"))
        decision, _ = capture_guard.evidence_span_decision(
            "screenshot", "Your OTP is 482913, it expires soon")
        self.assertEqual(decision, "deny")
        self.assertEqual(capture_guard._ONE_TASK_EXCEPTIONS, set())
        decision, _ = capture_guard.evidence_span_decision(
            "screenshot", "some text", need="banking")
        self.assertEqual(decision, "deny")  # asks again, no grant left
        self.assertTrue(
            capture_guard.grant_one_task_exception("1password"))
        decision, _ = capture_guard.evidence_span_decision(
            "screenshot", "Aadhaar 2345 6789 0120")
        self.assertEqual(decision, "deny")
        self.assertEqual(capture_guard._ONE_TASK_EXCEPTIONS, set())


class CaptureTests(NG2Base):
    """The ask + retry at the capture seam (fresh VisionManager,
    fake backend)."""

    def test_ask_yes_reads_once_then_asks_again(self):
        self._set_foreground("1Password.exe", "1Password")
        handler = self._set_handler(_ScriptedHandler([True, True]))
        mgr = _vm.VisionManager()
        with _FakeBackend():
            image, meta = mgr.capture_native_image(
                allow_one_task_ask=True)
            self.assertEqual((image.width, image.height), (200, 100))
            self.assertEqual(len(handler.calls), 1)
            self.assertEqual(capture_guard._ONE_TASK_EXCEPTIONS,
                             set())
            # The next identical request asks again — it does not
            # silently reuse the grant.
            image, _meta = mgr.capture_native_image(
                allow_one_task_ask=True)
            self.assertEqual((image.width, image.height), (200, 100))
            self.assertEqual(len(handler.calls), 2)
            self.assertEqual(capture_guard._ONE_TASK_EXCEPTIONS,
                             set())

    def test_no_ask_by_default(self):
        # Background callers never pop a prompt: the default is
        # refuse, and the handler is never consulted.
        self._set_foreground("1Password.exe", "1Password")
        handler = self._set_handler(_ScriptedHandler([True]))
        mgr = _vm.VisionManager()
        with _FakeBackend():
            with self.assertRaises(capture_guard.CaptureBlockedError):
                mgr.capture_native_image()
            self.assertEqual(handler.calls, [])

    def test_no_grant_without_handler(self):
        self._set_foreground("1Password.exe", "1Password")
        mgr = _vm.VisionManager()
        with _FakeBackend():
            with self.assertRaises(capture_guard.CaptureBlockedError):
                mgr.capture_native_image(allow_one_task_ask=True)

    def test_no_read_on_no(self):
        self._set_foreground("1Password.exe", "1Password")
        handler = self._set_handler(_ScriptedHandler([False]))
        mgr = _vm.VisionManager()
        with _FakeBackend():
            with self.assertRaises(capture_guard.CaptureBlockedError):
                mgr.capture_native_image(allow_one_task_ask=True)
            self.assertEqual(len(handler.calls), 1)
            self.assertEqual(capture_guard._ONE_TASK_EXCEPTIONS,
                             set())

    def test_foreground_move_spends_grant_and_refuses(self):
        # The owner said yes to 1Password; the foreground moved to
        # Bitwarden while they answered. The grant is spent, not
        # transferred — the new window refuses.
        self._set_foreground("1Password.exe", "1Password")

        def _move():
            capture_guard.set_probe(
                lambda: ("Bitwarden.exe", "Bitwarden"))

        handler = self._set_handler(
            _ScriptedHandler([True], swap=_move))
        mgr = _vm.VisionManager()
        with _FakeBackend():
            with self.assertRaises(capture_guard.CaptureBlockedError):
                mgr.capture_native_image(allow_one_task_ask=True)
            self.assertEqual(len(handler.calls), 1)
            self.assertEqual(capture_guard._ONE_TASK_EXCEPTIONS,
                             set())

    def test_user_exclusion_still_refuses_after_grant(self):
        # The PF-17 user exclusion list is never opened by a
        # one-task grant: the built-in denylist asks, the grant
        # is spent, and the user-listed window still refuses.
        from core import vision_exclusions as _ve

        self._set_foreground("1Password.exe", "1Password")
        handler = self._set_handler(_ScriptedHandler([True]))
        old_block = _ve.user_exclusion_block
        _ve.user_exclusion_block = (
            lambda proc, title, rect=None: (
                "user exclusion — this window is on your list"))
        try:
            mgr = _vm.VisionManager()
            with _FakeBackend():
                with self.assertRaises(
                        capture_guard.CaptureBlockedError) as caught:
                    mgr.capture_native_image(allow_one_task_ask=True)
                self.assertIn("user exclusion", str(caught.exception))
                self.assertEqual(len(handler.calls), 1)
                self.assertEqual(capture_guard._ONE_TASK_EXCEPTIONS,
                                 set())
        finally:
            _ve.user_exclusion_block = old_block


class VoiceLoopTests(NG2Base):
    """The loop through the real voice tools, via the funnel:
    read asks by voice -> yes grants exactly one read -> the next
    identical request asks again."""

    def test_screen_look_voice_loop(self):
        self._set_foreground("1Password.exe", "1Password")
        handler = self._set_handler(_ScriptedHandler([True, False]))
        with _FakeBackend(), _LookStubs():
            result = tools.execute("screen_look", {})["result"]
            self.assertIn("Hello world", result)
            self.assertNotIn("capture refused", result)
            self.assertEqual(len(handler.calls), 1)
            self.assertEqual(capture_guard._ONE_TASK_EXCEPTIONS,
                             set())
            # The next identical request asks again — and on "no"
            # it refuses instead of reading.
            result = tools.execute("screen_look", {})["result"]
            self.assertIn("capture refused", result)
            self.assertNotIn("Hello world", result)
            self.assertEqual(len(handler.calls), 2)

    def test_ask_screen_voice_loop(self):
        self._set_foreground("1Password.exe", "1Password")
        handler = self._set_handler(_ScriptedHandler([True, False]))
        with _FakeBackend(), _LookStubs():
            result = tools.execute(
                "ask_screen", {"question": ""})["result"]
            self.assertIn("Fake Window", result)
            self.assertNotIn("capture refused", result)
            self.assertEqual(len(handler.calls), 1)
            result = tools.execute(
                "ask_screen", {"question": ""})["result"]
            self.assertIn("capture refused", result)
            self.assertEqual(len(handler.calls), 2)

    def test_take_screenshot_look_voice_loop(self):
        self._set_foreground("1Password.exe", "1Password")
        handler = self._set_handler(_ScriptedHandler([True, False]))
        with _FakeBackend(), _LookStubs():
            # The funnel reports a refused tool call as
            # {"status": "refused", "message": ...} (no "result"
            # key); a success carries "result". Read either.
            out = tools.execute("take_screenshot", {})
            result = out.get("result") or out.get("message") or ""
            self.assertNotIn("capture refused", result)
            self.assertEqual(len(handler.calls), 1)
            out = tools.execute("take_screenshot", {})
            result = out.get("result") or out.get("message") or ""
            self.assertIn("capture refused", result)
            self.assertEqual(len(handler.calls), 2)

    def test_ocr_first_attempt_asks(self):
        # pytesseract is absent in this cell, so the ocr_screen
        # tool returns its "not available" line before capturing;
        # the OCR leg is proven at the _ocr_captures level (capture
        # only, no pytesseract needed).
        from core.desktop import control_system as _cs

        self._set_foreground("1Password.exe", "1Password")
        handler = self._set_handler(_ScriptedHandler([True, False]))
        with _FakeBackend():
            attempts = _cs._ocr_captures()
            image, _meta = next(attempts)
            self.assertEqual((image.width, image.height), (200, 100))
            self.assertEqual(len(handler.calls), 1)
            self.assertEqual(capture_guard._ONE_TASK_EXCEPTIONS,
                             set())
            attempts = _cs._ocr_captures()
            with self.assertRaises(capture_guard.CaptureBlockedError):
                next(attempts)
            self.assertEqual(len(handler.calls), 2)


if __name__ == "__main__":
    unittest.main()
