import asyncio
import math
import queue
import struct
import threading
import time

import numpy as np
import pytest

from core.config import config
from core.voice import local_client_vad as lv
from core.voice.live_filler import FillerBridge
from core.voice.local_client_render import _is_probable_hallucination
from core.voice.mic_loop import run_mic_loop
from core.voice.smartturn import (
    EndOfTurnDetector,
    HeuristicTurnDetector,
    SmartTurnDetector,
    find_smartturn_weights,
    prepare_turn_audio,
)
from core.voice.vad import EnergyVAD, SileroVAD, find_silero_weights
from core.voice.wake_word import WakeWordDetector


@pytest.fixture
def voice_config():
    names = ["vad_rms_threshold", "barge_in_factor",
             "barge_in_guard_ms", "barge_in_sustain_ms"]
    old = {name: getattr(config, name) for name in names}
    config.vad_rms_threshold = 400
    config.barge_in_factor = 1.6
    config.barge_in_guard_ms = 250
    config.barge_in_sustain_ms = 150
    yield
    for name, value in old.items():
        setattr(config, name, value)


def _chunk(rms, seconds=0.1):
    n = int(16000 * seconds)
    return struct.pack("<%dh" % n, *([rms] * n))


class _Mic:
    def __init__(self, chunks):
        self.mic_queue = queue.Queue()
        for chunk in chunks:
            self.mic_queue.put(chunk)
        self.active_calls = []

    def set_mic_consumer_active(self, value):
        self.active_calls.append(value)


def _drive(chunks, speaking=None, should_stop=None, running=None):
    am = _Mic(chunks)
    state = {"speaking": False, "utterances": [], "interrupts": 0}
    script = list(speaking or [])

    def is_speaking():
        if script:
            state["speaking"] = script.pop(0)
        return state["speaking"]

    async def collect(pcm, trailing_silence_s=0.0):
        state["utterances"].append(pcm)

    def interrupt():
        state["interrupts"] += 1
        state["speaking"] = False

    async def run():
        await asyncio.wait_for(run_mic_loop(
            am,
            running=running or (lambda: not am.mic_queue.empty()),
            is_speaking=is_speaking,
            set_speaking=lambda v: state.__setitem__("speaking", bool(v)),
            interrupt_playback=interrupt,
            on_utterance=collect,
            should_stop=should_stop), timeout=10)

    asyncio.run(run())
    state["active_calls"] = am.active_calls
    return state


def test_mic_consumer_active_cleared_on_exit(voice_config):
    state = _drive([_chunk(1000, 0.5), _chunk(0, 1.0)])
    assert state["active_calls"] == [True, False]
    assert len(state["utterances"]) == 1


def test_hook_failure_flushes_and_clears_consumer(voice_config):
    def boom():
        raise RuntimeError("hook dead")

    state = _drive([_chunk(1000, 0.5)], should_stop=boom)
    assert state["active_calls"] == [True, False]
    assert state["utterances"] == []


def test_queue_failure_ends_loop_honestly(voice_config):
    am = _Mic([])

    class DeadQueue:
        def get_nowait(self):
            raise RuntimeError("queue dead")

        def empty(self):
            return False

    am.mic_queue = DeadQueue()
    state = {"utterances": []}

    async def collect(pcm, trailing_silence_s=0.0):
        state["utterances"].append(pcm)

    async def run():
        await asyncio.wait_for(run_mic_loop(
            am, running=lambda: True, is_speaking=lambda: False,
            set_speaking=lambda v: None,
            interrupt_playback=lambda: None,
            on_utterance=collect), timeout=5)

    asyncio.run(run())
    assert am.active_calls == [True, False]


