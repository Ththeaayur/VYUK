"""Hands-free mode for parents/elderly — Phase 7 (Build plan §3).

Headless tests for ``core/hands_free.py``. Every test injects
fake voice/mode state, so nothing here touches a microphone,
the wake-word model, the network, or a real window. The live
voice loop, real wake-word audio, and the Windows UI are covered
only by the field checklist in the build plan — never by this
suite. The GUI panel/switch (``gui/hands_free_widget.py``) is
exercised headless offscreen in the last class.
"""

import json
import os
import sys
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import hands_free as hf  # noqa: E402
from core import confirm_gate  # noqa: E402
from core.funnel import tools_gate as tools_gate  # noqa: E402


class _FakeVoice:
    """Fake speak/listen pair: speak records prompts, listen
    replays a script of transcripts ("" = nothing heard)."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.spoken = []

    def speak(self, text):
        self.spoken.append(text)

    def listen(self):
        if not self.replies:
            return ""
        return self.replies.pop(0)


class TestModeSwitch(unittest.TestCase):
    def test_enter_only_via_gui_switch_or_confirmed_voice(self):
        # Wave 4e (W-04, D-04): a bare "voice" source still
        # refuses whole — the only voice arm is "voice-confirmed",
        # passed by the confirm-gated enter_hands_free tool after
        # the gate approved the arm.
        state = hf.new_state()
        hf.enter_mode(state, source="voice")
        self.assertFalse(state.active)
        self.assertIsNone(state.entered_via)
        hf.enter_mode(state, source="typed-chat")
        self.assertFalse(state.active)
        hf.enter_mode(state, source="gui-switch")
        self.assertTrue(state.active)
        self.assertEqual(state.entered_via, "gui-switch")
        state2 = hf.new_state()
        hf.enter_mode(state2, source="voice-confirmed")
        self.assertTrue(state2.active)
        self.assertEqual(state2.entered_via, "voice-confirmed")

    def test_exit_by_voice_restores_normal_home(self):
        state = hf.new_state()
        hf.enter_mode(state, source="gui-switch")
        kind, line = hf.handle_spoken_turn(state, "exit hands-free mode")
        self.assertEqual(kind, "exit")
        self.assertFalse(state.active)
        self.assertIsNone(state.entered_via)
        self.assertIn("normal Home", line)

    def test_exit_phrases_all_disarm(self):
        for phrase in (
                "stop hands-free", "turn off hands-free",
                "leave hands-free mode", "hands-free off"):
            state = hf.new_state()
            hf.enter_mode(state, source="gui-switch")
            kind, _line = hf.handle_spoken_turn(state, phrase)
            self.assertEqual(kind, "exit", phrase)
            self.assertFalse(state.active)

    def test_exit_drops_pending_confirm(self):
        state = hf.new_state()
        hf.enter_mode(state, source="gui-switch")
        hf.begin_voice_confirm(state, "send_email", "send a message")
        self.assertIsNotNone(state.pending_confirm)
        hf.exit_mode(state)
        self.assertIsNone(state.pending_confirm)
        self.assertFalse(state.active)

    def test_mode_off_turns_fall_through(self):
        state = hf.new_state()
        kind, payload = hf.handle_spoken_turn(state, "exit hands-free mode")
        self.assertEqual(kind, "fall_through")
        self.assertIsNone(payload)

    def test_enter_phrase_while_on_is_already_on(self):
        # Wave 4e (W-04, D-04): the old enter_refused branch is
        # gone — arming runs through the confirm-gated
        # enter_hands_free tool, so an arming phrase while the
        # mode is already on just says so; the mode is unchanged.
        state = hf.new_state()
        hf.enter_mode(state, source="gui-switch")
        kind, line = hf.handle_spoken_turn(state, "turn on hands-free mode")
        self.assertEqual(kind, "already_on")
        self.assertTrue(state.active)  # mode unchanged: still on
        self.assertIn("already on", line)
        kind, line = hf.handle_spoken_turn(state, "go hands-free")
        self.assertEqual(kind, "already_on")
        # And when the mode is off, arming phrases fall through:
        # the live loop routes them to the tool, the engine
        # owns nothing here while off.
        state2 = hf.new_state()
        kind, _line = hf.handle_spoken_turn(state2, "turn on hands-free")
        self.assertEqual(kind, "fall_through")  # mode off: nothing owned


class TestWakeWordDefault(unittest.TestCase):
    def test_wake_off_outside_mode(self):
        state = hf.new_state()
        self.assertFalse(hf.wake_word_enabled(state, wake_model_ready=True))
        self.assertFalse(hf.WAKE_DEFAULT_OUTSIDE_MODE)
        self.assertIn("off", hf.wake_status_line(state))

    def test_wake_on_inside_mode_when_model_ready(self):
        state = hf.new_state()
        hf.enter_mode(state, source="gui-switch")
        self.assertTrue(hf.wake_word_enabled(state, wake_model_ready=True))
        self.assertIn("Hey VYUK", hf.wake_status_line(state, True))

    def test_wake_unavailable_inside_mode_is_honest(self):
        state = hf.new_state()
        hf.enter_mode(state, source="gui-switch")
        self.assertFalse(hf.wake_word_enabled(state, wake_model_ready=False))
        line = hf.wake_status_line(state, False)
        self.assertIn("isn't available", line)
        self.assertIn("Speak", line)  # push-to-talk still works


class TestConfirmByVoice(unittest.TestCase):
    def setUp(self):
        # Phase 18 §2 (D-PROV-3): the voice handler refuses a
        # spoken yes in an UNPROVEN session, so the approve
        # cases below run proven — the refusal case unproves
        # first (see test_voice_handler_refuses_yes_unproven).
        tools_gate.mark_session_owner_proven("screen")

    def tearDown(self):
        tools_gate.mark_session_owner_unproven()

    def _pending(self):
        state = hf.new_state()
        hf.enter_mode(state, source="gui-switch")
        prompt = hf.begin_voice_confirm(
            state, "send_email", "send a message to Priya")
        self.assertIn("send a message to Priya", prompt)
        self.assertIn("Say yes", prompt)
        return state

    def test_explicit_yes_approves(self):
        state = self._pending()
        decision, _line = hf.resolve_voice_confirm(state, "yes")
        self.assertEqual(decision, "approved")
        self.assertIsNone(state.pending_confirm)

    def test_yes_variants_approve(self):
        for reply in ("yeah", "yes please", "go ahead", "Yes, do it"):
            state = self._pending()
            decision, _line = hf.resolve_voice_confirm(state, reply)
            self.assertEqual(decision, "approved", reply)

    def test_no_yes_means_no_action(self):
        # Silence: the confirm stays open and nothing is approved.
        state = self._pending()
        decision, line = hf.resolve_voice_confirm(state, "")
        self.assertEqual(decision, "reask")
        self.assertIsNotNone(state.pending_confirm)
        self.assertIn("say it again", line)

    def test_ambiguous_means_reask_not_approval(self):
        for reply in ("maybe", "I don't know", "hmm", "um", "later"):
            state = self._pending()
            decision, line = hf.resolve_voice_confirm(state, reply)
            self.assertEqual(decision, "reask", reply)
            self.assertIsNotNone(state.pending_confirm)
            self.assertIn("Say yes", line)

    def test_explicit_no_denies_and_clears(self):
        state = self._pending()
        decision, line = hf.resolve_voice_confirm(state, "no")
        self.assertEqual(decision, "denied")
        self.assertIsNone(state.pending_confirm)
        self.assertIn("won't do that", line)

    def test_no_pending_confirm_is_none(self):
        state = hf.new_state()
        decision, _line = hf.resolve_voice_confirm(state, "yes")
        self.assertEqual(decision, "none")

    def test_voice_handler_returns_literal_true_only_on_yes(self):
        voice = _FakeVoice(["yes"])
        handler = hf.voice_confirm_handler(voice.speak, voice.listen)
        result = handler("send_email", "send a message to Priya")
        self.assertIs(result, True)
        self.assertTrue(any("send a message" in s for s in voice.spoken))

    def test_voice_handler_denies_on_no_silence_and_ambiguous(self):
        for replies, label in (
                (["no"], "no"),
                ([""], "silence"),
                (["maybe", "no"], "ambiguous then no"),
                (["maybe", "um"], "ambiguous twice")):
            voice = _FakeVoice(replies)
            handler = hf.voice_confirm_handler(voice.speak, voice.listen)
            result = handler("send_email", "send a message to Priya")
            self.assertIs(result, False, label)

    def test_voice_handler_reask_then_yes_approves(self):
        voice = _FakeVoice(["maybe", "yes"])
        handler = hf.voice_confirm_handler(voice.speak, voice.listen)
        self.assertIs(handler("send_email", "x"), True)
        self.assertTrue(any("say it again" in s.lower()
                            for s in voice.spoken))

    def test_voice_handler_refuses_yes_unproven(self):
        # Phase 18 §2 (D-PROV-3): a spoken "yes" in an unproven
        # session cannot approve — the handler speaks the
        # refusal and returns False, even after a re-ask.
        tools_gate.mark_session_owner_unproven()
        voice = _FakeVoice(["maybe", "yes"])
        handler = hf.voice_confirm_handler(voice.speak, voice.listen)
        self.assertIs(handler("send_email", "x"), False)
        self.assertTrue(any("hasn't been proven" in s
                            for s in voice.spoken))

    def test_confirm_goes_through_the_existing_gate(self):
        # The voice handler composes with core/confirm_gate:
        # register it, ask, restore the previous handler.
        previous = confirm_gate._handler  # noqa: SLF001 — test restore
        voice = _FakeVoice(["yes"])
        handler = hf.voice_confirm_handler(voice.speak, voice.listen)
        try:
            confirm_gate.register_handler(handler)
            approved = confirm_gate.request_confirmation(
                "send_email", {"to": "priya@example.com"})
        finally:
            confirm_gate.register_handler(previous)
        self.assertIs(approved, True)

    def test_confirm_loop_inside_spoken_turn(self):
        state = self._pending()
        kind, (decision, _line) = hf.handle_spoken_turn(state, "maybe")
        self.assertEqual(kind, "confirm")
        self.assertEqual(decision, "reask")
        kind, (decision, _line) = hf.handle_spoken_turn(state, "yes")
        self.assertEqual(decision, "approved")


class TestRepeatAndUnclear(unittest.TestCase):
    def test_repeat_respeaks_last_answer(self):
        state = hf.new_state()
        hf.enter_mode(state, source="gui-switch")
        hf.record_answer(state, "You have two meetings today.")
        kind, payload = hf.handle_spoken_turn(state, "say that again")
        self.assertEqual(kind, "repeat")
        self.assertEqual(payload["text"], "You have two meetings today.")
        self.assertEqual(payload["rate"], hf.SPEAK_RATE_NORMAL)

    def test_say_it_slowly_respeaks_slower(self):
        state = hf.new_state()
        hf.enter_mode(state, source="gui-switch")
        hf.record_answer(state, "You have two meetings today.")
        for phrase in ("say it slowly", "say that slowly",
                       "repeat that slowly"):
            kind, payload = hf.handle_spoken_turn(state, phrase)
            self.assertEqual(kind, "repeat", phrase)
            self.assertEqual(payload["rate"], hf.SPEAK_RATE_SLOW)
            self.assertLess(payload["rate"], hf.SPEAK_RATE_NORMAL)

    def test_repeat_with_nothing_said_is_honest(self):
        state = hf.new_state()
        hf.enter_mode(state, source="gui-switch")
        kind, payload = hf.handle_spoken_turn(state, "repeat that")
        self.assertEqual(kind, "repeat")
        self.assertIn("nothing to repeat", payload["text"])

    def test_unclear_speech_reasks_never_guesses(self):
        state = hf.new_state()
        hf.enter_mode(state, source="gui-switch")
        for transcript in ("", "   ", "um", "uh hmm", "a"):
            kind, line = hf.handle_spoken_turn(state, transcript)
            self.assertEqual(kind, "unclear", repr(transcript))
            self.assertEqual(line, hf.UNCLEAR_LINE)

    def test_ordinary_speech_falls_through_unchanged(self):
        state = hf.new_state()
        hf.enter_mode(state, source="gui-switch")
        kind, payload = hf.handle_spoken_turn(state, "call mom")
        self.assertEqual(kind, "fall_through")
        self.assertIsNone(payload)


class TestSurfaceAndPersistence(unittest.TestCase):
    def test_surface_is_large_few_buttons_high_contrast(self):
        spec = hf.hands_free_surface()
        self.assertEqual(spec["badge_text"], hf.MODE_BADGE_TEXT)
        self.assertGreaterEqual(spec["font_pt"], 18)
        self.assertGreaterEqual(spec["button_min_height_px"], 56)
        self.assertEqual(spec["background"], "#FFFFFF")
        self.assertEqual(spec["text"], "#000000")
        ids = [b["id"] for b in spec["buttons"]]
        self.assertEqual(ids, ["speak", "calendar", "messages",
                               "call", "help", "exit"])
        for button in spec["buttons"]:
            self.assertTrue(button["routes_to"])  # every button names a path
        call = next(b for b in spec["buttons"] if b["id"] == "call")
        self.assertIn("SIP voice-agent", call["routes_to"])
        self.assertNotIn("dialer", call["routes_to"].lower().replace(
            "no dialer", ""))

    def test_surface_description_is_descriptors_only(self):
        desc = hf.hands_free_surface_description()
        self.assertEqual(desc["kind"], "WINDOW_DESCRIPTION")
        self.assertFalse(desc["live_read"])
        self.assertEqual(desc["controls_count"], 6)
        self.assertIn("Speak (Button)", desc["layout"])

    def test_mode_persists_locally_and_corrupt_means_off(self):
        state = hf.new_state()
        hf.enter_mode(state, source="gui-switch")
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "hands_free_mode.json")
            self.assertTrue(hf.save_mode(state, path=path))
            with open(path, encoding="utf-8") as fh:
                self.assertTrue(json.load(fh)["hands_free"])
            restored = hf.load_mode(path=path)
            self.assertTrue(restored.active)
            self.assertEqual(restored.entered_via, "gui-switch")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("{not json")
            self.assertFalse(hf.load_mode(path=path).active)
            self.assertFalse(
                hf.load_mode(path=os.path.join(tmp, "missing.json")).active)


class TestGuiPanel(unittest.TestCase):
    def test_switch_and_panel_build_offscreen(self):
        from PySide6.QtWidgets import QApplication, QWidget

        from gui.hands_free_widget import (
            build_hands_free_panel,
            build_hands_free_switch,
        )

        app = QApplication.instance() or QApplication([])
        parent = QWidget()
        state = hf.new_state()
        toggled = []
        switch = build_hands_free_switch(parent, toggled.append)
        self.assertIsNotNone(switch)
        self.assertTrue(switch.isCheckable())
        self.assertEqual(switch.objectName(), "homeHandsFreePill")
        switch.click()
        self.assertEqual(toggled, [True])
        clicked = []
        panel = build_hands_free_panel(
            parent, state,
            {bid: (lambda _b=bid: clicked.append(_b))
             for bid in ("speak", "calendar", "messages",
                         "call", "help", "exit")})
        self.assertIsNotNone(panel)
        self.assertFalse(panel.isVisible())
        badge = panel.findChild(type(panel._hands_free_badge),
                                "handsFreeBadge")
        self.assertEqual(badge.text(), hf.MODE_BADGE_TEXT)
        buttons = panel._hands_free_buttons
        self.assertEqual(set(buttons), {"speak", "calendar", "messages",
                                        "call", "help", "exit"})
        for button in buttons.values():
            self.assertGreaterEqual(button.minimumHeight(), 56)
        buttons["calendar"].click()
        self.assertEqual(clicked, ["calendar"])
        parent.deleteLater()
        app.quit()


if __name__ == "__main__":
    unittest.main()
