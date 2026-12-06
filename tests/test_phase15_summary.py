"""Phase 15, item 15.3 — summarise video and audio.

Transcript first, summary second, quotes pinned. Tests use
injected segments / fake caption tracks — no faster-whisper, no
yt-dlp, no network on this box (both are absent here, and the
honest-refusal paths for that are tested too).
"""

import pathlib
import tempfile
import time
import unittest

from core import summary as sm
from core import youtube_captions as yc
from core.meeting import summarise_meeting_recording

_VTT = """WEBVTT

00:00:01.000 --> 00:00:04.000
Welcome to the meeting, everyone.

00:00:04.000 --> 00:00:08.500
Today we will decide the launch date for the new release.

00:00:08.500 --> 00:00:12.000
Today we will decide the launch date for the new release.

00:00:12.000 --> 00:00:16.000
Action: Priya will send the launch checklist by Friday.
"""

_SEGMENTS = [
    {"start": 0.0, "end": 60.0,
     "text": "Welcome to the planning meeting. We need to decide the launch date today."},
    {"start": 60.0, "end": 120.0,
     "text": "The launch date is the twelfth of March. Priya will send the launch checklist by Friday."},
    {"start": 120.0, "end": 180.0,
     "text": "Action: Priya will send the launch checklist by Friday. The budget is approved for the launch."},
    {"start": 180.0, "end": 240.0,
     "text": "We agreed the launch date is the twelfth of March and the budget is approved."},
]


class TestVtt(unittest.TestCase):
    def test_parse_vtt_segments_with_timestamps(self):
        segments = yc.parse_vtt(_VTT)
        # Identical consecutive cues merge: 4 cues -> 3 segments.
        self.assertEqual(len(segments), 3)
        self.assertAlmostEqual(segments[0]["start"], 1.0)
        self.assertAlmostEqual(segments[0]["end"], 4.0)
        self.assertEqual(segments[0]["text"],
                         "Welcome to the meeting, everyone.")
        self.assertAlmostEqual(segments[1]["start"], 4.0)
        self.assertAlmostEqual(segments[1]["end"], 12.0)

    def test_parse_vtt_timestamp(self):
        self.assertAlmostEqual(yc.parse_vtt_timestamp("00:01:02.500"), 62.5)
        self.assertAlmostEqual(yc.parse_vtt_timestamp("01:02.000"), 62.0)
        self.assertIsNone(yc.parse_vtt_timestamp("not a time"))

    def test_extract_video_id(self):
        self.assertEqual(
            yc.extract_video_id("https://www.youtube.com/watch?v=dQw4w9WgXcQ"),
            "dQw4w9WgXcQ")
        self.assertEqual(
            yc.extract_video_id("https://youtu.be/dQw4w9WgXcQ"),
            "dQw4w9WgXcQ")
        self.assertEqual(yc.extract_video_id("dQw4w9WgXcQ"), "dQw4w9WgXcQ")
        self.assertIsNone(yc.extract_video_id("https://example.com/"))
        self.assertIsNone(yc.extract_video_id(""))


class TestFetchCaptions(unittest.TestCase):
    def _info(self, **overrides):
        info = {"title": "Test video",
                "subtitles": {"en": [{"ext": "vtt",
                                       "url": "https://example.test/cap.vtt"}]},
                "automatic_captions": {}}
        info.update(overrides)
        return info

    def test_manual_captions_preferred_over_auto(self):
        def info_fn(url):
            return self._info(automatic_captions={
                "en": [{"ext": "vtt",
                        "url": "https://example.test/auto.vtt"}]})

        fetched = yc.fetch_youtube_captions(
            "dQw4w9WgXcQ", info_fn=info_fn,
            download_fn=lambda url: _VTT)
        self.assertTrue(fetched["ok"], fetched)
        self.assertEqual(fetched["caption_kind"], "manual")
        self.assertEqual(fetched["language"], "en")
        self.assertEqual(len(fetched["segments"]), 3)

    def test_no_captions_is_an_honest_refusal(self):
        fetched = yc.fetch_youtube_captions(
            "dQw4w9WgXcQ", info_fn=lambda url: self._info(
                subtitles={}, automatic_captions={}))
        self.assertFalse(fetched["ok"])
        self.assertIn("no captions", fetched["reason"])
        self.assertIn("can't download its audio yet", fetched["reason"])

    def test_no_yt_dlp_is_an_honest_refusal(self):
        # yt-dlp is not installed on this box: the real path refuses
        # without pretending to fetch anything.
        self.assertFalse(yc.yt_dlp_available())
        fetched = yc.fetch_youtube_captions("dQw4w9WgXcQ")
        self.assertFalse(fetched["ok"])
        self.assertIn("yt-dlp", fetched["reason"])

    def test_no_ffmpeg_and_no_audio_download_anywhere(self):
        # The module docstring NAMES ffmpeg in prose ("no
        # ffmpeg-dependent code") — check the code, not the prose:
        # no ffmpeg import/call and no audio-extraction call.
        text = pathlib.Path(yc.__file__).read_text(encoding="utf-8")
        body = text.split('"""', 2)[2] if text.count('"""') >= 2 else text
        self.assertNotIn("ffmpeg", body)
        self.assertNotIn("extract_audio", body)
        self.assertIn("skip_download", body)

    def test_summarise_youtube_video_end_to_end(self):
        def info_fn(url):
            return self._info()

        result = yc.summarise_youtube_video(
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            info_fn=info_fn, download_fn=lambda url: _VTT)
        self.assertTrue(result["ok"], result)
        summary = result["summary"]
        self.assertEqual(summary["source"]["kind"], "youtube")
        self.assertIn("captions from YouTube", summary["source"]["location"])
        self.assertTrue(summary["main_points"])
        for quote in summary["quotes"]:
            self.assertTrue(quote["timestamp"])
        # Local-only: no polish_fn means extractive only, with reason.
        self.assertFalse(result["polish"]["available"])
        self.assertIn("local-only", result["polish"]["reason"])

    def test_summarise_youtube_video_without_captions_refuses(self):
        result = yc.summarise_youtube_video(
            "dQw4w9WgXcQ",
            info_fn=lambda url: self._info(subtitles={},
                                           automatic_captions={}))
        self.assertFalse(result["ok"])
        self.assertIn("no captions", result["reason"])


