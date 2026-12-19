import asyncio
import math
import time

import pytest

from core.brain.task_correction import classify_utterance
from core.brain.turn_machine_input import accepts_confirmation
from core.failsafe import is_cancel_all_utterance
from core.languages import utterance_negates
from core.voice import wake_word as ww
from core.voice.local_client_speech import LocalLiveSessionSpeechMixin
from core.voice.smartturn import HeuristicTurnDetector, heuristic_features


def test_confirm_plus_stop_never_confirms():
    for text in ("yes stop", "ok cancel it", "haan ruko",
                 "oui arrête", "好的 停下", "yes hold on",
                 "yes don’t", "claro, basta"):
        assert utterance_negates(text), text
        assert not accepts_confirmation(text, "plain"), text
        assert not accepts_confirmation(text, "delete"), text
    assert accepts_confirmation("yes, delete it", "delete")
    assert accepts_confirmation("d’accord, supprime-le", "delete")
    assert not accepts_confirmation("yes?", "plain")
    assert not accepts_confirmation("yes, delete it?", "delete")


def test_cancel_all_polite_repeated_and_addressed_forms():
    for text in ("please stop", "stop please", "stop stop",
                 "stop, stop!", "ok stop", "no stop", "cancel",
                 "cancel that", "please cancel everything",
                 "vyuk please stop", "hey vyuk, stop please",
                 "ruko ruko", "para por favor",
                 "arrête s'il te plaît", "enough please"):
        assert is_cancel_all_utterance(text), text
    for text in ("don't stop", "stop the music",
                 "please stop the download", "cancel the download",
                 "stopwatch", "please open chrome"):
        assert not is_cancel_all_utterance(text), text
    assert classify_utterance("stop, stop") == "stop"


def test_wake_alt_config_cannot_bypass_phrase_validation(monkeypatch):
    for alt in ("the", "stop", "yes", "a b c d e f", "hey 123",
                "x" * 200):
        monkeypatch.setattr(ww.config, "wake_phrase_alt", alt)
        detector = ww.WakeWordDetector()
        assert detector.wake_words == ["via oak", "hey via oak"], alt
        assert detector.wake_phrase_alt_error, alt
    monkeypatch.setattr(ww.config, "wake_phrase_alt", "Hey, Computer!")
    detector = ww.WakeWordDetector()
    assert "hey computer" in detector.wake_words
    assert detector.wake_phrase_alt_error == ""


def test_wake_cooldown_uses_monotonic_clock(monkeypatch):
    monkeypatch.setattr(ww.config, "wake_phrase_alt", "")
    detector = ww.WakeWordDetector()
    detector.enabled = True
    detector._running = True
    fired = []
    detector.on_wake = lambda: fired.append(True)
    before = time.monotonic()
    assert detector._fire_wake(detector._wake_gen, None, 2.5,
                               epoch=detector._enable_epoch)
    assert fired == [True]
    assert before + 2.0 <= detector._cooldown_until <= before + 3.0
    assert detector._cooldown_until < time.time()


class _Speech(LocalLiveSessionSpeechMixin):
    _backend = "builtin"
    _speaking = True
    _running = True
    _speech_queue = None
    _join_tail = None
    _karaoke_pending = None
    _audio_manager = None
    on_audio_data = None
    _speech_speed_override = None
    _last_tts_rung = None
    _last_tts_partial = False

    def _notify_status(self, _status):
        pass


def test_chunked_tts_missing_sentences_fall_back_or_record_partial():
    class Session(_Speech):
        def __init__(self, piper_works):
            self.piper_works = piper_works
            self.played = []

        async def _synthesize_kokoro(self, text, mult=1.0):
            if "first" in text:
                return b"\x10\x00" * 2400
            raise RuntimeError("child died")

        async def _synthesize_piper(self, text, mult=1.0):
            return b"\x10\x00" * 2400 if self.piper_works else None

        async def _play_pcm(self, pcm, text_len=None):
            self.played.append(len(pcm))
            return True

    units = [("first sentence here", 1.0, 0, 0),
             ("second sentence here", 1.0, 1, 0),
             ("third sentence here", 1.0, 2, 0)]
    pairs = [("first", "first sentence here"),
             ("second", "second sentence here"),
             ("third", "third sentence here")]
    recovered = Session(True)
    assert asyncio.run(recovered._speak_chunked(units, pairs))
    assert recovered._last_tts_partial is False
    assert len(recovered.played) >= 3
    partial = Session(False)
    assert asyncio.run(partial._speak_chunked(units, pairs))
    assert partial._last_tts_partial is True


def test_tts_provider_exception_and_speed_shapes():
    class Session(_Speech):
        async def _speak_kokoro(self, text):
            raise RuntimeError("boom")

        async def _speak_piper(self, text):
            return "false"

        async def _speak_sapi(self, text):
            return True

    session = Session()
    chain = (session._speak_kokoro, session._speak_piper,
             session._speak_sapi)
    assert asyncio.run(session._speak_via_chain("hi", chain)) == "sapi"
    session.set_speech_speed_override(float("inf"))
    assert session._speech_speed_override is None
    session.set_speech_speed_override(1e308)
    assert session._session_speed_mult() == 4.0
    session.set_speech_speed_override(True)
    assert session._session_speed_mult() == 4.0


def test_play_pcm_zero_blocks_is_not_spoken():
    class Manager:
        playback_queue = None
        chunk_size = 1024

        def enqueue_playback(self, pcm):
            return 0

    session = _Speech()
    session._audio_manager = Manager()
    session._karaoke_pending = (0, 1, "hello")
    result = asyncio.run(session._play_pcm(b"\x10\x00" * 240,
                                           text_len=-5))
    assert result is False
    assert session._karaoke_pending is None
    assert asyncio.run(session._play_pcm("not pcm")) is False
    assert asyncio.run(session._play_pcm(b"")) is False


def test_barge_in_stops_system_tts_engine():
    class Engine:
        stopped = False

        def stop(self):
            self.stopped = True

    session = _Speech()
    session._system_tts_engine = Engine()
    session._interrupt_playback()
    assert session._system_tts_engine.stopped is True


def test_smartturn_heuristic_holds_non_english_trailing_cues():
    detector = HeuristicTurnDetector()
    for text in ("मैं कल जाऊंगा और", "明日行きますけど",
                 "je vais demain et", "open chrome,",
                 "voy mañana pero", "vado domani ma"):
        result = detector.decide(b"\x00\x00", trailing_silence_s=1.6,
                                 transcript=text)
        assert result["decision"] == "hold", text
    feats = heuristic_features("मैं कल जाऊंगा।", 1.6)
    assert feats["word_count"] >= 3
    assert feats["ends_sentence"] is True
    result = detector.decide(b"\x00\x00", trailing_silence_s=1.6,
                             transcript="open chrome.")
    assert result["decision"] == "endpoint"
