import asyncio
import math
import queue
import struct

import numpy as np
import pytest

from core.brain.task_correction import classify_utterance
from core.config import config
from core.desktop.turn_taking import TurnPredictor
from core.voice import local_client_vad as lv
from core.voice.live_filler import FillerBridge
from core.voice.mic_loop import run_mic_loop
from core.voice.smartturn import (
    EndOfTurnDetector,
    HeuristicTurnDetector,
    evaluate_turn_detector,
)
from core.voice.vad import EnergyVAD, SileroVAD
from core.voice.wake_word import (
    WakeWordDetector,
    _match_from_result,
    _resample_int16,
)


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
    def __init__(self, chunks, clean=None):
        self.mic_queue = queue.Queue()
        for chunk in chunks:
            self.mic_queue.put(chunk)
        if clean is not None:
            self.clean_mic_chunk = clean


def _drive(chunks, speaking=None, on_utterance=None, interrupt=None,
           clean=None, set_speaking=None):
    am = _Mic(chunks, clean=clean)
    state = {"speaking": False, "utterances": [], "interrupts": 0}
    script = list(speaking or [])

    def is_speaking():
        if script:
            state["speaking"] = script.pop(0)
        return state["speaking"]

    async def collect(pcm, trailing_silence_s=0.0):
        state["utterances"].append(pcm)

    def default_interrupt():
        state["interrupts"] += 1

    def default_set(value):
        state["speaking"] = bool(value)

    async def run():
        await asyncio.wait_for(run_mic_loop(
            am,
            running=lambda: not am.mic_queue.empty(),
            is_speaking=is_speaking,
            set_speaking=set_speaking or default_set,
            interrupt_playback=interrupt or default_interrupt,
            on_utterance=on_utterance or collect), timeout=10)

    asyncio.run(run())
    return state


def test_silero_probability_reads_model_output_and_survives_bad_frames():
    detector = SileroVAD.__new__(SileroVAD)
    detector.threshold = 0.5
    detector.weights_path = None
    detector._error = None
    detector._h = np.zeros((2, 1, 64), dtype=np.float32)
    detector._c = np.zeros((2, 1, 64), dtype=np.float32)

    class Session:
        def run(self, _outputs, feeds):
            return [np.array([[0.9]], dtype=np.float32),
                    np.ones((2, 1, 64), dtype=np.float32),
                    np.ones((2, 1, 64), dtype=np.float32)]

    detector._session = Session()
    assert detector.probability(np.zeros(512, dtype=np.float32)) == pytest.approx(0.9)
    assert detector.available
    assert detector.probability(np.array([np.nan], dtype=np.float32)) is None
    assert detector.available
    assert detector.probability(np.array([1 + 2j])) is None
    assert detector.available
    assert detector.is_speech(np.zeros(512, dtype=np.float32)) is True


def test_energy_vad_huge_frame_stays_finite_and_consistent():
    vad = EnergyVAD(rms_threshold=400)
    frame = np.array([1e308, -1e308])
    assert math.isfinite(vad.rms(frame))
    assert vad.is_speech(frame) is True
    assert vad.probability(frame) == 1.0


def test_stop_word_polite_and_addressed_forms():
    for text in ["please stop", "vyuk, stop", "hey vyuk, stop",
                 "ok stop", "okay, cancel that", "no stop",
                 "no, stop", "please cancel that", "stop please"]:
        assert classify_utterance(text) == "stop", text
    for text in ["don't stop", "please don't stop", "stopwatch",
                 "please open chrome", "no, open it in Word, not Notepad"]:
        assert classify_utterance(text) != "stop", text


def test_mic_loop_dispatch_failure_does_not_kill_later_speech(voice_config):
    calls = []

    async def flaky(pcm, trailing_silence_s=0.0):
        calls.append(len(pcm))
        if len(calls) == 1:
            raise RuntimeError("dispatch boom")

    chunks = ([_chunk(1000)] * 5 + [_chunk(0)] * 9
              + [_chunk(1000)] * 5 + [_chunk(0)] * 9)
    _drive(chunks, on_utterance=flaky)
    assert len(calls) == 2


def test_mic_loop_clean_and_interrupt_failures_do_not_kill_loop(voice_config):
    def bad_clean(chunk):
        raise RuntimeError("clean boom")

    state = _drive([_chunk(1000)] * 5 + [_chunk(0)] * 9, clean=bad_clean)
    assert len(state["utterances"]) == 1

    def bad_interrupt():
        raise RuntimeError("interrupt boom")

    chunks = [_chunk(2000)] * 3 + [_chunk(1000)] * 5 + [_chunk(0)] * 9
    speaking = [True] * 2 + [False] * 15
    state = _drive(chunks, speaking=speaking, interrupt=bad_interrupt)
    assert len(state["utterances"]) == 1


