import asyncio
import queue
import statistics
import time
import unittest
from unittest import mock

import numpy as np


def _cpu_ms(fn, repeats=20):
    vals = []
    for _ in range(repeats):
        start = time.process_time()
        fn()
        vals.append((time.process_time() - start) * 1000)
    return min(vals)


def _pcm(level, samples=24000, seed=7):
    rng = np.random.default_rng(seed)
    return (rng.normal(0, level, samples)).astype(np.int16).tobytes()


def _rms(pcm):
    arr = np.frombuffer(pcm, dtype=np.int16).astype(np.float64)
    return float(np.sqrt(np.mean(arr * arr))) if arr.size else 0.0


class StageCpuBudgetTests(unittest.TestCase):
    def test_wake_and_vad_stage_budgets(self):
        from core.voice.local_client_vad import (
            NoiseFloorEstimator, _effective_vad_threshold)
        from core.voice.mic_loop import chunk_rms
        from core.voice.wake_word import _match_wake_phrase, _resample_int16

        chunk = _pcm(3000, samples=1024, seed=1)
        self.assertLess(_cpu_ms(lambda: chunk_rms(chunk), 100), 1.0)
        estimator = NoiseFloorEstimator()
        now = time.monotonic()
        for i in range(156):
            estimator.observe(100 + i % 50, now=now - 10 + i * 0.064)
        self.assertLess(
            _cpu_ms(lambda: estimator.observe(120.0), 100), 1.0)
        self.assertLess(
            _cpu_ms(lambda: _effective_vad_threshold(estimator), 100),
            1.0)
        samples48 = np.frombuffer(
            _pcm(3000, samples=3072, seed=2), dtype=np.int16)
        self.assertLess(
            _cpu_ms(lambda: _resample_int16(samples48, 48000, 16000), 100),
            2.0)
        self.assertLess(
            _cpu_ms(
                lambda: _match_wake_phrase("hey vyuk", ["hey vyuk"]),
                100),
            1.0)

    def test_transcribe_prep_and_route_stage_budgets(self):
        from core.brain.context import resolve_referent
        from core.voice.asr import _pcm_to_float
        from core.voice.local_client_classifier import (
            classify_turn_profile)

        pcm3s = _pcm(3000, samples=48000, seed=3)
        self.assertLess(_cpu_ms(lambda: _pcm_to_float(pcm3s), 50), 2.0)
        self.assertLess(
            _cpu_ms(
                lambda: classify_turn_profile(
                    "open chrome and check my mail"), 50),
            2.0)
        self.assertLess(
            _cpu_ms(
                lambda: resolve_referent(
                    [], "open chrome", last_chain=lambda: None), 50),
            2.0)

    def test_speech_prep_stage_budget(self):
        from core.voice.local_client_chunking import _rechunk_for_speech
        from core.voice.local_client_verbal import _speech_text

        reply = (
            "Done. I opened Chrome and loaded your mail. "
            "You have three unread messages, and the first one is "
            "from the bank. The meeting moved to four in the "
            "afternoon. Want me to read the bank message first?")
        self.assertLess(
            _cpu_ms(lambda: _rechunk_for_speech(reply), 50), 5.0)
        self.assertLess(_cpu_ms(lambda: _speech_text(reply), 50), 10.0)


class EndpointHangoverTests(unittest.TestCase):
    def _run_loop(self, speech_chunks):
        from core.voice.local_client_vad import NoiseFloorEstimator
        from core.voice.mic_loop import run_mic_loop

        mic_queue = queue.Queue()
        loud = np.full(1024, 3000, dtype=np.int16).tobytes()
        quiet = np.full(1024, 10, dtype=np.int16).tobytes()
        for _ in range(speech_chunks):
            mic_queue.put(loud)
        for _ in range(40):
            mic_queue.put(quiet)
        dispatched = []
        state = {"run": True}

        class _AudioManager:
            pass

        manager = _AudioManager()
        manager.mic_queue = mic_queue

        async def on_utterance(pcm, trailing_silence_s=0.0):
            dispatched.append((len(pcm), trailing_silence_s))
            state["run"] = False

        async def drive():
            await run_mic_loop(
                manager,
                running=lambda: state["run"],
                is_speaking=lambda: False,
                set_speaking=lambda value: None,
                interrupt_playback=lambda: None,
                on_utterance=on_utterance,
                estimator=NoiseFloorEstimator())

        start = time.monotonic()
        asyncio.run(asyncio.wait_for(drive(), timeout=5.0))
        return dispatched, (time.monotonic() - start) * 1000

    def test_normal_utterance_endpoint_hangover(self):
        dispatched, wall_ms = self._run_loop(16)
        self.assertEqual(len(dispatched), 1)
        self.assertGreaterEqual(dispatched[0][1], 0.8)
        self.assertLessEqual(dispatched[0][1], 0.9)
        self.assertLess(wall_ms, 100.0)

    def test_short_utterance_endpoint_hangover(self):
        dispatched, wall_ms = self._run_loop(5)
        self.assertEqual(len(dispatched), 1)
        self.assertGreaterEqual(dispatched[0][1], 2.0)
        self.assertLessEqual(dispatched[0][1], 2.1)
        self.assertLess(wall_ms, 100.0)


