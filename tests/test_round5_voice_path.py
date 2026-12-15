from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
import time
import types as _types_mod
import unittest
from types import SimpleNamespace
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    import sounddevice  # noqa: F401
except Exception:
    _sd_stub = _types_mod.ModuleType("sounddevice")
    _sd_stub.InputStream = object
    _sd_stub.OutputStream = object
    _sd_stub.query_devices = lambda kind=None: []
    _sd_stub.default = SimpleNamespace(device=(0, 0))
    sys.modules["sounddevice"] = _sd_stub

if "voice_assistant" not in sys.modules:
    _pkg = _types_mod.ModuleType("voice_assistant")
    _pkg.__path__ = [ROOT]
    _core_pkg = _types_mod.ModuleType("voice_assistant.core")
    _core_pkg.__path__ = [os.path.join(ROOT, "core")]
    sys.modules["voice_assistant"] = _pkg
    sys.modules["voice_assistant.core"] = _core_pkg

import numpy as np

from core import permission_grants as _pg
from core.aec import resample_16k_to_24k
from core.config import config
from core.memory.memory import memory_store
from core.voice import asr as _asr
from core.voice import audio_devices_mic as _audio_mic_mod
from core.voice import audio_helpers as _audio_helpers_mod
from core.voice import local_client_builtin as _builtin_mod
from core.voice import local_client_mic as _mic_mod
from core.voice.audio import AudioManager
from core.voice.local_client import LocalLiveSession
from core import confirm_gate, injection
from core.config import config as _app_config
from core.funnel import tools_gate as _tools_gate

try:
    from PySide6.QtWidgets import QApplication as _QA
    _QT = True
except Exception:
    _QA = None
    _QT = False

LOUD = 1000
QUIET = 100
N_SPEECH = 6
N_SILENCE = 13
LONG_REPLY = (
    "The harbour lights were turning gold across the water while "
    "the evening ferry crossed slowly toward the far pier tonight. "
    "A narrow lane climbed between stone houses and small gardens "
    "where neighbours were watering tomatoes before the light faded. "
    "Somewhere above the rooftops a church bell counted the hour "
    "and every window along the street answered with warm lamplight. "
    "By the time the ferry docked the whole town smelled of rain "
    "and bread and the sea air moving through the open market square."
)


def _time_script():
    return [json.dumps({"tool": "get_current_time_date",
                         "arguments": {}}),
            "It is the time shown on your clock right now."]


def _pcm16(samples):
    return np.clip(np.asarray(samples, dtype=np.float32) * 32768.0,
                   -32768.0, 32767.0).astype(np.int16).tobytes()


class _FakeStream:
    instances = []
    block_input = None
    input_entered = None

    def __init__(self, *args, **kwargs):
        self.kwargs = kwargs
        self.started = False
        self.closed = False
        _FakeStream.instances.append(self)
        if kwargs.get("samplerate") == 16000 \
                and _FakeStream.block_input is not None:
            if _FakeStream.input_entered is not None:
                _FakeStream.input_entered.set()
            _FakeStream.block_input.wait(timeout=5.0)

    def start(self):
        self.started = True

    def stop(self):
        self.started = False

    def close(self):
        self.closed = True


class _FakeSD:
    InputStream = _FakeStream
    OutputStream = _FakeStream
    devices = [
        {"name": "Mic A", "max_input_channels": 2,
         "max_output_channels": 0},
        {"name": "Mic B", "max_input_channels": 2,
         "max_output_channels": 0},
        {"name": "Speaker", "max_input_channels": 0,
         "max_output_channels": 2},
    ]
    default = SimpleNamespace(device=(0, 2))

    @staticmethod
    def query_devices(kind=None):
        if kind == "input":
            return dict(_FakeSD.devices[_FakeSD.default.device[0]])
        if kind == "output":
            return dict(_FakeSD.devices[_FakeSD.default.device[1]])
        return [dict(d) for d in _FakeSD.devices]

    @staticmethod
    def query_hostapis():
        return [{"name": "FakeHost"}]