def test_mic_loop_open_utterance_not_merged_across_playback(voice_config):
    chunks = ([_chunk(1000)] * 5 + [_chunk(100)] * 5
              + [_chunk(0)] * 3 + [_chunk(1000)] * 5
              + [_chunk(0)] * 9)
    speaking = [False] * 5 + [True] * 5 + [False] * 12
    state = _drive(chunks, speaking=speaking)
    assert len(state["utterances"]) == 2
    assert state["utterances"][0] == _chunk(1000) * 5


def test_mic_loop_total_duration_caps_pause_heavy_utterance(voice_config):
    chunks = []
    for _ in range(60):
        chunks += [_chunk(1000)] + [_chunk(0)] * 7
    state = _drive(chunks)
    assert len(state["utterances"]) >= 2
    max_bytes = int(lv.MAX_UTTERANCE_S * 16000 * 2) + len(_chunk(0)) * 8
    assert all(len(pcm) <= max_bytes for pcm in state["utterances"])


class _FillerAudio:
    def __init__(self, blocks=1):
        self.is_muted = False
        self.playback_paused = False
        self.is_playing = False
        self.blocks = blocks
        self.enqueued = []

    def enqueue_playback(self, pcm):
        self.enqueued.append(pcm)
        return self.blocks

    def begin_sentence(self, *args):
        pass

    def skip_current_sentence(self):
        pass


def test_filler_bad_stamps_never_crash_due():
    bridge = FillerBridge(_FillerAudio(), render=lambda phrase: b"\x00\x00",
                          clock=lambda: 100.0)
    bridge.arm_tools(at="banana")
    assert bridge.due(200.0) is False
    bridge.note_model_audio(at=float("nan"))
    bridge.note_voice(at=0.0)
    assert bridge.due(200.0) is False
    bridge.reset()
    bridge.arm_tools(at=float("inf"))
    assert bridge.due(200.0) is False


def test_filler_claims_spoken_only_when_blocks_queued():
    audio = _FillerAudio(blocks=0)
    bridge = FillerBridge(audio, render=lambda phrase: b"\x00\x00" * 10,
                          clock=lambda: 100.0)
    bridge.note_voice(at=0.0)
    assert asyncio.run(bridge.tick(10.0)) is None
    assert bridge.status()["fired_this_turn"] is None


def test_filler_voice_during_render_does_not_burn_the_wait():
    audio = _FillerAudio()
    bridge = FillerBridge(audio, render=lambda phrase: b"\x00\x00" * 10,
                          clock=lambda: 100.0)
    bridge.note_voice(at=0.0)

    def slow_render(phrase):
        import time
        time.sleep(0.05)
        return b"\x00\x00" * 10

    bridge._render_cached = slow_render

    async def scenario():
        task = asyncio.create_task(bridge.tick(10.0))
        await asyncio.sleep(0.01)
        bridge.note_voice(at=10.0)
        assert await task is None
        return await bridge.tick(11.0)

    assert asyncio.run(scenario()) is not None
    assert len(audio.enqueued) == 1


def test_filler_unavailable_renderer_reprobes_after_download_window():
    audio = _FillerAudio()
    renders = {"count": 0}

    def render(phrase):
        renders["count"] += 1
        if renders["count"] == 1:
            return None
        return b"\x00\x00" * 10

    now = {"value": 0.0}
    bridge = FillerBridge(audio, render=render,
                          clock=lambda: now["value"])
    bridge.note_voice(at=0.0)
    assert asyncio.run(bridge.tick(10.0)) is None
    assert bridge.status()["available"] is False
    bridge.reset()
    now["value"] = 1000.0
    bridge.note_voice(at=1000.0)
    assert asyncio.run(bridge.tick(1001.0)) is not None


def test_wake_enabled_truthiness_and_trigger_now_disabled():
    detector = WakeWordDetector(["hey vyuk"])
    detector.enabled = "false"
    assert detector.enabled is False
    fired = []
    detector.on_wake = lambda: fired.append(1)
    detector.trigger_now()
    assert fired == []
    detector.enabled = True
    detector.trigger_now()
    assert fired == [1]


def test_wake_post_wake_shapes_and_stale_age():
    detector = WakeWordDetector(["hey vyuk"])
    marker = np.zeros(4, dtype=np.int16)
    later = np.ones(4, dtype=np.int16)

    class Audio:
        def get_recent_mic_audio(self, seconds=2.5):
            return [marker, later]

    detector._audio_manager = Audio()
    detector._post_wake_marker = marker
    detector._post_wake_at = 0.0
    assert detector.take_post_wake_pcm(max_age_s=float("nan")) == []
    detector._post_wake_marker = marker
    detector._post_wake_at = 0.0
    assert detector.take_post_wake_pcm(max_chunks="banana") == []
    detector._post_wake_marker = marker
    import time
    detector._post_wake_at = time.monotonic() + 100.0
    assert detector.take_post_wake_pcm() == []


