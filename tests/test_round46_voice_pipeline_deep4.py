import asyncio
import queue
import time

import numpy as np
import pytest

from core.voice.audio_devices_mic import AudioDevicesMicMixin
from core.voice.live_filler import FillerBridge
from core.voice.local_client_mic import LocalLiveSessionMicMixin
from core.voice.local_client_vad import NoiseFloorEstimator
from core.voice.mic_loop import run_mic_loop
from core.voice.noise_suppress import (
    GTCRNSuppressor,
    RNNoiseSuppressor,
    SpectralGateBaseline,
    SpeechScoreHarness,
    chain_suppressors,
    si_sdr,
)

LOUD = np.full(1024, 20000, dtype=np.int16).tobytes()
QUIET = np.zeros(1024, dtype=np.int16).tobytes()


class _Audio:
    def __init__(self, chunks):
        self.mic_queue = queue.Queue()
        for chunk in chunks:
            self.mic_queue.put(chunk)
        self.active = []

    def set_mic_consumer_active(self, value):
        self.active.append(value)


def _run_loop(audio, **overrides):
    got = []

    async def on_utterance(pcm, trailing_silence_s=0.0):
        got.append(pcm)

    hooks = dict(
        running=lambda: not audio.mic_queue.empty(),
        is_speaking=lambda: False,
        set_speaking=lambda value: None,
        interrupt_playback=lambda: None,
        on_utterance=on_utterance,
    )
    hooks.update(overrides)
    asyncio.run(asyncio.wait_for(run_mic_loop(audio, **hooks), 10))
    return got


class TestMicLoopHookShapes:
    def test_should_stop_false_string_does_not_end_session(self):
        audio = _Audio([LOUD] * 10 + [QUIET] * 30)
        got = _run_loop(audio, should_stop=lambda: "false")
        assert got

    def test_running_false_string_stops_and_flushes(self):
        audio = _Audio([LOUD] * 10 + [QUIET] * 30)
        calls = {"n": 0}

        def running():
            calls["n"] += 1
            return True if calls["n"] <= 40 else "false"

        got = _run_loop(audio, running=running)
        assert got

    def test_set_active_raising_does_not_kill_loop(self):
        audio = _Audio([LOUD] * 10 + [QUIET] * 30)

        def boom(value):
            raise RuntimeError("consumer fault")

        audio.set_mic_consumer_active = boom
        got = _run_loop(audio)
        assert got

    def test_clean_mic_junk_falls_back_to_original_chunk(self):
        audio = _Audio([LOUD] * 10 + [QUIET] * 30)
        audio.clean_mic_chunk = lambda chunk: 12345
        got = _run_loop(audio)
        assert got

    def test_pre_roll_is_bounded_to_one_second(self):
        audio = _Audio([LOUD] * 10 + [QUIET] * 30)
        huge = b"\x00" * 3000000
        got = _run_loop(
            audio, pre_roll=(lambda a, c: huge, lambda a: huge))
        assert got
        assert sum(len(piece) for piece in got) <= 32000 + 40 * 2048


class TestFillerHonesty:
    def test_begin_failure_does_not_enqueue_twice(self):
        class Manager:
            is_muted = False
            playback_paused = False
            is_playing = False

            def __init__(self):
                self.enqueued = 0

            def enqueue_playback(self, pcm):
                self.enqueued += 1
                return 2

            def begin_sentence(self, *args):
                raise RuntimeError("begin fault")

            def skip_current_sentence(self):
                pass

        manager = Manager()
        bridge = FillerBridge(
            manager, render=lambda phrase: b"\x01\x00" * 100,
            clock=lambda: 100.0)
        bridge.note_voice(at=90.0)
        first = asyncio.run(bridge.tick(now=100.0))
        second = asyncio.run(bridge.tick(now=100.0))
        assert first is not None
        assert second is None
        assert manager.enqueued == 1

    def test_huge_render_is_trimmed_and_even(self):
        seen = []

        class Manager:
            is_muted = False
            playback_paused = False
            is_playing = False

            def enqueue_playback(self, pcm):
                seen.append(pcm)
                return 2

            def begin_sentence(self, *args):
                pass

            def skip_current_sentence(self):
                pass

        bridge = FillerBridge(
            Manager(), render=lambda phrase: b"\x01" * 999999,
            clock=lambda: 100.0)
        bridge.note_voice(at=90.0)
        assert asyncio.run(bridge.tick(now=100.0)) is not None
        assert len(seen[0]) <= 192000
        assert len(seen[0]) % 2 == 0

    def test_gap_is_capped(self):
        bridge = FillerBridge(None, gap_s=1e9)
        assert bridge.status()["gap_s"] <= 10.0