class TestSummariseSegments(unittest.TestCase):
    def test_main_points_carry_timestamps_and_quotes_are_verbatim(self):
        result = sm.summarise_segments(
            _SEGMENTS, source={"kind": "recording",
                               "location": "transcript of test.wav"},
            title="test.wav", duration_s=240.0,
            engine="faster-whisper", model="small")
        self.assertTrue(result["ok"], result)
        summary = result["summary"]
        self.assertTrue(summary["main_points"])
        for point in summary["main_points"]:
            self.assertTrue(point["timestamp"].startswith("["))
            self.assertIn(point["text"], "\n".join(
                seg["text"] for seg in _SEGMENTS))
        ok, bad = sm.verify_quotes(summary["quotes"], _SEGMENTS)
        self.assertTrue(ok, bad)
        self.assertEqual(summary["source"]["diarisation"],
                         "none — quotes carry no speaker label")

    def test_planted_misquote_is_caught(self):
        quotes = [{"text": "The launch date is the first of January.",
                   "timestamp": "[01:00]"}]
        ok, bad = sm.verify_quotes(quotes, _SEGMENTS)
        self.assertFalse(ok)
        self.assertEqual(len(bad), 1)

    def test_empty_transcript_stops_the_pipeline(self):
        result = sm.summarise_segments(
            [], source={"kind": "recording", "location": "nowhere"})
        self.assertFalse(result["ok"])
        self.assertIn("no transcript", result["reason"])

    def test_length_scaling(self):
        self.assertEqual(sm.max_sentences_for_duration(240), 5)
        self.assertEqual(sm.max_sentences_for_duration(1500), 10)
        self.assertEqual(sm.max_sentences_for_duration(5400), 15)
        self.assertEqual(sm.max_sentences_for_duration(20000), 15)

    def test_action_items_only_from_segments_that_state_them(self):
        result = sm.summarise_segments(
            _SEGMENTS, source={"kind": "recording", "location": "x"},
            title="test.wav", duration_s=240.0)
        items = result["summary"]["decisions_action_items"]
        # The "Action:" line is stated; nothing is inferred.
        self.assertTrue(any("Priya will send the launch checklist" in item["text"]
                            for item in items))
        for item in items:
            self.assertTrue(item["timestamp"])


