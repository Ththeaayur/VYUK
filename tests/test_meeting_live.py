"""Meeting copilot, live layer — Build Phase 4 (build plan §3).

Headless tests for ``core/meeting_live.py`` and the live wiring
in ``core/meeting.py``. Fakes only: a fake capture backend feeding
synthetic PCM, a fake transcriber, a stubbed capture guard. No
real mic, no real audio, no faster-whisper (not installed in the
lab). The real-Windows leg (a real meeting on his machine, mic +
system audio, live questions mid-meeting) is a field leg, owed,
not this suite.
"""

import math
import struct
import tempfile
import time
import unittest
import wave
from pathlib import Path
from unittest import mock

from core import capture_guard
from core import meeting as meeting_mod
from core import meeting_live
from core.daily_meeting import _extract_action_items

CANNED = ("discussed the launch plan\n"
          "Action: Aayur will send the timeline")


def _sine_pcm(seconds: float = 0.5, freq: float = 440.0,
              rate: int = 16000) -> bytes:
    """Synthetic 16 kHz mono int16 PCM (a sine burst — test audio only)."""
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


class TestLiveTranscript(unittest.TestCase):
    def test_append_once_by_segment_id(self):
        live = meeting_live.LiveTranscript()
        self.assertTrue(live.append("hello meeting", offset_s=0,
                                    segment_id="live-microphone-0"))
        self.assertFalse(live.append("hello meeting", offset_s=0,
                                     segment_id="live-microphone-0"))
        self.assertEqual(live.segment_count, 1)
        # Same text, a different id: a genuinely new segment.
        self.assertTrue(live.append("hello meeting", offset_s=60,
                                    segment_id="live-microphone-60"))
        self.assertEqual(live.segment_count, 2)

    def test_append_once_by_content_without_id(self):
        live = meeting_live.LiveTranscript()
        self.assertTrue(live.append("same words", offset_s=0))
        # Re-polling the same segment (same source/offset/text)
        # is a no-op; the same words at a later offset are new.
        self.assertFalse(live.append("same words", offset_s=0))
        self.assertTrue(live.append("same words", offset_s=60))
        self.assertEqual(live.segment_count, 2)

    def test_empty_text_never_stored(self):
        live = meeting_live.LiveTranscript()
        self.assertFalse(live.append("   "))
        self.assertFalse(live.append(""))
        self.assertEqual(live.segment_count, 0)

    def test_segments_ordered_and_timestamped(self):
        live = meeting_live.LiveTranscript()
        live.append("first line", source="microphone", offset_s=0,
                    segment_id="a")
        live.append("second line", source="system audio", offset_s=60,
                    segment_id="b")
        shown = live.transcript_so_far()
        self.assertIn("[00:00] [microphone] first line", shown)
        self.assertIn("[01:00] [system audio] second line", shown)
        self.assertLess(shown.index("first line"),
                        shown.index("second line"))
        # Plain text (the notes input) carries no timestamps.
        self.assertEqual(live.transcript_text(),
                         "first line\nsecond line")

    def test_set_final_transcript_reuses_live_offsets(self):
        live = meeting_live.LiveTranscript()
        live.append("discussed the launch plan", offset_s=0,
                    segment_id="live-microphone-0")
        live.set_final_transcript(
            "discussed the launch plan\n"
            "Action: Aayur will send the timeline")
        self.assertEqual(
            live.transcript_text(),
            "discussed the launch plan\n"
            "Action: Aayur will send the timeline")
        segments = live.segments
        self.assertEqual(segments[0]["offset_s"], 0)
        self.assertEqual(segments[0]["source"], "microphone")
        # Two-track headers set the source for following lines.
        live.set_final_transcript(
            "[microphone]\nhello\n\n[system audio]\nworld\n")
        self.assertEqual(
            [s["source"] for s in live.segments],
            ["microphone", "system audio"])
        self.assertEqual(live.transcript_text(),
                         "[microphone]\nhello\n\n[system audio]\nworld\n")


class TestMeetingQuestionMatching(unittest.TestCase):
    def test_match_variants(self):
        self.assertEqual(
            meeting_live.matches_meeting_question(
                "in this meeting, what did she just decide?"),
            "what did she just decide")
        self.assertEqual(
            meeting_live.matches_meeting_question(
                "ask the meeting: what was agreed about the launch?"),
            "what was agreed about the launch")
        self.assertEqual(
            meeting_live.matches_meeting_question(
                "what did she just decide in this meeting?"),
            "what did she just decide in this meeting")
        self.assertEqual(
            meeting_live.matches_meeting_question(
                "in the meeting"),
            "")
        self.assertEqual(
            meeting_live.matches_meeting_question(
                "what is the meeting so far?"),
            "")

    def test_non_matches_fall_through(self):
        for text in ("what did she just decide?",
                     "what was agreed?",
                     "hello",
                     "",
                     "what's on my screen?"):
            self.assertIsNone(
                meeting_live.matches_meeting_question(text),
                text)