class _SimBase(unittest.TestCase):
    _guarded_files = ("tool_receipts.jsonl", "activity.log",
                      "records.jsonl", "explored_adapters.json")

    def setUp(self):
        self._data_snapshot = {}
        for name in self._guarded_files:
            path = os.path.join(ROOT, "data", name)
            if os.path.exists(path):
                with open(path, "rb") as handle:
                    self._data_snapshot[name] = handle.read()
            else:
                self._data_snapshot[name] = None
        archive = os.path.join(ROOT, "data", "tool_receipts_archive")
        self._archive_before = (
            set(os.listdir(archive)) if os.path.isdir(archive)
            else set())
        injection.clear_taint(force=True)
        confirm_gate.clear_handler()
        self._orig_provenance = _tools_gate.session_provenance()
        _tools_gate.set_session_provenance("user")
        self._orig_prov_lock = getattr(
            _app_config, "session_provenance_lock", False)
        _app_config.session_provenance_lock = False
        _FakeStream.instances = []
        _FakeStream.block_input = None
        _FakeStream.input_entered = None
        _FakeSD.default = SimpleNamespace(device=(0, 2))
        self._orig_sd = _audio_mic_mod.sd
        _audio_mic_mod.sd = _FakeSD
        self._orig_helpers_sd = _audio_helpers_mod.sd
        _audio_helpers_mod.sd = _FakeSD
        self._orig_stall = _audio_mic_mod._MIC_CALLBACK_STALL_S
        _audio_mic_mod._MIC_CALLBACK_STALL_S = 60.0
        self.mic_denied = False
        self._patches = [
            mock.patch.object(_pg, "is_mic_denied",
                              lambda: self.mic_denied),
            mock.patch.object(_pg, "has_session_grant",
                              lambda name: False),
            mock.patch.object(memory_store, "log_message",
                              return_value=None),
            mock.patch.object(_mic_mod, "_consult_turn_detector",
                              return_value=None),
            mock.patch.object(_builtin_mod, "_memory_block",
                              return_value=""),
        ]
        for patcher in self._patches:
            patcher.start()
        self.events = []
        self.statuses = []
        self.transcripts = []
        self.whisper_texts = []
        self.whisper_calls = []
        self.brain_script = []
        self.brain_calls = []
        self.kokoro_texts = []
        self.announcements = []
        self.manager = AudioManager()
        self.manager.mic_gain = 1.0
        self.manager.is_muted = False
        self._speaker_stop = threading.Event()
        self._speaker_paused = threading.Event()
        self.played = []
        self._speaker_thread = None
        self.session = None
        self._session_task = None

    def tearDown(self):
        self._speaker_stop.set()
        self._speaker_paused.clear()
        if self._speaker_thread is not None:
            self._speaker_thread.join(timeout=2.0)
        try:
            self.manager.stop()
        except Exception:
            pass
        try:
            _pg.unregister_mic_teardown(self.manager.stop)
        except Exception:
            pass
        for patcher in reversed(self._patches):
            patcher.stop()
        _audio_mic_mod.sd = self._orig_sd
        _audio_helpers_mod.sd = self._orig_helpers_sd
        _audio_mic_mod._MIC_CALLBACK_STALL_S = self._orig_stall
        confirm_gate.clear_handler()
        injection.clear_taint(force=True)
        _tools_gate.set_session_provenance(self._orig_provenance)
        _app_config.session_provenance_lock = self._orig_prov_lock
        for name, content in self._data_snapshot.items():
            path = os.path.join(ROOT, "data", name)
            if content is None:
                if os.path.exists(path):
                    os.unlink(path)
            else:
                with open(path, "wb") as handle:
                    handle.write(content)
        archive = os.path.join(ROOT, "data", "tool_receipts_archive")
        if os.path.isdir(archive):
            for name in set(os.listdir(archive)) \
                    - self._archive_before:
                os.unlink(os.path.join(archive, name))

    def _start_speaker(self):
        def _drain():
            while not self._speaker_stop.is_set():
                if self._speaker_paused.is_set():
                    time.sleep(0.01)
                    continue
                out = np.zeros((1024, 1), dtype=np.int16)
                self.manager._playback_callback(out, 1024, None, None)
                if np.any(out):
                    self.played.append(out.copy())
                time.sleep(0.005)

        self._speaker_thread = threading.Thread(target=_drain,
                                                daemon=True)
        self._speaker_thread.start()

    def _make_session(self):
        session = LocalLiveSession()
        session._backend = "builtin"
        session._llama = object()
        session._llama_unloaded = False
        session._brain_load_task = None
        session._seed_continuity_history = lambda: None
        session._seed_ambient_context = lambda: None
        session._ensure_whisper = lambda: True
        session.on_status_change = self._on_status
        session.on_transcript = self._on_transcript
        sim = self

        def _llama_chat(messages):
            sim.brain_calls.append([dict(m) for m in messages])
            sim.events.append("brain")
            if not sim.brain_script:
                return "I have nothing scripted to say."
            item = sim.brain_script.pop(0)
            if isinstance(item, BaseException):
                raise item
            return item

        session._llama_chat = _llama_chat

        async def _synthesize_kokoro(text, mult=1.0):
            sim.kokoro_texts.append(text)
            sim.events.append("kokoro")
            rng = np.random.default_rng(abs(hash(text)) % 100000)
            samples = (rng.standard_normal(24000) * 0.2).astype(
                np.float32)
            return _pcm16(samples)

        async def _speak_kokoro(text):
            pcm = await _synthesize_kokoro(text)
            await session._play_pcm(pcm, text_len=len(text))
            return True

        session._synthesize_kokoro = _synthesize_kokoro
        session._speak_kokoro = _speak_kokoro
        self.session = session
        return session

    def _on_status(self, status):
        self.statuses.append(status)
        self.events.append("status:" + status)

    def _on_transcript(self, role, text):
        self.transcripts.append((role, text))
        self.events.append("transcript:" + role)

    def _whisper_patch(self):
        sim = self

        def _transcribe(pcm, **kwargs):
            sim.whisper_calls.append(len(pcm))
            sim.events.append("whisper")
            text = sim.whisper_texts.pop(0) if sim.whisper_texts else ""
            return {"text": text,
                    "segments": [{"avg_logprob": -0.1,
                                  "no_speech_prob": 0.01}]}

        return mock.patch.object(_asr, "transcribe_with_words",
                                 _transcribe)

    async def _start_session(self):
        self.manager.start()
        self.assertTrue(self.manager.is_recording)
        self.assertIsNotNone(self.manager._out_stream)
        session = self._make_session()
        self._session_task = asyncio.create_task(
            session._run_session(self.manager))
        await self._wait_for(lambda: session.is_connected
                             and "LISTENING" in self.statuses)
        await asyncio.sleep(0.05)
        return session

    async def _stop_session(self):
        if self.session is not None:
            self.session.stop()
        if self._session_task is not None:
            await asyncio.wait_for(self._session_task, timeout=5.0)
            self._session_task = None

    async def _wait_for(self, predicate, timeout=8.0, label=""):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            await asyncio.sleep(0.02)
        self.fail(f"timed out waiting for {label or predicate}; "
                  f"statuses={self.statuses} "
                  f"transcripts={self.transcripts} "
                  f"kokoro={self.kokoro_texts}")

    def _feed(self, value, count=1):
        for _ in range(count):
            frames = np.full((1024, 1), value, dtype=np.int16)
            self.manager._mic_callback(frames, 1024, None, None)

    def _feed_samples(self, samples):
        frames = np.asarray(samples, dtype=np.int16).reshape(-1, 1)
        self.manager._mic_callback(frames, frames.shape[0], None, None)

    def _feed_utterance(self):
        self._feed(QUIET, 6)
        self._feed(LOUD, N_SPEECH)
        self._feed(QUIET, N_SILENCE)


