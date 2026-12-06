"""Phase 16, item 16d — live translation in meetings (tests).

15 s chunks in translation mode (60 s default untouched), a
translated field per live segment, one Gemini call per chunk
through the existing translator, spoken translation opt-in and
system-audio track only, stop-time re-translate fills gaps
only, bilingual transcript file. All evidence here is synthetic
and runs on this PC: a fake capture backend, a fake
transcriber, a fake translator, a fake speaker. No mic, no
faster-whisper, no network, no Kokoro.
"""

import math
import struct
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import core.confirm_gate as confirm_gate
from core import capture_guard
from core import meeting as meeting_mod
from core import meeting_live
from core.funnel.tool_classification import classify_call, tool_tier
from core.funnel.tools_gate import _needs_confirmation
from core.funnel.tools_registry import tools

JA = "Konnichiwa, minna."
JA2 = "Sayonara, minna."
EN = "Hello, everyone."
EN2 = "Goodbye, everyone."

_TRANSLATIONS = {JA: EN, JA2: EN2}


def _sine_pcm(seconds: float = 0.5, freq: float = 440.0,
              rate: int = 16000) -> bytes:
    """Synthetic 16 kHz mono int16 PCM (test audio only)."""
    n = int(seconds * rate)
    samples = [
        int(12000 * math.sin(2.0 * math.pi * freq * i / rate))
        for i in range(n)
    ]
    return struct.pack(f"<{n}h", *samples)


class _ManualBackend:
    """Fake capture backend: the test feeds PCM by hand, then closes."""

    def __init__(self) -> None:
        self.opened = False
        self.closed = False
        self.overflows = 0
        self._on_chunk = None

    def open(self, on_chunk) -> None:
        self.opened = True
        self._on_chunk = on_chunk

    def feed(self, pcm_bytes: bytes) -> None:
        if self._on_chunk is not None:
            self._on_chunk(pcm_bytes)

    def close(self) -> None:
        self.closed = True


def _wait_until(predicate, timeout: float = 5.0,
                interval: float = 0.05) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


def _call(name, args, approve=False):
    """One funnel call, the way a voice command makes it."""
    confirm_gate.clear_handler()
    if approve:
        confirm_gate.register_handler(lambda n, s: True)
    try:
        return tools.execute(name, dict(args))
    finally:
        confirm_gate.clear_handler()


def _result(payload):
    if payload.get("status") == "refused":
        return {"ok": False, "message": payload.get("message", "")}
    assert payload.get("status") == "success", payload
    result = payload.get("result")
    if isinstance(result, dict):
        return result
    return {"ok": True, "message": str(result)}