class TestEstimatorShapes:
    def test_future_stamp_cannot_poison_floor(self):
        estimator = NoiseFloorEstimator()
        future = time.monotonic() + 100000.0
        for i in range(6):
            estimator.observe(100.0, now=future + i)
        assert estimator.sample_count() == 0
        for i in range(6):
            estimator.observe(100.0)
        assert estimator.noise_floor() == 100.0

    def test_absurd_rms_is_not_recorded(self):
        estimator = NoiseFloorEstimator()
        for i in range(6):
            estimator.observe(1e9, now=float(i))
        assert estimator.sample_count() == 0


class TestSuppressorHonesty:
    def test_missing_explicit_assets_are_not_available(self, tmp_path):
        rnnoise = RNNoiseSuppressor(
            str(tmp_path / "nope.so"), str(tmp_path / "nope.bin"))
        gtcrn = GTCRNSuppressor(str(tmp_path / "nope.onnx"))
        assert rnnoise.available is False
        assert gtcrn.available is False
        assert rnnoise.status()["available"] is False

    def test_existing_assets_are_available(self, tmp_path):
        lib = tmp_path / "lib.so"
        weights = tmp_path / "weights.bin"
        lib.write_bytes(b"x")
        weights.write_bytes(b"y")
        assert RNNoiseSuppressor(str(lib), str(weights)).available is True

    def test_chain_returns_the_neural_suppressor(self, tmp_path):
        lib = tmp_path / "lib.so"
        weights = tmp_path / "weights.bin"
        lib.write_bytes(b"x")
        weights.write_bytes(b"y")
        neural = RNNoiseSuppressor(str(lib), str(weights))
        chosen = chain_suppressors(SpectralGateBaseline(), neural)
        assert chosen is neural

    def test_spectral_gate_shapes(self):
        for frame, floor in [(0, 0.1), (-5, 0.1), ("x", 0.1),
                             (160, float("nan")), (160, 5.0),
                             (160, -1.0), (True, True)]:
            gate = SpectralGateBaseline(frame_samples=frame, floor=floor)
            out = gate.process(np.ones(320, dtype=np.float32))
            assert out.shape == (320,)
            assert np.all(np.isfinite(out))
            assert np.max(np.abs(out)) <= 1.0

    def test_spectral_gate_nan_does_not_poison_noise(self):
        gate = SpectralGateBaseline()
        gate.process(np.full(160, np.nan, dtype=np.float32))
        out = gate.process(np.full(160, 0.001, dtype=np.float32))
        assert np.all(np.isfinite(out))
        assert gate._noise == gate._noise

    def test_si_sdr_non_finite_is_none(self):
        assert si_sdr([1.0, 2.0], [float("nan"), 1.0]) is None
        assert si_sdr([float("inf"), 1.0], [1.0, 1.0]) is None
        assert si_sdr("junk", [1.0]) is None

    def test_bakeoff_nan_never_wins_and_duplicates_kept(self):
        class Fake:
            name = "fake-neural"

            def process(self, samples):
                return np.full(len(samples), np.nan, dtype=np.float32)

        harness = SpeechScoreHarness()
        result = harness.run_bakeoff(
            [{"clean": np.ones(10), "noisy": np.ones(10)}],
            [Fake(), Fake()])
        assert result["winner"] is None
        assert len(result["results"]) == 2


class _Mic(AudioDevicesMicMixin):
    pass