class WakeToSpeakerTests(_SimBase):
    def test_wake_listen_whisper_brain_tool_kokoro_speaker(self):
        self.whisper_texts = ["what time is it"]
        self.brain_script = [
            json.dumps({"tool": "get_current_time_date",
                        "arguments": {}}),
            "It is the time shown on your clock right now.",
        ]

        async def _run():
            self._start_speaker()
            session = self._make_session()
            self.manager.start()
            self.assertTrue(self.manager.is_recording)
            wake_calls = []

            def _connect():
                wake_calls.append("connect")
                self._session_task = asyncio.create_task(
                    session._run_session(self.manager))
                return True

            stub = SimpleNamespace(
                settings=None,
                worker=SimpleNamespace(is_alive=lambda: False),
                btn_mute=SimpleNamespace(isChecked=lambda: False),
                btn_mic=SimpleNamespace(
                    isDown=lambda: False,
                    setProperty=lambda *a: None,
                    setStyle=lambda *a: None,
                    style=lambda: None),
                earcons=SimpleNamespace(
                    wake=lambda: self.events.append("earcon")),
                visualizer=SimpleNamespace(
                    set_state=lambda state: self.events.append(
                        "orb:" + state)),
            )
            stub._add_system = lambda text: self.events.append(
                "system:" + text)
            stub._seed_post_wake_audio = lambda: None
            stub._discard_post_wake_audio = lambda: None
            stub._arm_wake_timeout = lambda: self.events.append(
                "wake-timer")
            stub._start_connection = _connect
            self.events.append("wake-signal")
            with self._whisper_patch():
                if _QT:
                    import gui.window_session_suggestions as wss
                    orig_audio = wss.audio_manager
                    orig_qsettings = wss.qsettings_get
                    wss.audio_manager = self.manager
                    wss.qsettings_get = lambda *a, **k: False
                    try:
                        wss.SessionSuggestionsMixin \
                            ._on_wake_word_activated(stub)
                    finally:
                        wss.audio_manager = orig_audio
                        wss.qsettings_get = orig_qsettings
                else:
                    _connect()
                self.assertEqual(wake_calls, ["connect"])
                await self._wait_for(
                    lambda: session.is_connected
                    and "LISTENING" in self.statuses,
                    label="session listening")
                await asyncio.sleep(0.05)
                self._feed_utterance()
                await self._wait_for(
                    lambda: len(self.kokoro_texts) >= 1
                    and self.statuses
                    and self.statuses[-1] == "LISTENING",
                    label="spoken reply")
                await asyncio.sleep(0.2)
            await self._stop_session()

        asyncio.run(_run())
        self.assertEqual(self.transcripts[0],
                         ("user", "what time is it"))
        self.assertTrue(any(role == "assistant"
                            and "time shown" in text
                            for role, text in self.transcripts))
        self.assertEqual(len(self.whisper_calls), 1)
        self.assertGreaterEqual(len(self.brain_calls), 2)
        second = json.dumps(self.brain_calls[1])
        self.assertIn("get_current_time_date", second)
        self.assertTrue(any(ch.isdigit() for ch in second))
        self.assertTrue(self.kokoro_texts)
        self.assertTrue(self.played)
        self.assertIsNotNone(self.manager._aec)
        self.assertGreater(
            self.manager._aec.status()["fed_samples_16k"], 0)
        self.assertLess(self.events.index("wake-signal"),
                        self.events.index("whisper"))
        self.assertLess(self.events.index("whisper"),
                        self.events.index("brain"))
        self.assertLess(self.events.index("brain"),
                        self.events.index("kokoro"))
        self.assertEqual(self.statuses[-1], "DISCONNECTED")

    def test_brain_failure_is_spoken_and_session_recovers(self):
        self.whisper_texts = ["what time is it", "what time is it"]
        self.brain_script = [
            RuntimeError("scripted brain explosion"),
            json.dumps({"tool": "get_current_time_date",
                        "arguments": {}}),
            "It is the time shown on your clock right now.",
        ]

        async def _run():
            self._start_speaker()
            with self._whisper_patch():
                await self._start_session()
                self._feed_utterance()
                await self._wait_for(
                    lambda: any("went wrong" in text
                                for _role, text in self.transcripts),
                    timeout=4.0, label="plain failure line")
                await self._wait_for(
                    lambda: self.statuses
                    and self.statuses[-1] == "LISTENING",
                    label="back to listening")
                self._feed_utterance()
                await self._wait_for(
                    lambda: any("time shown" in text
                                for _role, text in self.transcripts),
                    label="recovery reply")
            await self._stop_session()

        asyncio.run(_run())