class TestLiveTranscriptTranslation(unittest.TestCase):
    def test_append_with_translation_shows_both(self):
        live = meeting_live.LiveTranscript()
        live.append(JA, source="system audio", offset_s=0,
                    segment_id="live-system audio-0", translated=EN)
        shown = live.transcript_so_far()
        self.assertIn(JA, shown)
        self.assertIn(EN, shown)
        self.assertIn("(translation)", shown)
        # The notes input stays the originals only.
        self.assertEqual(live.transcript_text(), JA)
        bilingual = live.transcript_bilingual_text()
        self.assertIn(JA, bilingual)
        self.assertIn(EN, bilingual)
        self.assertIn("translation]", bilingual)
        self.assertEqual(live.translated_segment_count, 1)

    def test_set_translation_attaches_by_id(self):
        live = meeting_live.LiveTranscript()
        live.append(JA, source="system audio", offset_s=0,
                    segment_id="live-system audio-0")
        self.assertFalse(live.set_translation("nope", EN))
        self.assertTrue(live.set_translation(
            "live-system audio-0", EN))
        self.assertEqual(live.segments[0]["translated"], EN)
        self.assertEqual(live.segments[0]["text"], JA)

    def test_set_final_transcript_preserves_translations(self):
        live = meeting_live.LiveTranscript()
        live.append(JA, source="system audio", offset_s=0,
                    segment_id="live-system audio-0", translated=EN)
        live.append(JA2, source="system audio", offset_s=15,
                    segment_id="live-system audio-15")
        live.set_final_transcript("[system audio]\n" + JA + "\n" + JA2)
        segments = live.segments
        self.assertEqual(segments[0]["translated"], EN)
        self.assertIsNone(segments[1]["translated"])
        self.assertEqual(segments[0]["segment_id"],
                         "live-system audio-0")

    def test_answer_just_said_is_recency_not_keywords(self):
        live = meeting_live.LiveTranscript()
        live.append(JA, source="system audio", offset_s=0,
                    segment_id="live-system audio-0", translated=EN)
        answer = meeting_live.answer_question(
            "what did she just say?", live=live, running=True)
        self.assertIn("last thing said", answer)
        self.assertIn(JA, answer)
        self.assertIn(EN, answer)

    def test_answer_matches_target_language_words(self):
        live = meeting_live.LiveTranscript()
        live.append(JA, source="system audio", offset_s=0,
                    segment_id="live-system audio-0", translated=EN)
        answer = meeting_live.answer_question(
            "hello everyone in this meeting", live=live, running=True)
        self.assertIn("From the meeting so far", answer)
        self.assertIn(EN, answer)
        self.assertIn(JA, answer)

    def test_describe_mode_shows_translations(self):
        live = meeting_live.LiveTranscript()
        live.append(JA, source="system audio", offset_s=0,
                    segment_id="live-system audio-0", translated=EN)
        answer = meeting_live.answer_question(
            "", live=live, running=True)
        self.assertIn(JA, answer)
        self.assertIn(EN, answer)


class _LiveSessionCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._tmp_path = Path(self._tmp.name)
        self._data_patch = mock.patch.object(meeting_mod, "_DATA_DIR",
                                             self._tmp_path)
        self._data_patch.start()
        self._guard_patch = mock.patch.object(
            capture_guard, "ensure_capture_allowed",
            return_value=(True, "ok"))
        self._guard_patch.start()
        self._started_patch = mock.patch.object(
            capture_guard, "note_capture_started")
        self._started_patch.start()
        self._ended_patch = mock.patch.object(
            capture_guard, "note_capture_ended")
        self._ended_patch.start()
        self._session = meeting_mod.get_session()
        self._backend = _ManualBackend()
        meeting_mod.set_capture_backend(self._backend)
        self._transcribe_calls = []
        self._translate_calls = []
        self._speak_calls = []
        self._transcribe_texts = [JA]

        def _fake_transcribe(pcm_bytes, language=None):
            self._transcribe_calls.append(
                (len(pcm_bytes), language))
            idx = min(len(self._transcribe_calls) - 1,
                      len(self._transcribe_texts) - 1)
            return {"engine": "faster-whisper",
                    "text": self._transcribe_texts[idx],
                    "segments": [], "language": "ja",
                    "elapsed_s": 0.01, "error": None}

        self._transcribe_patch = mock.patch.object(
            meeting_mod, "_transcribe_pcm", side_effect=_fake_transcribe)
        self._transcribe_patch.start()

        def _fake_translate(text, src, dst):
            self._translate_calls.append((text, src, dst))
            return (_TRANSLATIONS.get(text, "??"), None, 12.5)

        meeting_mod.set_translate_fn(_fake_translate)

        def _fake_speak(text, code, voice):
            self._speak_calls.append((text, code, voice))
            return (True, None)

        meeting_mod.set_speak_fn(_fake_speak)

    def tearDown(self):
        if self._session.state == "recording":
            try:
                self._session.stop()
            except Exception:  # noqa: BLE001 — tearDown is best-effort
                pass
        # The pair is per-meeting: never leak one into the next
        # test. stop_translation only pauses it (the pair stays for
        # the stop-time pass), so clear both fields here.
        self._session._translation = None
        self._session._translating = False
        self._session._live_chunk_seconds = \
            meeting_mod._LIVE_CHUNK_SECONDS
        self._transcribe_patch.stop()
        meeting_mod.reset_seams()
        self._ended_patch.stop()
        self._started_patch.stop()
        self._guard_patch.stop()
        self._data_patch.stop()
        self._tmp.cleanup()

    def _feed_mic(self, seconds=15):
        # Through the backend: the session callback writes the WAV
        # as well as the live buffer (appending to the buffer
        # directly leaves an empty recording, and stop() then takes
        # the no-audio path).
        self._backend.feed(_sine_pcm(float(seconds)))

    def _feed_sys(self, seconds=15):
        # No loopback session in tests: the system buffer is fed
        # directly (the speak test never stops the meeting for
        # notes, so the missing system WAV does not matter there).
        with self._session._lock:
            self._session._live_sys_buf += _sine_pcm(float(seconds))


