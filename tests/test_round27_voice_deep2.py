import asyncio
import collections
import math
import queue
import struct
import threading

import numpy as np
import pytest

from core.aec import (
    NLMSEchoCanceller,
    RenderReferenceAEC,
    SelfInterruptionMeter,
    estimate_delay_samples,
    frame_10ms,
    reframe,
    resample_linear,
)
from core.config import config
from core.voice import local_client_vad as lv
from core.voice.audio import sane_mic_gain
from core.voice.audio_streams_playback import AudioStreamsPlaybackMixin
from core.voice.mic_loop import chunk_rms, run_mic_loop
from core.voice.smartturn import (
    EndOfTurnDetector,
    HeuristicTurnDetector,
    prepare_turn_audio,
)
from core.voice.vad import EnergyVAD, SileroVAD, VoiceActivityDetector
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


def test_config_infinity_never_deafens_or_blocks_barge_in(voice_config):
    config.vad_rms_threshold = float("inf")
    assert lv._vad_threshold() == 400.0
    config.vad_rms_threshold = True
    assert lv._vad_threshold() == 400.0
    config.vad_rms_threshold = 400
    config.barge_in_factor = float("inf")
    assert lv._barge_in_threshold() == 400.0
    config.barge_in_guard_ms = float("inf")
    assert lv._barge_in_guard_s() == 0.25
    config.barge_in_sustain_ms = float("inf")
    assert lv._barge_in_sustain_s() == 0.15


def test_noise_floor_rejects_infinite_samples_and_shapes(voice_config):
    est = lv.NoiseFloorEstimator(window_s=float("nan"),
                                 multiplier=float("inf"),
                                 cap_factor=-1)
    assert est.window_s == lv.VAD_NOISE_WINDOW_S
    assert est.multiplier == lv.VAD_NOISE_MULTIPLIER
    assert est.cap_factor == lv.VAD_NOISE_CAP_FACTOR
    for _ in range(6):
        est.observe(float("inf"))
        est.observe(100.0, now=float("nan"))
    assert est.sample_count() == 0
    for i in range(6):
        est.observe(100.0, now=float(i))
    assert est.noise_floor() == 100.0
    assert math.isfinite(est.effective_threshold())


def test_energy_vad_threshold_and_probability_are_sane(voice_config):
    silence = np.zeros(160, dtype=np.float32)
    for bad in (0, -5, float("nan"), float("inf"), True, "abc"):
        vad = EnergyVAD(bad)
        assert vad.rms_threshold == 400.0
        assert vad.is_speech(silence) is False
        assert vad.probability(silence) == 0.0
    vad = EnergyVAD(400)
    assert vad.probability(np.full(160, np.nan, dtype=np.float32)) == 0.0
    assert vad.is_speech(np.full(160, np.inf, dtype=np.float32)) is False


def test_silero_threshold_sane_and_backend_follows_is_speech():
    for bad in (0, -1, 2, float("nan"), True, "x"):
        assert SileroVAD(threshold=bad).threshold == 0.5
    detector = VoiceActivityDetector()
    detector._silero._session = object()
    detector._silero.probability = lambda frame: None
    assert detector.is_speech(np.zeros(160, dtype=np.float32)) is False
    assert detector.backend == "energy"


def test_smartturn_silence_shapes_hold_not_endpoint():
    detector = HeuristicTurnDetector()
    for bad in (float("nan"), float("inf"), -1, "x", None, True):
        verdict = detector.decide(trailing_silence_s=bad,
                                  transcript="hello")
        assert verdict["decision"] == "hold"
        assert verdict["features"]["trailing_silence_s"] == 0.0
    verdict = detector.decide(trailing_silence_s=2.0, transcript=123)
    assert verdict["features"]["word_count"] == 0
    with pytest.raises(ValueError):
        prepare_turn_audio(b"\x00\x00", sample_rate=16000.9)
    with pytest.raises(ValueError):
        prepare_turn_audio(b"\x00\x00", sample_rate=True)
    facade = EndOfTurnDetector()
    assert facade.decide(b"\x00\x00",
                         trailing_silence_s=float("nan"))["decision"] == "hold"


def test_wake_sensitivity_shapes():
    detector = WakeWordDetector.__new__(WakeWordDetector)
    for bad in (float("inf"), float("nan"), True, "2", 0, -1, None):
        WakeWordDetector.set_sensitivity(detector, bad)
        assert detector.sensitivity == 1.0
        assert detector.sr_energy_threshold == 300.0
    WakeWordDetector.set_sensitivity(detector, 100)
    assert detector.sensitivity == 4.0
    WakeWordDetector.set_sensitivity(detector, 0.01)
    assert detector.sensitivity == 0.25


def test_mic_gain_sane_bounds():
    assert sane_mic_gain(float("inf")) == 1.0
    assert sane_mic_gain(float("nan")) == 1.0
    assert sane_mic_gain(True) == 1.0
    assert sane_mic_gain("2") == 1.0
    assert sane_mic_gain(-2) == 0.0
    assert sane_mic_gain(0) == 0.0
    assert sane_mic_gain(100) == 4.0


def _run_loop(chunks):
    class Manager:
        def __init__(self):
            self.mic_queue = queue.Queue()
            for chunk in chunks:
                self.mic_queue.put(chunk)

    manager = Manager()
    got = []

    async def on_utterance(pcm, trailing_silence_s=0.0):
        got.append((pcm, trailing_silence_s))

    asyncio.run(run_mic_loop(
        manager,
        running=lambda: not manager.mic_queue.empty(),
        is_speaking=lambda: False,
        set_speaking=lambda value: None,
        interrupt_playback=lambda: None,
        on_utterance=on_utterance))
    return got