class SelfHearingTests(_SimBase):
    def test_own_echo_does_not_barge_in_or_seed_utterance(self):
        rng = np.random.default_rng(7)
        sig = (rng.standard_normal(48000) * 0.15).astype(np.float32)
        sig = np.convolve(sig, np.ones(8) / 8, mode="same").astype(
            np.float32)
        sig = (sig / np.max(np.abs(sig)) * 0.45).astype(np.float32)

        async def _run():
            self.manager.start()
            session = self._make_session()
            session._running = True
            session._speaking = True
            session._audio_manager = self.manager
            self.manager.enqueue_playback(
                _pcm16(resample_16k_to_24k(sig)))
            queued_before = self.manager.playback_queue.qsize()
            self.assertGreater(queued_before, 20)
            with self._whisper_patch():
                task = asyncio.create_task(
                    session._mic_loop(self.manager))
                await asyncio.sleep(0.05)
                for i in range(16):
                    echo = np.zeros(1024, dtype=np.float32)
                    src = sig[max(0, i * 1024 - 100):
                              (i + 1) * 1024 - 100] * 0.8
                    echo[-src.size:] = src
                    self._feed_samples(
                        np.clip(echo * 32768, -32768, 32767)
                        .astype(np.int16))
                self._feed(QUIET, 5)
                await asyncio.sleep(0.5)
                self.assertTrue(session._speaking)
                self.assertEqual(
                    self.manager.playback_queue.qsize(),
                    queued_before)
                session._speaking = False
                self._feed(QUIET, N_SILENCE + 6)
                await asyncio.sleep(0.5)
                self.assertEqual(self.whisper_calls, [])
                session._running = False
                await asyncio.wait_for(task, timeout=5.0)

        asyncio.run(_run())


