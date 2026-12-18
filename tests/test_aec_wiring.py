import asyncio
import queue
import sys
import types as _types_mod
import unittest
from pathlib import Path
from types import SimpleNamespace

TREE_ROOT = Path(__file__).resolve().parent.parent
if str(TREE_ROOT) not in sys.path:
    sys.path.insert(0, str(TREE_ROOT))

import numpy as np

try:
    import sounddevice
except Exception:
    sys.modules["sounddevice"] = _types_mod.ModuleType("sounddevice")

from core.aec import RenderReferenceAEC, resample_16k_to_24k
from core.voice import live_client as lc
from core.voice import live_client_receive as lc_recv
from core.voice import mic_loop
from core.voice.audio import AudioManager


_CHUNK = 1024
_ECHO_DELAY = 100
_ECHO_GAIN = 0.8
_REF_SAMPLES = 48000


def _reference_16k():
    t = np.arange(_REF_SAMPLES) / 16000.0
    rng = np.random.default_rng(11)
    sig = np.zeros(_REF_SAMPLES, dtype=np.float32)
    for freq, amp in ((220, 0.25), (330, 0.18), (520, 0.15),
                      (880, 0.12), (1320, 0.08)):
        sig += (amp * np.sin(2 * np.pi * freq * t
                             + rng.uniform(0, 6.28))).astype(np.float32)
    sig = (sig / np.max(np.abs(sig)) * 0.45).astype(np.float32)
    return sig


def _pcm16(samples):
    return np.clip(np.asarray(samples, dtype=np.float32) * 32768.0,
                   -32768.0, 32767.0).astype(np.int16).tobytes()


def _rms(pcm_bytes):
    samples = np.frombuffer(pcm_bytes, dtype=np.int16)
    if samples.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(samples.astype(np.float64) ** 2)))


def _echo_chunk(ref16):
    return _pcm16(ref16[-_CHUNK - _ECHO_DELAY:-_ECHO_DELAY] * _ECHO_GAIN)


def _fed_manager():
    m = AudioManager()
    m.mic_gain = 1.0
    m.is_muted = False
    ref24 = resample_16k_to_24k(_reference_16k())
    m.tap_render_reference(_pcm16(ref24))
    return m


class _RecordingCleaner:
    def __init__(self, manager):
        self._manager = manager
        self.calls = []

    def __call__(self, chunk):
        self.calls.append(chunk)
        return self._manager.clean_mic_chunk(chunk)


class _FakeMicWithCleaner:
    def __init__(self, chunks, cleaner):
        self.mic_queue = queue.Queue()
        for c in chunks:
            self.mic_queue.put(c)
        self.clean_mic_chunk = cleaner


class _LoopSession:
    def __init__(self):
        self.speaking = False
        self.interrupts = 0
        self.utterances = []
        self._stop = False

    def running(self):
        return not self._stop

    def is_speaking(self):
        return self.speaking

    def set_speaking(self, value):
        self.speaking = bool(value)

    def interrupt(self):
        self.interrupts += 1

    async def on_utterance(self, pcm, trailing_silence_s=0.0):
        self.utterances.append(pcm)

    def stop(self):
        self._stop = True


def _drive_mic_loop(audio_manager, session, settle_s=0.8):
    async def _run():
        task = asyncio.create_task(mic_loop.run_mic_loop(
            audio_manager,
            running=session.running,
            is_speaking=session.is_speaking,
            set_speaking=session.set_speaking,
            interrupt_playback=session.interrupt,
            on_utterance=session.on_utterance))
        await asyncio.sleep(settle_s)
        session.stop()
        await asyncio.wait_for(task, timeout=5.0)
    asyncio.run(_run())


class _Blob:
    def __init__(self, data=None, mime_type=None):
        self.data = data
        self.mime_type = mime_type


class _FakeLiveSession:
    def __init__(self):
        self.sent = []

    async def send_realtime_input(self, audio=None):
        self.sent.append(audio.data)


class TestAecWiring(unittest.TestCase):
    def test_clean_mic_chunk_attenuates_tts_echo(self):
        m = _fed_manager()
        ref16 = _reference_16k()
        echo = _echo_chunk(ref16)
        raw_rms = _rms(echo)
        self.assertGreater(raw_rms, 4000.0)
        out = echo
        for _ in range(24):
            out = m.clean_mic_chunk(echo)
        self.assertLess(_rms(out), 0.5 * raw_rms)
        status = m._aec.status()
        self.assertGreater(status["processed_samples"], 0)
        self.assertIs(status["applied_to_mic"], True)

    def test_clean_mic_chunk_passes_through_without_reference(self):
        m = AudioManager()
        chunk = _echo_chunk(_reference_16k())
        self.assertEqual(m.clean_mic_chunk(chunk), chunk)

    def test_clean_mic_chunk_never_raises_on_malformed_input(self):
        m = _fed_manager()
        self.assertEqual(m.clean_mic_chunk(b""), b"")
        self.assertEqual(m.clean_mic_chunk(b"\x01"), b"\x01")
        self.assertIsNone(m.clean_mic_chunk(None))

    def test_aec_status_not_applied_before_mic_cleaning(self):
        m = _fed_manager()
        status = m._aec.status()
        self.assertIs(status["applied_to_mic"], False)
        self.assertIn("not currently cleaning", status["note"])

    def test_mic_loop_calls_clean_mic_chunk(self):
        manager = _fed_manager()
        cleaner = _RecordingCleaner(manager)
        ref16 = _reference_16k()
        echo = _echo_chunk(ref16)
        chunks = [echo] * 24 + [b"\x00\x00" * _CHUNK] * 20
        audio_manager = _FakeMicWithCleaner(chunks, cleaner)
        session = _LoopSession()
        _drive_mic_loop(audio_manager, session)
        self.assertEqual(len(cleaner.calls), len(chunks))
        self.assertGreaterEqual(len(session.utterances), 1)
        self.assertLess(_rms(session.utterances[0]), 0.5 * _rms(echo))

    def test_send_loop_sends_cleaned_audio(self):
        manager = _fed_manager()
        cleaner = _RecordingCleaner(manager)
        ref16 = _reference_16k()
        echo = _echo_chunk(ref16)
        fake_session = _FakeLiveSession()
        fake_audio = SimpleNamespace(
            mic_queue=queue.Queue(),
            clean_mic_chunk=cleaner)
        for _ in range(6):
            fake_audio.mic_queue.put(echo)
        stub_self = SimpleNamespace(
            _running=True,
            _session=fake_session,
            is_connected=True,
            _last_voice_at=None,
            _last_audible_at=None,
            _turn_latency=None,
            _filler_bridge=None,
            _ensure_speed_pass=lambda: (None, None),
            _voice_episode_note_chunk=lambda rms, now: None,
            _voice_episode_close_if_ended=lambda now: None)
        orig_types_recv = lc_recv.types
        orig_types = lc.types
        lc_recv.types = SimpleNamespace(Blob=_Blob)
        lc.types = SimpleNamespace(Blob=_Blob)
        try:
            async def _run():
                task = asyncio.create_task(
                    lc.GeminiLiveSession._send_audio_loop(
                        stub_self, fake_audio))
                await asyncio.sleep(0.8)
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
            asyncio.run(_run())
        finally:
            lc_recv.types = orig_types_recv
            lc.types = orig_types
        self.assertEqual(len(cleaner.calls), 6)
        self.assertEqual(len(fake_session.sent), 6)
        for sent in fake_session.sent:
            self.assertLess(_rms(sent), 0.5 * _rms(echo))


if __name__ == "__main__":
    unittest.main()