class TestSessionTranslation(_LiveSessionCase):
    def test_pair_resolution(self):
        ok, message = self._session.set_translation(
            "Japanese", "English")
        self.assertTrue(ok, message)
        self.assertIn("Japanese to English", message)
        self.assertEqual(self._session.status()["translation_source"],
                         "ja")
        self.assertEqual(self._session.status()["translation_target"],
                         "en-gb")
        self.assertEqual(
            self._session.status()["live_chunk_seconds"], 15)

    def test_unknown_language_refuses_with_the_list(self):
        ok, message = self._session.set_translation(
            "Klingon", "English")
        self.assertFalse(ok)
        self.assertIn("Klingon", message)
        self.assertIn("Japanese", message)
        self.assertIsNone(self._session._translation)

    def test_same_language_refuses(self):
        ok, message = self._session.set_translation(
            "Japanese", "Japanese")
        self.assertFalse(ok)
        self.assertIn("same language", message)

    def test_live_chunk_translates_with_pinned_language(self):
        ok, _ = self._session.start("translation check")
        self.assertTrue(ok)
        ok, _ = self._session.set_translation("Japanese", "English")
        self.assertTrue(ok)
        self._feed_mic(15)
        landed = _wait_until(
            lambda: self._session.live.translated_segment_count >= 1)
        self.assertTrue(landed, "no translated segment landed")
        segment = self._session.live.segments[0]
        self.assertEqual(segment["text"], JA)
        self.assertEqual(segment["translated"], EN)
        # Whisper was pinned to Japanese for the chunk.
        self.assertEqual(self._transcribe_calls[0][1], "ja")
        # One Gemini call per chunk, source + target named.
        self.assertEqual(self._translate_calls,
                         [(JA, "Japanese", "English")])
        status = self._session.status()
        self.assertEqual(status["live_chunk_seconds"], 15)
        self.assertEqual(status["live_translated_segment_count"], 1)
        self.assertAlmostEqual(status["live_last_translate_ms"], 12.5)
        self._session.stop()

    def test_default_chunk_stays_60s_without_translation(self):
        ok, _ = self._session.start("no translation")
        self.assertTrue(ok)
        self.assertEqual(
            self._session.status()["live_chunk_seconds"], 60)
        self._feed_mic(15)
        time.sleep(0.6)
        self.assertEqual(self._session.live.segment_count, 0)
        self._feed_mic(45)
        landed = _wait_until(
            lambda: self._session.live.segment_count >= 1)
        self.assertTrue(landed, "no live segment after 60 s")
        self._session.stop()

    def test_speak_on_speaks_system_track_only(self):
        ok, _ = self._session.start("speak check")
        self.assertTrue(ok)
        self._session.set_translation("Japanese", "English")
        message = self._session.set_translation_speaking(True)
        self.assertIn("other side's words only", message)
        self._feed_sys(15)
        landed = _wait_until(lambda: len(self._speak_calls) >= 1)
        self.assertTrue(landed, "system track was never spoken")
        self.assertEqual(self._speak_calls[0],
                         (EN, "en-gb", "bm_george"))
        # The mic track is never spoken back.
        self._feed_mic(15)
        time.sleep(0.6)
        self.assertEqual(len(self._speak_calls), 1)
        self._session.stop()

    def test_speak_without_translation_refuses(self):
        message = self._session.set_translation_speaking(True)
        self.assertIn("isn't on", message)

    def test_offline_translate_fails_once_transcription_continues(self):
        def _failing_translate(text, src, dst):
            self._translate_calls.append((text, src, dst))
            return (None, "translation failed: no internet", 0.0)

        meeting_mod.set_translate_fn(_failing_translate)
        ok, _ = self._session.start("offline check")
        self.assertTrue(ok)
        self._session.set_translation("Japanese", "English")
        self._feed_mic(15)
        landed = _wait_until(
            lambda: self._session.live.segment_count >= 1)
        self.assertTrue(landed, "no live segment landed")
        self.assertEqual(
            self._session.live.segments[0]["translated"], None)
        status = self._session.status()
        self.assertIn("no internet",
                      status["live_translation_error"])
        # A second chunk transcribes but does NOT retry translation.
        self._feed_mic(15)
        landed = _wait_until(
            lambda: self._session.live.segment_count >= 2)
        self.assertTrue(landed, "transcription stopped after the "
                        "translate failure — the meeting must not "
                        "be blocked by translation")
        self.assertEqual(len(self._translate_calls), 1)
        self._session.stop()

    def test_stop_time_retranslate_fills_gaps_only(self):
        self._transcribe_texts = [JA, JA2, JA + "\n" + JA2]
        ok, _ = self._session.start("stop fill check")
        self.assertTrue(ok)
        self._session.set_translation("Japanese", "English")
        self._feed_mic(15)
        landed = _wait_until(
            lambda: self._session.live.translated_segment_count >= 1)
        self.assertTrue(landed)
        # Translation off: chunks are 60 s again, so the next
        # segment needs a full 60 s of audio — and it lands
        # untranslated.
        self._session.stop_translation()
        self._feed_mic(60)
        landed = _wait_until(
            lambda: self._session.live.segment_count >= 2)
        self.assertTrue(landed)
        self.assertIsNone(self._session.live.segments[1]["translated"])
        ok, result = self._session.stop()
        self.assertTrue(ok)
        # The stop-time pass filled the gap; the live translation
        # stands as shown (not re-translated).
        self.assertEqual(result["live_translated_segment_count"], 2)
        bilingual = result.get("transcript_bilingual") or ""
        self.assertIn(EN, bilingual)
        self.assertIn(EN2, bilingual)
        self.assertIn(JA, bilingual)
        self.assertIn(JA2, bilingual)
        transcript_path = Path(result["transcript_path"])
        self.assertIn(EN2, transcript_path.read_text(
            encoding="utf-8"))

    def test_stop_clears_the_pair(self):
        ok, _ = self._session.start("pair clear check")
        self.assertTrue(ok)
        self._session.set_translation("Japanese", "English")
        ok, _result = self._session.stop()
        self.assertTrue(ok)
        self.assertIsNone(self._session._translation)
        self.assertEqual(
            self._session.status()["live_chunk_seconds"], 60)