def test_huge_chunk_dispatches_at_utterance_cap(voice_config):
    state = _drive([_chunk(1000, 65.0)])
    sizes = [len(u) // 32000 for u in state["utterances"]]
    assert sizes == [30, 30, 5]


def test_tiny_chunk_flood_dispatches_whole(voice_config):
    tiny = struct.pack("<h", 1000)
    state = _drive([tiny] * 16000 + [_chunk(0, 1.0)])
    assert len(state["utterances"]) == 1
    assert len(state["utterances"][0]) == 32000 + 32000


def test_barge_in_survives_word_dips(voice_config):
    chunks = []
    for i in range(20):
        chunks.append(_chunk(100 if i % 3 == 2 else 2000, 0.05))
    chunks += [_chunk(2000, 0.5), _chunk(0, 1.0)]
    state = _drive(chunks, speaking=[True] * 5)
    assert state["interrupts"] == 1
    assert len(state["utterances"]) == 1


def test_barge_in_spikes_still_fizzle(voice_config):
    chunks = [_chunk(2000, 0.05), _chunk(0, 0.05)] * 10
    state = _drive(chunks, speaking=[True] * 20)
    assert state["interrupts"] == 0
    assert state["utterances"] == []


def test_guard_straddling_chunk_seeds_remainder(voice_config):
    chunks = [_chunk(0, 0.1), _chunk(1000, 0.5), _chunk(0, 1.0)]
    state = _drive(chunks, speaking=[True, False, False])
    assert len(state["utterances"]) == 1
    assert len(state["utterances"][0]) == 8000 + 32000


def test_estimator_floor_expires_with_window(voice_config):
    est = lv.NoiseFloorEstimator()
    for i in range(20):
        est.observe(300.0, now=1000.0 + i * 0.1)
    assert est.noise_floor(now=1002.0) == 300.0
    assert est.noise_floor(now=2000.0) is None
    assert est.effective_threshold(now=2000.0) == 400.0
    est2 = lv.NoiseFloorEstimator()
    for i in range(6):
        est2.observe(300.0, in_utterance="false", now=1000.0 + i)
    assert est2.sample_count() == 6


class _FillerAM:
    is_muted = False
    playback_paused = False
    is_playing = False

    def __init__(self, blocks=1):
        self.blocks = blocks
        self.enqueued = 0

    def enqueue_playback(self, pcm):
        self.enqueued += 1
        return self.blocks

    def begin_sentence(self, *args):
        pass


def test_filler_never_talks_over_fresh_user_speech():
    bridge = FillerBridge(_FillerAM(),
                          render=lambda t: b"\x01\x00" * 100,
                          clock=lambda: 0.0)
    bridge.arm_tools(at=100.0)
    bridge.note_voice(at=100.55)
    assert bridge.due(now=100.7) is False
    assert bridge.due(now=101.2) is True


def test_filler_flag_truthiness_and_zero_block_retry():
    am = _FillerAM(blocks=0)
    am.is_muted = "false"
    bridge = FillerBridge(am, render=lambda t: b"\x01\x00" * 100,
                          clock=lambda: 0.0)
    bridge.note_voice(at=100.0)
    assert bridge.due(now=101.0) is True
    assert asyncio.run(bridge.tick(now=101.0)) is None
    assert bridge.due(now=101.1) is True
    am.blocks = 1
    assert asyncio.run(bridge.tick(now=101.1)) is not None
    assert bridge.status()["fired_this_turn"] is not None


def test_smartturn_hold_overridden_by_long_silence():
    detector = EndOfTurnDetector.__new__(EndOfTurnDetector)
    detector._prefer_heuristic = False
    detector._heur = HeuristicTurnDetector()
    detector.backend = "smartturn-onnx"

    class FakeSmart:
        available = True
        weights_path = None

        def predict(self, pcm_bytes, **kwargs):
            return {"decision": "hold", "probability": 0.1,
                    "backend": "smartturn-onnx", "reason": "x",
                    "features": {}}

        def status(self):
            return {}

    detector._smart = FakeSmart()
    verdict = detector.decide(b"\x00\x00", trailing_silence_s=30.0)
    assert verdict["decision"] == "endpoint"
    verdict = detector.decide(b"\x00\x00", trailing_silence_s=1.0)
    assert verdict["decision"] == "hold"


def test_smartturn_transient_failure_does_not_kill_session():
    detector = SmartTurnDetector.__new__(SmartTurnDetector)
    detector.weights_path = None
    detector._error = None
    detector._audio_input = "input"
    detector._run_failures = 0

    class Session:
        def __init__(self):
            self.calls = 0

        def run(self, _outputs, feeds):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("transient")
            if self.calls == 2:
                return [np.array([], dtype=np.float32)]
            return [np.array([[0.9]], dtype=np.float32)]

    detector._session = Session()
    assert detector.predict(b"\x00\x00" * 100)["decision"] == "unknown"
    assert detector.available
    assert detector.predict(b"\x00\x00" * 100)["decision"] == "unknown"
    assert detector.available
    assert detector.predict(b"\x00\x00" * 100)["decision"] == "endpoint"


def test_prepare_turn_audio_bounds_and_weights_shapes():
    audio = prepare_turn_audio(b"\x01\x00" * 16000 * 60)
    assert audio.shape == (128000,)
    assert find_smartturn_weights(123) is None
    assert find_silero_weights(123) is None
    assert find_smartturn_weights("") is None


def test_energy_vad_frame_shapes():
    vad = EnergyVAD(rms_threshold=400)
    for frame in (123, True, "hello", None, b"\x01\x00",
                  np.zeros((10, 10), dtype=np.int16),
                  np.array([True, True])):
        assert vad.probability(frame) == 0.0
        assert vad.is_speech(frame) is False
    assert vad.is_speech(np.full(160, 1000, dtype=np.int16)) is True


def test_silero_transient_failure_does_not_kill_session():
    detector = SileroVAD.__new__(SileroVAD)
    detector.threshold = 0.5
    detector.weights_path = None
    detector._error = None
    detector._run_failures = 0
    detector._h = np.zeros((2, 1, 64), dtype=np.float32)
    detector._c = np.zeros((2, 1, 64), dtype=np.float32)

    class Session:
        def __init__(self):
            self.calls = 0

        def run(self, _outputs, feeds):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("transient")
            return [np.array([[0.9]], dtype=np.float32),
                    np.ones((2, 1, 64), dtype=np.float32),
                    np.ones((2, 1, 64), dtype=np.float32)]

    detector._session = Session()
    frame = np.zeros(512, dtype=np.float32)
    assert detector.probability(frame) is None
    assert detector.available
    assert detector.probability(frame) == pytest.approx(0.9)
    assert detector.probability(123) is None
    assert detector.available


def test_wake_post_wake_bytes_chunks_and_trigger_cooldown():
    detector = WakeWordDetector(["hey vyuk"])
    marker = b"\x01\x00" * 100
    detector._post_wake_marker = marker
    detector._post_wake_at = time.monotonic()

    class WAM:
        def get_recent_mic_audio(self, seconds=2.5):
            return [marker, b"\x02\x00" * 50, "junk",
                    np.ones(4, dtype=np.int16)]

    detector._audio_manager = WAM()
    out = detector.take_post_wake_pcm()
    assert out[0] == b"\x02\x00" * 50
    assert out[1] == np.ones(4, dtype=np.int16).tobytes()
    fired = []
    detector.on_wake = lambda: fired.append(1)
    detector.enabled = True
    assert detector.trigger_now() is True
    assert detector.trigger_now() is False
    assert fired == [1]


def test_hallucination_shapes_never_raise(voice_config):
    assert _is_probable_hallucination("thank you", float("nan")) is False
    assert _is_probable_hallucination("thank you", float("inf")) is False
    assert _is_probable_hallucination(123, 0) is False
    assert _is_probable_hallucination(None, 0) is False
    assert _is_probable_hallucination("thank you", "loud") is False
    assert _is_probable_hallucination("thank you", 100) is True
    assert _is_probable_hallucination("stop", 0) is False