class TestLiveQA(unittest.TestCase):
    def _live_with(self, *texts):
        live = meeting_live.LiveTranscript()
        for i, text in enumerate(texts):
            live.append(text, offset_s=i * 60,
                        segment_id=f"seg-{i}")
        return live

    def test_quotes_verbatim_with_timestamp(self):
        live = self._live_with(
            "discussed the launch plan",
            "we decided to ship on Friday")
        answer = meeting_live.answer_question(
            "what did we decide in this meeting?", live=live,
            running=True)
        self.assertIn("we decided to ship on Friday", answer)
        self.assertIn("[01:00]", answer)
        # The non-matching line is not quoted as the answer.
        self.assertNotIn("discussed the launch plan", answer)

    def test_decision_question_boosts_decision_lines(self):
        live = self._live_with(
            "the weather was mentioned briefly",
            "Action: Aayur will send the timeline")
        answer = meeting_live.answer_question(
            "what was decided in this meeting?", live=live,
            running=True)
        self.assertIn("Aayur will send the timeline", answer)

    def test_not_said_yet_names_what_was_said(self):
        live = self._live_with("discussed the launch plan")
        answer = meeting_live.answer_question(
            "what was agreed about the budget?", live=live,
            running=True)
        self.assertIn("hasn't been said yet in this meeting", answer)
        self.assertIn("discussed the launch plan", answer)

    def test_empty_question_describes_so_far(self):
        live = self._live_with(
            "discussed the launch plan",
            "Action: Aayur will send the timeline")
        answer = meeting_live.answer_question("", live=live, running=True)
        self.assertIn("discussed the launch plan", answer)
        self.assertIn("Aayur will send the timeline", answer)

    def test_no_meeting_honest_line(self):
        live = meeting_live.LiveTranscript()
        answer = meeting_live.answer_question(
            "what was decided?", live=live, running=False)
        self.assertIn("No meeting in progress", answer)

    def test_running_but_nothing_transcribed_yet(self):
        live = meeting_live.LiveTranscript()
        answer = meeting_live.answer_question(
            "what was decided?", live=live, running=True)
        self.assertIn("Nothing has been transcribed yet", answer)

    def test_engine_absent_honest_line_meeting_still_records(self):
        live = meeting_live.LiveTranscript()
        answer = meeting_live.answer_question(
            "what was decided?", live=live, running=True,
            engine_error="faster-whisper is not installed")
        self.assertIn("Transcription isn't available right now", answer)
        self.assertIn("faster-whisper is not installed", answer)
        self.assertIn("still recording", answer)

    def test_ended_meeting_answers_from_its_transcript(self):
        live = self._live_with("we decided to ship on Friday")
        answer = meeting_live.answer_question(
            "what did we decide?", live=live, running=False)
        self.assertIn("has ended", answer)
        self.assertIn("we decided to ship on Friday", answer)

    def test_answer_never_raises(self):
        live = meeting_live.LiveTranscript()
        self.assertIsInstance(
            meeting_live.answer_question(None, live=live, running=True),
            str)