class StopAndBargeTests(_SimBase):
    async def _start_long_reply(self):
        self._start_speaker()
        session = await self._start_session()
        self._feed_utterance()
        await self._wait_for(
            lambda: session._speaking and self.kokoro_texts,
            label="long reply speaking")
        self._speaker_paused.set()
        return session

    def test_stop_word_mid_speak_cuts_reply(self):
        self.whisper_texts = ["tell me a long story", "stop"]
        self.brain_script = [LONG_REPLY]

        async def _run():
            with self._whisper_patch():
                session = await self._start_long_reply()
                self._feed_utterance()
                await self._wait_for(
                    lambda: any(text == "Stopped."
                                for _role, text in self.transcripts),
                    label="stopped line")
                self._speaker_paused.clear()
                await self._wait_for(
                    lambda: not session._speaking
                    and self.statuses
                    and self.statuses[-1] == "LISTENING",
                    label="listening after stop")
                await asyncio.sleep(0.3)
                self.assertIn("Stopped.", self.kokoro_texts)
                played_samples = sum(p.size for p in self.played)
                self.assertLess(played_samples, 4 * 24000)
            await self._stop_session()

        asyncio.run(_run())

    def test_barge_in_question_truncates_reply_and_answers(self):
        self.whisper_texts = ["tell me a long story",
                              "what time is it"]
        self.brain_script = [LONG_REPLY] + _time_script()

        async def _run():
            with self._whisper_patch():
                session = await self._start_long_reply()
                self._feed_utterance()
                await self._wait_for(
                    lambda: any("time shown" in text
                                for _role, text in self.transcripts),
                    label="barge-in answer")
                self._speaker_paused.clear()
                await self._wait_for(
                    lambda: not session._speaking
                    and self.statuses
                    and self.statuses[-1] == "LISTENING",
                    label="listening after barge-in")
                played_samples = sum(p.size for p in self.played)
                self.assertLess(played_samples, 4 * 24000)
            await self._stop_session()

        asyncio.run(_run())