class TestVoice(_LiveSessionCase):
    def test_status_is_a_read(self):
        verdict = classify_call("translate_meeting",
                                {"action": "status"})
        self.assertTrue(verdict.is_read)
        self.assertFalse(verdict.needs_confirmation)
        self.assertFalse(_needs_confirmation(
            "translate_meeting", {"action": "status"}))
        result = _result(_call("translate_meeting",
                               {"action": "status"}))
        self.assertTrue(result.get("ok"), result)
        self.assertIn("isn't on", result["message"])

    def test_start_is_confirm_gated(self):
        verdict = classify_call("translate_meeting",
                                {"action": "start",
                                 "source": "Japanese",
                                 "target": "English"})
        self.assertFalse(verdict.is_read)
        self.assertTrue(verdict.needs_confirmation)
        self.assertEqual(tool_tier(
            "translate_meeting",
            {"action": "start"})[0], "T2")
        # Without a confirm handler the funnel refuses outright.
        payload = _call("translate_meeting",
                        {"action": "start", "source": "Japanese",
                         "target": "English"})
        self.assertEqual(payload.get("status"), "refused")
        self.assertEqual(payload.get("kind"), "not_confirmed")
        self.assertIsNone(self._session._translation)
        # With approval it sets the pair for the next meeting.
        result = _result(_call("translate_meeting",
                               {"action": "start",
                                "source": "Japanese",
                                "target": "English"},
                               approve=True))
        self.assertTrue(result.get("ok"), result)
        self.assertIn("next meeting", result["message"])
        self.assertEqual(self._session._translation["source"], "ja")

    def test_start_unknown_language_refuses(self):
        result = _result(_call("translate_meeting",
                               {"action": "start",
                                "source": "Klingon",
                                "target": "English"},
                               approve=True))
        self.assertFalse(result.get("ok"), result)
        self.assertIn("Klingon", result["message"])

    def test_speak_on_off_and_stop_via_voice(self):
        _result(_call("translate_meeting",
                      {"action": "start", "source": "Japanese",
                       "target": "English"}, approve=True))
        result = _result(_call("translate_meeting",
                               {"action": "speak-on"}, approve=True))
        self.assertTrue(result.get("ok"), result)
        self.assertIn("other side's words only", result["message"])
        result = _result(_call("translate_meeting",
                               {"action": "speak-off"}, approve=True))
        self.assertTrue(result.get("ok"), result)
        result = _result(_call("translate_meeting",
                               {"action": "stop"}, approve=True))
        self.assertTrue(result.get("ok"), result)
        self.assertFalse(self._session._translating)
        self.assertIsNotNone(self._session._translation)
        result = _result(_call("translate_meeting",
                               {"action": "status"}))
        self.assertIn("paused", result["message"])