class TestMeetilyLiveSession(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._tmp_path = Path(self._tmp.name)
        self._data_patch = mock.patch.object(meeting_mod, "_DATA_DIR",
                                             self._tmp_path)
        self._data_patch.start()
        self._guard_patch = mock.patch.object(
            capture_guard, "ensure_capture_allowed",
            return_value=(True, "ok"),
        )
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
        self._seen_pcm: list[bytes] = []

        def _fake_transcribe(pcm_bytes):
            self._seen_pcm.append(bytes(pcm_bytes))
            return {
                "engine": "faster-whisper",
                "text": CANNED,
                "segments": [],
                "language": "en",
                "model_arg": "small",
                "elapsed_s": 0.01,
                "error": None,
            }

        self._transcribe_patch = mock.patch.object(
            meeting_mod, "_transcribe_pcm", side_effect=_fake_transcribe)
        self._transcribe_patch.start()

    def tearDown(self):
        if self._session.state == "recording":
            try:
                self._session.stop()
            except Exception:  # noqa: BLE001 — tearDown is best-effort
                pass
        self._transcribe_patch.stop()
        meeting_mod.reset_seams()
        self._ended_patch.stop()
        self._started_patch.stop()
        self._guard_patch.stop()
        self._data_patch.stop()
        self._tmp.cleanup()

    def _feed_seconds(self, seconds: int) -> None:
        for _ in range(seconds):
            self._backend.feed(_sine_pcm(1.0))

    def test_live_chunk_lands_after_60s(self):
        ok, _ = self._session.start("live check")
        self.assertTrue(ok)
        self._feed_seconds(60)
        landed = _wait_until(
            lambda: self._session.live.segment_count >= 1)
        self.assertTrue(landed, "no live segment after 60 s of audio")
        self.assertIn("discussed the launch plan",
                      self._session.live.transcript_text())
        shown = self._session.live.transcript_so_far()
        self.assertIn("[00:00] [microphone]", shown)
        ok, result = self._session.stop()
        self.assertTrue(ok)
        # Live chunk + stop-time full pass: two transcriptions of
        # the same audio — the live one provisional, the full one
        # authoritative.
        self.assertEqual(len(self._seen_pcm), 2)

    def test_second_chunk_gets_next_timestamp(self):
        ok, _ = self._session.start("two chunks")
        self.assertTrue(ok)
        self._feed_seconds(120)
        landed = _wait_until(
            lambda: self._session.live.segment_count >= 2)
        self.assertTrue(landed, "second live segment never landed")
        shown = self._session.live.transcript_so_far()
        self.assertIn("[00:00]", shown)
        self.assertIn("[01:00]", shown)
        self._session.stop()

    def test_short_meeting_has_no_live_segments_but_still_notes(self):
        ok, _ = self._session.start("short")
        self.assertTrue(ok)
        self._backend.feed(_sine_pcm(0.5))
        self.assertEqual(self._session.live.segment_count, 0)
        self.assertIn("Nothing has been transcribed yet",
                      self._session.ask_live("what was decided?"))
        ok, result = self._session.stop()
        self.assertTrue(ok)
        self.assertIsNotNone(result["notes"])
        self.assertEqual(result["live_segment_count"], 0)

    def test_live_action_items_match_final_notes(self):
        ok, _ = self._session.start("launch review")
        self.assertTrue(ok)
        self._feed_seconds(60)
        self.assertTrue(_wait_until(
            lambda: self._session.live.segment_count >= 1))
        live_items = self._session.live_action_items()
        self.assertTrue(
            any("Aayur will send the timeline" in item
                for item in live_items),
            live_items)
        # The live Q&A answers from the transcript so far, too.
        self.assertIn(
            "Aayur will send the timeline",
            self._session.ask_live(
                "what was decided in this meeting?"))
        ok, result = self._session.stop()
        self.assertTrue(ok)
        notes = result["notes"]
        self.assertIsNotNone(notes)
        # Same extractor over the same (reconciled) text: the
        # final notes' action items ARE the live items.
        self.assertEqual(notes["action_items"],
                         result["live_action_items"])
        self.assertEqual(notes["action_items"],
                         _extract_action_items(result["transcript"]))
        self.assertEqual(result["live_segment_count"], 1)

    def test_meeting_status_reports_live_transcript(self):
        self._session.start("sync")
        prose = self._session.status()
        self.assertEqual(prose["live_segment_count"], 0)
        self._feed_seconds(60)
        self.assertTrue(_wait_until(
            lambda: self._session.live.segment_count >= 1))
        from core.funnel.tools_registry import tools
        out = tools.execute("meeting_status", {})["result"]
        self.assertIn("Live transcript so far: 1 segment(s)", out)
        self.assertIn("1 action item(s)", out)
        self._session.stop()

    def test_live_engine_unavailable_is_honest_and_still_records(self):
        def _unavailable(pcm_bytes):
            return {"engine": "unavailable", "text": "", "segments": [],
                    "language": None, "model_arg": "small",
                    "elapsed_s": 0.0,
                    "error": "faster-whisper is not installed"}

        with mock.patch.object(meeting_mod, "_transcribe_pcm",
                               side_effect=_unavailable):
            ok, _ = self._session.start("engine down")
            self.assertTrue(ok)
            self._feed_seconds(60)
            self.assertTrue(_wait_until(
                lambda: self._session.status()["live_engine_error"]
                is not None))
            answer = self._session.ask_live("what was decided?")
            self.assertIn("Transcription isn't available right now",
                          answer)
            self.assertIn("faster-whisper is not installed", answer)
            # The meeting itself is still recording.
            self.assertEqual(self._session.state, "recording")
            ok, result = self._session.stop()
        self.assertTrue(ok)
        self.assertIsNone(result["notes"])
        self.assertIn("not installed", result["error"])

    def test_ask_live_without_meeting(self):
        self.assertIn("No meeting in progress",
                      self._session.ask_live("what was decided?"))

    def test_ingest_segment_dedupes(self):
        self._session.start("dedup")
        self.assertTrue(self._session.ingest_segment(
            "hello", offset_s=0, segment_id="x"))
        self.assertFalse(self._session.ingest_segment(
            "hello", offset_s=0, segment_id="x"))
        self.assertEqual(self._session.live.segment_count, 1)
        self._session.stop()

    def test_no_network_imports_in_live_module(self):
        import ast

        for mod in (meeting_mod, meeting_live):
            src = Path(mod.__file__).read_text(encoding="utf-8")
            tree = ast.parse(src)
            banned = {"socket", "requests", "urllib", "http",
                      "httpx", "aiohttp"}
            imported = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imported.update(a.name.split(".")[0]
                                    for a in node.names)
                elif isinstance(node, ast.ImportFrom):
                    if node.module:
                        imported.add(node.module.split(".")[0])
            self.assertEqual(imported & banned, set(),
                             f"{mod.__name__} imports a network module")


if __name__ == "__main__":
    unittest.main()