class TestPolishPostCheck(unittest.TestCase):
    def test_invented_claim_is_dropped_and_reported(self):
        polished = ("The launch date is the twelfth of March. "
                    "The team will also hire five new engineers.")
        checked = sm.polish_post_check(polished, _SEGMENTS)
        self.assertEqual(len(checked["kept"]), 1)
        self.assertEqual(len(checked["dropped"]), 1)
        self.assertIn("no transcript segment supports",
                      checked["dropped"][0]["reason"])

    def test_non_verbatim_quote_is_dropped(self):
        polished = ('Priya said "we will launch in January". '
                    'The launch date is the twelfth of March.')
        checked = sm.polish_post_check(polished, _SEGMENTS)
        self.assertEqual(len(checked["kept"]), 1)
        self.assertEqual(len(checked["dropped"]), 1)
        self.assertIn("not verbatim", checked["dropped"][0]["reason"])

    def test_verbatim_quote_is_kept(self):
        polished = ('Priya said "the launch date is the twelfth of March".')
        # The quoted span must match a segment verbatim (case as
        # spoken): use the exact segment wording.
        polished = ('Someone said "The launch date is the twelfth of March." '
                    'The launch date is the twelfth of March.')
        checked = sm.polish_post_check(polished, _SEGMENTS)
        self.assertEqual(checked["dropped"], [], checked)

    def test_summarise_media_with_inventing_polish(self):
        def polish_fn(prompt):
            return ("The launch date is the twelfth of March. "
                    "The CEO resigned yesterday.")

        result = sm.summarise_media(
            _SEGMENTS, source={"kind": "recording", "location": "x"},
            title="test.wav", duration_s=240.0, polish_fn=polish_fn)
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["polish"]["available"])
        self.assertNotIn("resigned", result["polish"]["text"])
        self.assertEqual(len(result["polish"]["dropped"]), 1)


class TestMeetingRecordingLeg(unittest.TestCase):
    def test_filename_only_and_wav_only(self):
        result = summarise_meeting_recording(
            "../secret/meeting.wav",
            transcribe_fn=lambda p: {"segments": [], "engine": "x"})
        self.assertFalse(result["ok"])
        self.assertIn("just the file name", result["reason"])
        result = summarise_meeting_recording(
            "meeting.mp4",
            transcribe_fn=lambda p: {"segments": [], "engine": "x"})
        self.assertFalse(result["ok"])
        self.assertIn("not a .wav", result["reason"])

    def test_missing_file_is_an_honest_refusal(self):
        result = summarise_meeting_recording("nope.wav")
        self.assertFalse(result["ok"])
        self.assertIn("No recording named", result["reason"])

    def test_happy_path_with_injected_transcription(self):
        with tempfile.TemporaryDirectory() as tmp:
            import core.meeting as meeting
            orig_dir = meeting._meeting_dir
            meeting._meeting_dir = lambda: pathlib.Path(tmp)
            try:
                path = pathlib.Path(tmp) / "meeting.wav"
                path.write_bytes(b"RIFF....WAVE")
                result = summarise_meeting_recording(
                    "meeting.wav",
                    transcribe_fn=lambda p: {
                        "segments": list(_SEGMENTS),
                        "engine": "faster-whisper"})
            finally:
                meeting._meeting_dir = orig_dir
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["summary"]["source"]["kind"], "recording")
        self.assertIn("meeting.wav", result["summary"]["source"]["location"])
        speech = sm.media_summary_speech(result)
        self.assertIn("From: transcript of meeting.wav", speech)

    def test_engine_unavailable_is_an_honest_refusal(self):
        with tempfile.TemporaryDirectory() as tmp:
            import core.meeting as meeting
            orig_dir = meeting._meeting_dir
            meeting._meeting_dir = lambda: pathlib.Path(tmp)
            try:
                (pathlib.Path(tmp) / "meeting.wav").write_bytes(b"x")
                result = summarise_meeting_recording(
                    "meeting.wav",
                    transcribe_fn=lambda p: {
                        "segments": [], "engine": "unavailable",
                        "error": "faster-whisper is not installed"})
            finally:
                meeting._meeting_dir = orig_dir
        self.assertFalse(result["ok"])
        self.assertIn("unavailable", result["reason"])


class TestExtractiveTiming(unittest.TestCase):
    def test_extractive_summary_200_sentences_is_fast(self):
        # MEASURED (this Linux box, headless): the plan's 113.8 ms
        # baseline, re-measured here. The budget is <= 500 ms p95
        # on the user's PC; this number is Linux headless, never a
        # Windows number.
        # 200 DISTINCT sentences (split_sentences drops exact
        # duplicates by design — a transcript that repeats "yeah"
        # five times does not get "yeah" five times in its summary).
        topics = ["launch", "budget", "release", "testing", "design",
                  "support", "pricing", "hiring", "marketing", "sales"]
        sentences = [
            "The %s review for week %d covered the %s plan and the "
            "next milestone for the team." % (
                topics[i % len(topics)], i, topics[(i + 3) % len(topics)])
            for i in range(200)]
        text = " ".join(sentences)
        start = time.monotonic()
        result = sm.summarise_text(text, max_sentences=5)
        elapsed_ms = (time.monotonic() - start) * 1000
        self.assertEqual(result["sentence_count"], 5)
        self.assertLess(elapsed_ms, 500.0)
        print("\nMEASURED extractive 200-sentence summary: %.1f ms "
              "(Linux headless, budget <= 500 ms)" % elapsed_ms)


if __name__ == "__main__":
    unittest.main()