def test_endpoint_pcm_carries_the_trailing_silence_it_reports(voice_config):
    speech = (np.ones(1600, dtype=np.int16) * 5000).tobytes()
    silence = np.zeros(1600, dtype=np.int16).tobytes()
    got = _run_loop([speech] * 4 + [silence] * 9)
    assert len(got) == 1
    pcm, trailing = got[0]
    assert trailing >= 0.8
    assert len(pcm) >= 4 * 3200 + int(0.8 * 16000) * 2 - 3200
    assert pcm.endswith(silence)


def test_mic_loop_odd_and_garbage_chunks_do_not_misalign(voice_config):
    speech = (np.ones(1600, dtype=np.int16) * 5000).tobytes() + b"x"
    silence = np.zeros(1600, dtype=np.int16).tobytes()
    got = _run_loop([123, None, speech] * 1 + [speech] * 3
                    + [silence] * 9)
    assert len(got) == 1
    assert len(got[0][0]) % 2 == 0
    assert chunk_rms("abc") == 0.0
    assert chunk_rms(b"\x01") == 0.0


class _Playback(AudioStreamsPlaybackMixin):
    def __init__(self):
        self.playback_queue = queue.Queue(maxsize=10)
        self._interrupt_event = threading.Event()
        self.playback_paused = False
        self._sentence_fifo = collections.deque()
        self.playback_bands = [0.0] * 4
        self.speaker_level = 0.0
        self.is_playing = False
        self.chunk_size = 8
        self._aec = None

    def _spectrum_bands_from_mono(self, mono):
        return [0.0] * 4


def test_playback_block_tail_survives_smaller_callback_frames():
    player = _Playback()
    assert player.enqueue_playback(
        np.arange(8, dtype=np.int16).tobytes()) == 1
    out = np.zeros((4, 1), dtype=np.int16)
    player._playback_callback(out, 4, None, None)
    assert out.ravel().tolist() == [0, 1, 2, 3]
    player._playback_callback(out, 4, None, None)
    assert out.ravel().tolist() == [4, 5, 6, 7]


def test_interrupt_clears_pause_and_remainder():
    player = _Playback()
    player.enqueue_playback(np.arange(8, dtype=np.int16).tobytes())
    out = np.zeros((4, 1), dtype=np.int16)
    player._playback_callback(out, 4, None, None)
    player.set_playback_paused(True)
    player.interrupt_playback()
    assert player.playback_paused is False
    assert player._playback_remainder is None
    player._playback_callback(out, 4, None, None)
    assert out.ravel().tolist() == [0, 0, 0, 0]


def test_playback_shapes_refuse_without_crashing():
    player = _Playback()
    for bad in (None, "abc", 123, [1, 2], b""):
        assert player.enqueue_playback(bad) == 0
    for args in [(float("inf"), 1, 1, "x"), (True, 1, 1, "x"),
                 ("3", 1, 1, "x"), (3, 1, 1, 123),
                 (3, float("nan"), 1, "x")]:
        player.begin_sentence(*args)
    assert player.sentences_left == 0
    player.begin_sentence(2, 1, 1, "hello")
    assert player.sentences_left == 1


def test_clean_mic_nan_falls_back_to_raw():
    player = _Playback()

    class BadAEC:
        def has_reference(self):
            return True

        def process_mic(self, pcm):
            return np.array([np.nan, np.inf]), {}

    player._aec = BadAEC()
    raw = struct.pack("<2h", 100, -100)
    assert player.clean_mic_chunk(raw) == raw


def test_aec_status_stops_claiming_running_after_expire():
    aec = RenderReferenceAEC(clock=lambda: 100.0)
    assert aec.feed_render(struct.pack("<2400h", *([1000] * 2400)))
    aec.process_mic(struct.pack("<1600h", *([500] * 1600)))
    assert aec.status()["applied_to_mic"] is True
    aec.expire_reference()
    status = aec.status()
    assert status["applied_to_mic"] is False
    assert "not currently cleaning" in status["note"]


def test_nlms_shapes_and_nan_do_not_poison():
    canceller = NLMSEchoCanceller(filter_len=0, step=float("nan"))
    assert canceller.filter_len == 1
    out = canceller.process(np.array([np.nan, 1.0], dtype=np.float32),
                            np.array([np.inf, 1.0], dtype=np.float32))
    assert np.all(np.isfinite(out))
    out = canceller.process(np.ones(4, dtype=np.float32),
                            np.ones(4, dtype=np.float32))
    assert np.all(np.isfinite(out))


def test_aec_helpers_shape_guards():
    assert resample_linear(np.ones(4), 0, 16000).size == 0
    assert resample_linear(np.ones(4), "x", 16000).size == 0
    assert frame_10ms(np.ones(160), sample_rate=float("nan")) == []
    frames, rest = reframe(np.ones(10), frame_samples=0)
    assert frames == [] and rest.size == 10
    assert estimate_delay_samples(np.ones(10), np.ones(10),
                                  max_delay=float("inf")) == 0
    meter = SelfInterruptionMeter()
    meter.note_turn("false", "false")
    assert meter.rate() is None


def test_calibration_result_does_not_claim_application(monkeypatch):
    from core import wave4f_voice_tools as tools

    monkeypatch.setitem(tools._WAVE4F_INJECT, "capture_rms",
                        lambda seconds: [0.05] * 50)
    result = tools.calibrate_microphone("mic\nforged")
    assert "not applied automatically yet" in result
    assert "I'll use these settings" not in result
    assert "\n" not in result


def test_calibration_garbage_sweep_saves_nothing(monkeypatch):
    from core import wave4f_voice_tools as tools

    monkeypatch.setitem(tools._WAVE4F_INJECT, "capture_rms",
                        lambda seconds: [float("nan"), "x", True])
    result = tools.calibrate_microphone()
    assert "nothing was saved" in result