@unittest.skipUnless(_QT, "Qt unavailable")
class DisconnectedWakeTests(_SimBase):
    @classmethod
    def setUpClass(cls):
        cls.app = _QA.instance() or _QA([])

    def _stub(self, worker_alive, connect):
        stub = SimpleNamespace(
            settings=None,
            worker=SimpleNamespace(is_alive=lambda: worker_alive),
            btn_mute=SimpleNamespace(
                isChecked=lambda: getattr(self, "_muted", False)),
            btn_mic=SimpleNamespace(
                isDown=lambda: False,
                setProperty=lambda *a: None,
                setStyle=lambda *a: None,
                style=lambda: None),
            earcons=SimpleNamespace(wake=lambda: None),
            visualizer=SimpleNamespace(set_state=lambda state: None),
        )
        lines = []
        arms = []
        stub._add_system = lines.append
        stub._seed_post_wake_audio = lambda: None
        stub._discard_post_wake_audio = lambda: None
        stub._arm_wake_timeout = lambda: arms.append(True)
        stub._start_connection = connect
        return stub, lines, arms

    def _activate(self, stub):
        import gui.window_session_suggestions as wss
        orig_audio = wss.audio_manager
        orig_qsettings = wss.qsettings_get
        wss.audio_manager = self.manager
        wss.qsettings_get = lambda *a, **k: False
        try:
            wss.SessionSuggestionsMixin._on_wake_word_activated(stub)
        finally:
            wss.audio_manager = orig_audio
            wss.qsettings_get = orig_qsettings

    def test_wake_connect_failure_is_honest_and_stays_muted(self):
        self.manager.is_muted = True
        stub, lines, arms = self._stub(False, lambda: False)
        self._activate(stub)
        self.assertTrue(any("could not start a connection" in line
                            for line in lines))
        self.assertTrue(self.manager.is_muted)
        self.assertEqual(arms, [])

    def test_wake_connect_exception_is_honest_and_stays_muted(self):
        self.manager.is_muted = True

        def _boom():
            raise RuntimeError("worker exploded")

        stub, lines, arms = self._stub(False, _boom)
        self._activate(stub)
        self.assertTrue(any("could not start a connection" in line
                            for line in lines))
        self.assertTrue(self.manager.is_muted)
        self.assertEqual(arms, [])

    def test_wake_while_muted_never_connects(self):
        self._muted = True
        calls = []
        stub, lines, arms = self._stub(
            False, lambda: calls.append(True) or True)
        self._activate(stub)
        self.assertEqual(calls, [])
        self.assertTrue(any("microphone is muted" in line
                            for line in lines))
        self.assertEqual(arms, [])

    def test_wake_during_live_session_only_unmutes(self):
        self.manager.is_muted = True
        calls = []
        stub, lines, arms = self._stub(
            True, lambda: calls.append(True) or True)
        self._activate(stub)
        self.assertEqual(calls, [])
        self.assertFalse(self.manager.is_muted)
        self.assertEqual(arms, [True])
        self.assertEqual(lines, [])