def test_wake_result_and_word_list_shapes():
    assert _match_from_result(["hey vyuk"], ["hey vyuk"]) is None
    assert _match_from_result({"text": 123}, ["hey vyuk"]) is None
    assert _match_from_result({"text": "hey vyuk"}, ["hey vyuk"]) == "hey vyuk"
    detector = WakeWordDetector("hey vyuk")
    assert detector.wake_words == ["hey vyuk"]
    samples = np.zeros(160, dtype=np.int16)
    assert _resample_int16(samples, 0, 16000).size == 0
    assert _resample_int16(samples, -16000, 16000).size == 0
    assert _resample_int16(samples, 1, 16000).size <= 160 * 4


class _FakeTurnBackend:
    backend = "fake"

    def __init__(self, result):
        self.result = result

    def decide(self, pcm, trailing_silence_s, transcript):
        return self.result

    def reset(self):
        pass


def test_turn_predictor_threshold_and_result_shapes():
    predictor = TurnPredictor(
        backend=_FakeTurnBackend(
            {"decision": "endpoint", "probability": 0.1,
             "backend": "fake", "reason": "x"}),
        threshold=0.9)
    out = predictor.predict(b"\x00\x00" * 1600, vad_state="ended",
                            trailing_silence_s=1.0, timestamp=10.0)
    assert out["completed"] is False
    assert out["state"] != "turn_complete"

    predictor = TurnPredictor(backend=_FakeTurnBackend("banana"))
    out = predictor.predict(b"\x00\x00" * 1600, vad_state="ended",
                            trailing_silence_s=1.0, timestamp=10.0)
    assert out["ok"] is False
    assert predictor.state == "listening"

    with pytest.raises(ValueError):
        TurnPredictor(backend=_FakeTurnBackend({}), max_turn_s=float("inf"))
    with pytest.raises(ValueError):
        TurnPredictor(backend=_FakeTurnBackend({}),
                      min_silence_s=float("inf"))
    predictor = TurnPredictor(backend=_FakeTurnBackend(
        {"decision": "hold", "probability": float("nan"),
         "backend": "fake", "reason": "x"}))
    out = predictor.predict(b"\x00\x00" * 1600, vad_state="speaking",
                            timestamp=float("inf"))
    assert out["ok"] is False
    out = predictor.predict(b"\x00\x00" * 1600, vad_state="speaking",
                            timestamp=10.0)
    assert out["probability"] is None


def test_smartturn_prefer_evaluate_and_hold_bound():
    detector = EndOfTurnDetector(prefer="heuristic")
    assert detector.backend == "heuristic-end-of-turn"
    out = evaluate_turn_detector(
        HeuristicTurnDetector(),
        ["banana", {"expected": "endpoint", "trailing_silence_s": 2.0},
         {"expected": "hold", "trailing_silence_s": "banana"}])
    assert out["cases"] == 2
    assert out["ignored"] == 1
    verdict = HeuristicTurnDetector().decide(
        trailing_silence_s=30.0, transcript="open chrome and")
    assert verdict["decision"] == "endpoint"


def test_smartturn_bad_audio_does_not_kill_neural_session():
    from core.voice.smartturn import SmartTurnDetector
    detector = SmartTurnDetector.__new__(SmartTurnDetector)
    detector.weights_path = None
    detector._error = None
    detector._audio_input = "input"

    class Session:
        def run(self, _outputs, feeds):
            return [np.array([[0.9]], dtype=np.float32)]

    detector._session = Session()
    assert detector.predict(None)["decision"] == "unknown"
    assert detector.available
    assert detector.predict(b"\x00\x00" * 1600)["decision"] == "endpoint"


def test_voice_config_bounds_and_estimator_cap(voice_config):
    config.vad_rms_threshold = 10 ** 9
    assert lv._vad_threshold() == 400.0
    config.vad_rms_threshold = 400
    config.barge_in_factor = 10 ** 9
    assert lv._barge_in_threshold() == 4000.0
    config.barge_in_guard_ms = 3600000
    assert lv._barge_in_guard_s() == 10.0
    config.barge_in_sustain_ms = 3600000
    assert lv._barge_in_sustain_s() == 10.0
    estimator = lv.NoiseFloorEstimator(window_s=10 ** 9,
                                       multiplier=10 ** 9,
                                       cap_factor=10 ** 9)
    assert estimator.window_s <= 60.0
    assert estimator.multiplier <= 20.0
    assert estimator.cap_factor <= 20.0
    for i in range(10000):
        estimator.observe(100.0, now=1000.0 - i * 0.001)
    assert estimator.sample_count() <= 5000
    fresh = lv.NoiseFloorEstimator()
    fresh.observe(True, now=1.0)
    assert fresh.sample_count() == 0


def test_playback_pause_truthiness():
    from core.voice.audio_streams_playback import AudioStreamsPlaybackMixin
    player = AudioStreamsPlaybackMixin.__new__(AudioStreamsPlaybackMixin)
    player.playback_paused = False
    player.speaker_level = 0.5
    player.set_playback_paused("false")
    assert player.playback_paused is False
    player.set_playback_paused(True)
    assert player.playback_paused is True
    assert player.speaker_level == 0.0