def _mic(maxsize=4):
    mic = _Mic.__new__(_Mic)
    mic.mic_queue = queue.Queue(maxsize=maxsize)
    mic.sample_rate_in = 16000
    mic.chunk_size = 1024
    mic._mic_ring_buffer = [np.zeros(4) for _ in range(5)]
    mic.mic_drop_count = 0
    mic.is_muted = False
    mic.mic_gain = 1.0
    mic.mic_level = 0.0
    mic.spectrum_bands = [0.0] * 16
    mic._rms_window = __import__("collections").deque()
    mic._mic_callback_errors = 0
    return mic


class TestMicQueueHelpers:
    def test_consumer_false_string_is_inactive(self):
        mic = _mic()
        mic._mic_consumer_active = True
        mic.set_mic_consumer_active("false")
        assert mic._mic_consumer_active is False

    def test_prepend_rejects_junk_and_bounds_chunks(self):
        mic = _mic()
        assert mic.prepend_mic_chunks([5, "ab", None]) == 0
        assert mic.prepend_mic_chunks("ab") == 0
        assert mic.prepend_mic_chunks([b"\x00" * 2000000]) == 1
        assert len(mic.mic_queue.queue[0]) <= 1000000

    def test_prepend_into_unbounded_queue(self):
        mic = _mic(maxsize=0)
        assert mic.prepend_mic_chunks([b"xx", b"yy"]) == 2
        assert list(mic.mic_queue.queue) == [b"xx", b"yy"]

    def test_recent_audio_shapes(self):
        mic = _mic()
        assert mic.get_recent_mic_audio(0) == []
        assert mic.get_recent_mic_audio(-1) == []
        assert mic.get_recent_mic_audio(float("nan")) == []
        assert mic.get_recent_mic_audio(float("inf")) == []
        assert mic.get_recent_mic_audio("x") == []
        assert mic.get_recent_mic_audio(True) == []
        assert len(mic.get_recent_mic_audio(2.0)) == 5


class TestMicCallbackShapes:
    def test_one_dimensional_frame_is_queued(self):
        mic = _mic()
        mic._mic_consumer_active = True
        mic._mic_callback_impl(
            np.full(1024, 1000, dtype=np.int16), 1024, None, None)
        assert mic.mic_queue.qsize() == 1

    def test_nan_frame_level_is_zero_not_full(self):
        mic = _mic()
        mic._mic_consumer_active = True
        mic.mic_gain = 2.0
        mic._mic_callback_impl(
            np.full((1024, 1), np.nan, dtype=np.float32), 1024, None, None)
        assert mic.mic_level == 0.0
        assert all(band == band for band in mic.spectrum_bands)

    def test_muted_false_string_still_queues(self):
        mic = _mic()
        mic._mic_consumer_active = True
        mic.is_muted = "false"
        mic._mic_callback_impl(
            np.full((1024, 1), 1000, dtype=np.int16), 1024, None, None)
        assert mic.mic_queue.qsize() == 1

    def test_consumer_false_string_does_not_queue(self):
        mic = _mic()
        mic._mic_consumer_active = "false"
        mic._mic_callback_impl(
            np.full((1024, 1), 1000, dtype=np.int16), 1024, None, None)
        assert mic.mic_queue.qsize() == 0


class TestUtteranceGateShapes:
    def test_max_chunk_rms_odd_length_still_hears_loud(self):
        assert LocalLiveSessionMicMixin._max_chunk_rms(LOUD + b"\x00") == 20000.0
        assert LocalLiveSessionMicMixin._max_chunk_rms([1, 2]) == 0.0
        assert LocalLiveSessionMicMixin._max_chunk_rms("loud") == 0.0

    def test_listen_timeout_stamp_shapes(self, monkeypatch):
        from core.voice import local_client_mic

        monkeypatch.setattr(
            local_client_mic.config, "listen_timeout_s", 5.0,
            raising=False)
        session = LocalLiveSessionMicMixin.__new__(LocalLiveSessionMicMixin)
        session._speaking = "false"
        session._turn_tasks = set()
        session._last_utterance_at = "junk"
        session._last_brain_activity = float("nan")
        session._last_stt_activity = float("inf")
        assert session._listen_timed_out() is True
        session._last_stt_activity = time.monotonic() + 100000.0
        assert session._listen_timed_out() is False