class DenialAndDeviceTests(_SimBase):
    @unittest.skipUnless(_QT, "Qt unavailable")
    def test_mic_denial_mid_session_then_regrant_recovers(self):
        _QA.instance() or _QA([])
        self.whisper_texts = ["what time is it"]
        self.brain_script = _time_script()

        async def _run():
            self._start_speaker()
            with self._whisper_patch():
                session = await self._start_session()
                self.mic_denied = True
                self.manager.stop()
                self.assertFalse(self.manager.is_recording)
                self.assertIsNone(self.manager._in_stream)
                self.assertIsNone(self.manager._out_stream)
                self.assertEqual(
                    self.manager.mic_status()["state"], "no_stream")
                self.assertTrue(session.is_connected)
                import gui.window_session_connection as wsc
                orig_audio = wsc.audio_manager
                orig_live = wsc.live_session
                wsc.audio_manager = self.manager
                wsc.live_session = SimpleNamespace(is_connected=True)
                hints = []
                fake = SimpleNamespace(
                    worker=SimpleNamespace(is_alive=lambda: True),
                    _mic_watch_timer=SimpleNamespace(
                        stop=lambda: None),
                    _deaf_since=None,
                    _mic_status_failures=0,
                    _mic_stall_noted=False,
                )
                fake._clear_deaf_hint = lambda: hints.append("clear")
                fake._show_deaf_hint = (
                    lambda device, text=None: hints.append(text))
                fake._note_mic_stall = lambda status: None
                fake._log_drop_line = lambda text: None
                fake._mic_permission_blocked = lambda: self.mic_denied
                try:
                    wsc.SessionConnectionMixin._mic_watch_tick(fake)
                    self.assertTrue(any(
                        hint and "switched off" in hint
                        for hint in hints))
                    self.mic_denied = False
                    wsc.SessionConnectionMixin._mic_watch_tick(fake)
                finally:
                    wsc.audio_manager = orig_audio
                    wsc.live_session = orig_live
                self.assertTrue(self.manager.is_recording)
                self.assertIsNotNone(self.manager._out_stream)
                self._feed_utterance()
                await self._wait_for(
                    lambda: any("time shown" in text
                                for _role, text in self.transcripts),
                    label="answer after regrant")
            await self._stop_session()

        asyncio.run(_run())

    def test_device_switch_mid_session_keeps_answering(self):
        self.whisper_texts = ["what time is it"]
        self.brain_script = _time_script()
        from core.voice import audio_helpers as _helpers
        _helpers.set_announce_hook(self.announcements.append)
        self.addCleanup(_helpers.set_announce_hook, None)

        async def _run():
            self._start_speaker()
            with self._whisper_patch():
                await self._start_session()
                old_stream = self.manager._in_stream
                self.assertEqual(self.manager._opened_device_name,
                                 "Mic A")
                _FakeSD.default = SimpleNamespace(device=(1, 2))
                self.manager._on_default_device_event(
                    "default_changed", 0, "mic-b-id")
                self.assertTrue(old_stream.closed)
                self.assertTrue(self.manager.is_recording)
                self.assertEqual(self.manager._opened_device_name,
                                 "Mic B")
                self.assertTrue(any("Mic B" in text
                                    for text in self.announcements))
                self._feed_utterance()
                await self._wait_for(
                    lambda: any("time shown" in text
                                for _role, text in self.transcripts),
                    label="answer after device switch")
            await self._stop_session()

        asyncio.run(_run())

    def test_concurrent_start_opens_one_input_stream(self):
        _FakeStream.block_input = threading.Event()
        _FakeStream.input_entered = threading.Event()
        first = threading.Thread(target=self.manager.start)
        second = threading.Thread(target=self.manager.start)
        first.start()
        self.assertTrue(_FakeStream.input_entered.wait(timeout=5.0))
        second.start()
        time.sleep(0.3)
        _FakeStream.block_input.set()
        first.join(timeout=5.0)
        second.join(timeout=5.0)
        self.assertFalse(first.is_alive())
        self.assertFalse(second.is_alive())
        inputs = [s for s in _FakeStream.instances
                   if s.kwargs.get("samplerate") == 16000]
        self.assertEqual(len(inputs), 1)
        self.assertTrue(self.manager.is_recording)


class GroqDispatchGuardTests(unittest.TestCase):
    def test_failed_turn_is_reported_and_status_recovers(self):
        from core.voice.cloud_text_client import GroqSession
        session = GroqSession.__new__(GroqSession)
        session._turn_tasks = set()
        session._running = True
        transcripts = []
        statuses = []
        session.on_transcript = (
            lambda role, text: transcripts.append((role, text)))
        session._notify_status = statuses.append

        async def _boom(pcm, trailing_silence_s=0.0):
            raise RuntimeError("scripted groq turn explosion")

        session._process_utterance = _boom

        async def _run():
            await session._dispatch_utterance(b"\x00\x00" * 1024)
            await asyncio.sleep(0.2)

        asyncio.run(_run())
        self.assertTrue(any("went wrong" in text
                            for _role, text in transcripts))
        self.assertEqual(statuses[-1], "LISTENING")


if __name__ == "__main__":
    unittest.main()
