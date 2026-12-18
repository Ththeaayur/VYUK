import json
import math
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

from core import meeting
from core.brain.turn_machine_dictation import DictationMode
from core.voice import asr


def _write_wav(path, seconds, rate=16000):
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(b"\x01\x00" * int(seconds * rate))


class _Seg:
    def __init__(self, text="hi", start=0.0, end=1.0,
                 avg_logprob=-0.2, no_speech_prob=0.1, words=None):
        self.text = text
        self.start = start
        self.end = end
        self.avg_logprob = avg_logprob
        self.no_speech_prob = no_speech_prob
        self.words = words or []


class TestChunkPartialHonesty(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_failed_middle_chunk_is_partial_not_complete(self):
        path = self.dir / "a.wav"
        _write_wav(path, 300)
        calls = {"n": 0}

        def fake(pcm, language=None):
            calls["n"] += 1
            if calls["n"] == 2:
                return {"engine": "unavailable", "text": "",
                        "error": "engine died"}
            return {"engine": "faster-whisper",
                    "text": f"chunk{calls['n']} words"}

        with mock.patch.object(meeting, "_transcribe_pcm", fake):
            result = meeting._transcribe_wav(path)
        self.assertTrue(result["partial"])
        self.assertIn("Partial transcript", result["error"])
        self.assertIn("2:00-4:00", result["error"])
        self.assertEqual(result["total_chunks"], 3)
        self.assertEqual(len(result["failed_chunks"]), 1)
        self.assertIn("chunk1 words", result["text"])
        self.assertIn("chunk3 words", result["text"])

    def test_segment_end_is_real_chunk_end(self):
        path = self.dir / "b.wav"
        _write_wav(path, 130)
        fake = lambda pcm, language=None: {
            "engine": "faster-whisper", "text": "hello"}
        with mock.patch.object(meeting, "_transcribe_pcm", fake):
            result = meeting._transcribe_wav_segments(path)
        self.assertEqual(result["segments"][-1]["end"], 130.0)
        self.assertFalse(result["partial"])

    def test_all_chunks_failed_is_unavailable(self):
        path = self.dir / "c.wav"
        _write_wav(path, 10)
        fake = lambda pcm, language=None: {
            "engine": "unavailable", "text": "", "error": "no engine"}
        with mock.patch.object(meeting, "_transcribe_pcm", fake):
            result = meeting._transcribe_wav(path)
        self.assertEqual(result["engine"], "unavailable")
        self.assertEqual(result["error"], "no engine")

    def test_partial_chunk_text_kept_and_named(self):
        path = self.dir / "d.wav"
        _write_wav(path, 10)
        fake = lambda pcm, language=None: {
            "engine": "faster-whisper", "text": "half a sentence",
            "partial": True, "partial_error": "stream died"}
        with mock.patch.object(meeting, "_transcribe_pcm", fake):
            result = meeting._transcribe_wav(path)
        self.assertTrue(result["partial"])
        self.assertIn("half a sentence", result["text"])

    def test_silence_is_empty_not_partial(self):
        path = self.dir / "e.wav"
        _write_wav(path, 10)
        fake = lambda pcm, language=None: {
            "engine": "faster-whisper", "text": "  "}
        with mock.patch.object(meeting, "_transcribe_pcm", fake):
            result = meeting._transcribe_wav(path)
        self.assertEqual(result["text"], "")
        self.assertFalse(result["partial"])
        self.assertIsNone(result["error"])

    def test_corrupt_rate_header_refused_not_no_speech(self):
        path = self.dir / "f.wav"
        _write_wav(path, 2)
        data = bytearray(path.read_bytes())
        data[24:28] = (0).to_bytes(4, "little")
        path.write_bytes(bytes(data))
        result = meeting._transcribe_wav(path)
        self.assertEqual(result["engine"], "unavailable")
        self.assertIn("corrupt", result["error"])

    def test_resample_shapes_refuse(self):
        with self.assertRaises(ValueError):
            meeting._resample_to_16k(b"\x01\x00\x02", 8000)
        with self.assertRaises(ValueError):
            meeting._resample_to_16k(b"\x01\x00" * 10, 44100.9)
        with self.assertRaises(ValueError):
            meeting._resample_to_16k(b"\x01\x00" * 10, True)
        self.assertEqual(
            len(meeting._resample_to_16k(b"\x01\x00" * 44100, 44100)),
            32000)


class TestVideoSegmentShapes(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.video = Path(self._tmp.name) / "v.mp4"
        self.video.write_bytes(b"x")

    def tearDown(self):
        self._tmp.cleanup()

    def test_broken_segments_dropped_and_counted(self):
        fake = lambda src: {"engine": "faster-whisper", "segments": [
            {"start": math.nan, "end": math.inf, "text": "hello"},
            {"start": 10, "end": 5, "text": "reversed"},
            {"start": -3, "end": -1, "text": "negative"},
            {"start": 0, "end": 2, "text": "  "},
            {"start": 4, "end": 6, "text": "real words"},
            {"start": 1, "end": 3, "text": "first words"},
        ]}
        result = meeting.transcribe_video_segments(
            self.video, transcribe_fn=fake)
        self.assertTrue(result["ok"])
        self.assertEqual([s["text"] for s in result["segments"]],
                         ["first words", "real words"])
        self.assertEqual(result["dropped_segments"], 4)
        json.dumps(result["segments"], allow_nan=False)

    def test_all_blank_segments_is_no_speech(self):
        fake = lambda src: {"engine": "faster-whisper", "segments": [
            {"start": 0, "end": 2, "text": ""},
            {"start": 2, "end": 4, "text": "   "}]}
        result = meeting.transcribe_video_segments(
            self.video, transcribe_fn=fake)
        self.assertFalse(result["ok"])
        self.assertIn("No speech", result["error"])


class TestAsrShapes(unittest.TestCase):
    def test_sample_rate_shapes_refuse_without_raising(self):
        for rate in (None, "abc", 16000.9, True, math.nan, 8000):
            result = asr.transcribe_with_words(
                b"\x00\x00" * 100, sample_rate=rate)
            self.assertEqual(result["engine"], "unavailable", rate)
            self.assertIn("sample_rate", result["error"])

    def test_threshold_and_beam_shapes_refuse(self):
        pcm = b"\x00\x00" * 100
        for kwargs in ({"beam_size": math.inf}, {"beam_size": 0},
                       {"beam_size": 2.5}, {"beam_size": True},
                       {"no_speech_threshold": math.nan},
                       {"no_speech_threshold": 1.5},
                       {"log_prob_threshold": math.inf},
                       {"log_prob_threshold": 0.5}):
            result = asr.transcribe_with_words(pcm, **kwargs)
            self.assertEqual(result["engine"], "unavailable", kwargs)
            self.assertIn("invalid transcription settings",
                          result["error"])

    def test_oversize_pcm_refused_with_chunking_named(self):
        pcm = b"\x00\x00" * (asr.MAX_PCM_SECONDS * 16000 + 1)
        result = asr.transcribe_with_words(pcm)
        self.assertEqual(result["engine"], "unavailable")
        self.assertIn("chunks", result["error"])

    def test_segment_dict_sanitised(self):
        class Word:
            word = "hi"
            start = -5
            end = -1
            probability = 7.0
        seg = _Seg(start=math.nan, end=math.inf,
                   avg_logprob="x", no_speech_prob=2.5,
                   words=[Word()])
        result = asr._segment_to_dict(seg)
        self.assertEqual(result["start"], 0.0)
        self.assertEqual(result["end"], 0.0)
        self.assertIsNone(result["avg_logprob"])
        self.assertEqual(result["no_speech_prob"], 1.0)
        self.assertEqual(result["words"][0]["probability"], 1.0)
        json.dumps(result, allow_nan=False)

    def test_hallucination_segment_dropped_from_text(self):
        seg_dicts = [
            {"text": "real words", "avg_logprob": -0.2,
             "no_speech_prob": 0.1},
            {"text": "Thank you.", "avg_logprob": -2.0,
             "no_speech_prob": 0.95},
            {"text": "unscored words", "avg_logprob": None,
             "no_speech_prob": None},
        ]
        text, dropped = asr._assemble_text(seg_dicts, 0.6, -1.0)
        self.assertEqual(text, "real words unscored words")
        self.assertEqual(dropped, 1)

    def test_mid_stream_failure_keeps_partial(self):
        def gen():
            yield _Seg(text="first part")
            raise RuntimeError("stream died")
        seg_dicts, error = asr._collect_segments(gen())
        self.assertEqual(len(seg_dicts), 1)
        self.assertEqual(seg_dicts[0]["text"], "first part")
        self.assertTrue(error)


class TestDictationMode(unittest.TestCase):
    def test_verbatim_punctuation_and_casing(self):
        mode = DictationMode()
        mode.enter()
        try:
            kind, value = mode.route_text("Hello, World. It's FINE!")
            self.assertEqual((kind, value),
                             ("insert", "Hello, World. It's FINE!"))
            self.assertEqual(mode.full_text(),
                             "Hello, World. It's FINE!")
        finally:
            mode.exit()

    def test_blank_and_non_string_segments_not_stored(self):
        mode = DictationMode()
        mode.enter()
        try:
            mode.route_text("real")
            mode.route_text("")
            mode.route_text("   ")
            self.assertEqual(mode.route_text(123), ("insert", ""))
            self.assertEqual(mode.route_text(None), ("insert", ""))
            self.assertEqual(mode.segments(), ["real"])
            self.assertEqual(mode.full_text(), "real")
        finally:
            mode.exit()

    def test_new_session_starts_clean(self):
        mode = DictationMode()
        mode.enter()
        mode.route_text("old session words")
        mode.exit()
        self.assertEqual(mode.segments(), ["old session words"])
        mode.enter()
        try:
            self.assertEqual(mode.segments(), [])
            self.assertEqual(mode.full_text(), "")
        finally:
            mode.exit()

    def test_store_bound_counted_not_silent(self):
        mode = DictationMode()
        mode.MAX_STORED_SEGMENTS = 2
        mode.enter()
        try:
            for word in ("one", "two", "three"):
                kind, value = mode.route_text(word)
                self.assertEqual((kind, value), ("insert", word))
            self.assertEqual(mode.segments(), ["one", "two"])
            self.assertEqual(mode.dropped_segments(), 1)
        finally:
            mode.exit()

    def test_smart_turn_non_finite_never_fires(self):
        mode = DictationMode()
        mode.enter()
        try:
            self.assertFalse(mode.smart_turn_may_fire(math.inf))
            self.assertFalse(mode.smart_turn_may_fire(math.nan))
            self.assertFalse(mode.smart_turn_may_fire(-1))
            self.assertFalse(mode.smart_turn_may_fire(True))
            self.assertFalse(mode.smart_turn_may_fire(2.0))
            self.assertTrue(mode.smart_turn_may_fire(5.0))
        finally:
            mode.exit()

    def test_dictated_command_never_executes(self):
        mode = DictationMode()
        mode.enter()
        try:
            kind, _ = mode.route_text("delete everything now")
            self.assertEqual(kind, "insert")
            with self.assertRaises(Exception):
                mode.guarded_execute(lambda: "ran")
        finally:
            mode.exit()


if __name__ == "__main__":
    unittest.main()