class StreamingLoudnessTests(unittest.TestCase):
    def test_single_segment_gain_matches_whole_utterance(self):
        from core import loudness

        pcm = _pcm(3000, seed=4)
        gain = loudness.gain_for_pcm(pcm)
        self.assertEqual(
            loudness.apply_gain_pcm(pcm, gain),
            loudness.normalize_pcm(pcm))

    def test_disabled_loudness_is_byte_identical(self):
        from core.config import config
        from core.voice.local_client_pcm import (
            _apply_streaming_gain, _streaming_loudness_gain)

        pcm = _pcm(3000, seed=5)
        with mock.patch.object(config, "tts_loudness_enabled", False):
            gain = _streaming_loudness_gain(pcm)
        self.assertIsNone(gain)
        self.assertIs(_apply_streaming_gain(pcm, gain), pcm)


class _FakeSpeechSession:
    def __init__(self, backend="builtin", synth_s=0.2, levels=None):
        from core.voice.local_client_speech import (
            LocalLiveSessionSpeechMixin)

        self._mixin = LocalLiveSessionSpeechMixin.__new__(
            LocalLiveSessionSpeechMixin)
        session = self._mixin
        session._backend = backend
        session._speaking = True
        session._running = True
        session._speech_queue = None
        session._join_tail = None
        session._karaoke_pending = None
        session._last_tts_rung = None
        session.on_audio_data = None
        session._audio_manager = None
        self.synth_s = synth_s
        self.levels = levels or {}
        self.synth_calls = []
        self.plays = []
        self.karaoke = []
        self.started = None
        self.first_play_s = None
        self.play_gate = None
        session._synthesize_kokoro = self._synth
        session._synthesize_piper = self._synth
        session._play_pcm = self._play

    async def _synth(self, text, mult=1.0):
        self.synth_calls.append(text)
        if self.synth_s:
            await asyncio.sleep(self.synth_s)
        return _pcm(self.levels.get(text, 3000), seed=abs(hash(text)) % 9999)

    async def _play(self, pcm, text_len=None):
        if self.first_play_s is None:
            self.first_play_s = time.monotonic() - self.started
        self.plays.append(pcm)
        self.karaoke.append(self._mixin._karaoke_pending)
        if self.play_gate is not None:
            await self.play_gate.wait()

    async def speak(self, count=5):
        units = [
            (f"Sentence number {i} here.", 1.0, i, 1)
            for i in range(count)]
        sentences = [(unit[0], unit[0]) for unit in units]
        self.started = time.monotonic()
        return await asyncio.wait_for(
            self._mixin._speak_chunked(units, sentences), timeout=10.0)


class TtsFirstAudioTests(unittest.TestCase):
    def test_builtin_first_audio_waits_for_first_segment_only(self):
        fake = _FakeSpeechSession(synth_s=0.2)
        result = asyncio.run(fake.speak(5))
        self.assertTrue(result)
        self.assertLess(fake.first_play_s, 0.45)
        self.assertGreaterEqual(len(fake.plays), 5)
        self.assertEqual(
            [tag[0] for tag in fake.karaoke[:5]], [0, 1, 2, 3, 4])

    def test_one_gain_preserves_relative_levels(self):
        levels = {
            "Sentence number 0 here.": 2000,
            "Sentence number 1 here.": 4000,
            "Sentence number 2 here.": 1000,
        }
        fake = _FakeSpeechSession(synth_s=0.0, levels=levels)
        result = asyncio.run(fake.speak(3))
        self.assertTrue(result)
        ratio = _rms(fake.plays[1]) / _rms(fake.plays[0])
        self.assertGreater(ratio, 1.6)
        self.assertLess(ratio, 2.4)

    def test_barge_in_mid_stream_stops_without_hang(self):
        fake = _FakeSpeechSession(synth_s=0.05)
        original_play = fake._play

        async def play_then_interrupt(pcm, text_len=None):
            await original_play(pcm, text_len=text_len)
            if len(fake.plays) >= 2:
                fake._mixin._speaking = False

        fake._mixin._play_pcm = play_then_interrupt
        result = asyncio.run(fake.speak(6))
        self.assertTrue(result)
        self.assertLess(len(fake.plays), 6)

    def test_producer_stays_bounded_ahead_of_playback(self):
        async def drive():
            fake = _FakeSpeechSession(synth_s=0.0)
            fake.play_gate = asyncio.Event()
            task = asyncio.create_task(fake.speak(10))
            await asyncio.sleep(0.3)
            ahead = len(fake.synth_calls)
            fake.play_gate.set()
            await asyncio.wait_for(task, timeout=10.0)
            return ahead, len(fake.plays)

        ahead, plays = asyncio.run(drive())
        self.assertLessEqual(ahead, 4)
        self.assertGreaterEqual(plays, 10)


if __name__ == "__main__":
    unittest.main()
