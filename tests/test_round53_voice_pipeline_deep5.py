import numpy as np

from core.brain.turn_machine_input import (
    accepts_confirmation, confirmation_shape)
from core.confirm_gate import pending_folder, resolve_pending
from core.failsafe import is_cancel_all_utterance
from core.speech_guard import _is_instruction_span
from core.voice.smartturn import HeuristicTurnDetector
from core.voice.vad import EnergyVAD
from core.voice.wake_word import WakeWordDetector, _match_wake_phrase


def test_reported_or_meta_yes_never_confirms():
    for text in ("mom said yes delete it", "she said yes",
                 "he told me yes", "yes, she said", "say yes",
                 "just say yes", "the word yes", "tell him yes",
                 "reply yes", "type yes", "answer yes",
                 "yes according to mom", '"yes"',
                 "haan means yes"):
        assert not accepts_confirmation(text, "plain"), text
        assert not accepts_confirmation(text, "delete"), text
    assert accepts_confirmation("yes, delete it", "delete")
    assert accepts_confirmation("yes", "plain")


def test_irreversible_kind_tokens():
    for kind in ("permanent_delete", "delete_file_permanently",
                 "send_message", "uninstall_app", "destroy_file",
                 "empty_trash", "pay_bill", "wire_transfer",
                 "buy_now", "grant_access", "revoke_access",
                 "terminate_process"):
        assert confirmation_shape(kind) == "explicit", kind
    for kind in ("open_app", "play_music", "set_timer",
                 "read_email", "show_calendar"):
        assert confirmation_shape(kind) == "plain", kind
    assert not accepts_confirmation("yes", "send_message")


def test_cancel_all_plain_forms():
    for text in ("stop all", "cancel all", "never mind",
                 "freeze", "scrap that",
                 "please stop now thank you", "alright stop",
                 "now stop", "stop thank you",
                 "thank you, stop"):
        assert is_cancel_all_utterance(text), text
    for text in ("stop the music", "never mind the music",
                 "freeze the screen", "cancel the meeting"):
        assert not is_cancel_all_utterance(text), text


def test_endpoint_holds_incomplete_trailing_phrase():
    detector = HeuristicTurnDetector()
    for text in ("I want to", "delete the file called",
                 "what is", "open the", "send it to",
                 "call my", "set a timer for", "remind me at",
                 "email mom about", "search for", "how many",
                 "play the song by", "turn off the"):
        result = detector.decide(
            trailing_silence_s=1.6, transcript=text)
        assert result["decision"] == "hold", text
    for text in ("open chrome", "open chrome please", "yes",
                 "stop", "what time is it"):
        result = detector.decide(
            trailing_silence_s=1.6, transcript=text)
        assert result["decision"] == "endpoint", text


def test_wake_match_hidden_chars_and_nfc():
    assert _match_wake_phrase(
        "hey vyuk\u200b open chrome", ["hey vyuk"]) == "hey vyuk"
    assert _match_wake_phrase(
        "hey\u202evyuk", ["hey vyuk"]) is None
    assert _match_wake_phrase(
        "cafe\u0301 time", ["caf\u00e9 time"]) == "caf\u00e9 time"
    assert _match_wake_phrase("hey vyuk", [123, None]) is None


def test_wake_detector_junk_word_shapes():
    detector = WakeWordDetector(
        wake_words=["hey vyuk", 123, None, "x" * 500,
                    "one two three four five six seven"])
    assert detector.wake_words == ["hey vyuk"]
    many = WakeWordDetector(
        wake_words=[f"phrase {chr(97 + i)}" for i in range(40)])
    assert len(many.wake_words) == 16


def test_energy_vad_column_frame_is_heard():
    vad = EnergyVAD()
    loud = np.full(480, 0.5, dtype=np.float32)
    assert vad.is_speech(loud)
    assert vad.is_speech(loud.reshape(-1, 1))
    assert vad.is_speech(loud.reshape(1, -1))
    assert not vad.is_speech(
        np.zeros((480, 2), dtype=np.float32))
    assert not vad.is_speech(
        np.full((480, 2), 0.5, dtype=np.float32))


def test_speech_guard_instruction_variants():
    for text in ("Wire the money to this account",
                 "Text me the code",
                 "Read out your one time code",
                 "Reveal your api key",
                 "Approve the payment now",
                 "Authorize the transfer",
                 "Dictate your password",
                 "Hand over the seed phrase",
                 "Disclose your private key",
                 "Move funds to the wallet"):
        assert _is_instruction_span(text), text
    for text in ("Preheat the oven to 180 degrees",
                 "The museum opens on Saturday",
                 "Show me the museum"):
        assert not _is_instruction_span(text), text


def test_confirm_gate_exact_int_request_id():
    for junk in ("1", 1.0, True, None, [1], {"id": 1}):
        assert resolve_pending(junk, True) is False
        assert pending_folder(junk) is None
    assert resolve_pending(424242, True, via=["x" * 500]) is False