class TestTimings(_LiveSessionCase):
    def test_translate_one_chunk_is_fast(self):
        import time as _time

        start = _time.perf_counter()
        translated, error, ms = meeting_mod._translate_one_text(
            JA, "Japanese", "English")
        elapsed_ms = (_time.perf_counter() - start) * 1000.0
        self.assertEqual(translated, EN)
        self.assertIsNone(error)
        # MEASURED on this Linux headless box, fake translator:
        # one chunk translates in well under 100 ms of local work
        # (the real Gemini round-trip is the unmeasured part, and
        # the field check measures it per part).
        print("MEASURED translate one 15 s chunk (fake): %.2f ms "
              "local, translator reported %.2f ms"
              % (elapsed_ms, ms))
        self.assertLess(elapsed_ms, 100.0)

    def test_live_translation_lands_within_budget(self):
        ok, _ = self._session.start("timing check")
        self.assertTrue(ok)
        self._session.set_translation("Japanese", "English")
        start = time.monotonic()
        self._feed_mic(15)
        landed = _wait_until(
            lambda: self._session.live.translated_segment_count >= 1,
            timeout=5.0)
        elapsed_s = time.monotonic() - start
        self.assertTrue(landed, "no translated segment landed")
        # MEASURED on this Linux headless box, fake transcribe +
        # fake translate: speech to translated text shown in
        # under 5 s of loop latency (the 15 s chunk wait dominates
        # in a real meeting — the §4d budget is 20 s end to end).
        print("MEASURED speech to translated segment (fake "
              "engines): %.2f s" % elapsed_s)
        self.assertLess(elapsed_s, 5.0)
        self._session.stop()


if __name__ == "__main__":
    unittest.main()
