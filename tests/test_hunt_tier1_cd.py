import asyncio
import io
import threading
import time
import unittest
from contextlib import redirect_stdout
from unittest import mock

from core.brain.turn_machine_state import DirectednessGate
from core.voice import asr

_SENTINEL = object()


def _pcm():
    return b"\x00" * 2048


class _Clock:
    def __init__(self, at=1000.0):
        self.at = at

    def __call__(self):
        return self.at


class AsrFailureRecordTests(unittest.TestCase):
    def setUp(self):
        self._saved_models = dict(asr._SHARED_MODELS)
        asr._SHARED_MODELS.clear()
        self._saved_failures = dict(getattr(asr, "_LAST_LOAD_FAILURE", {}))
        getattr(asr, "_LAST_LOAD_FAILURE", {}).clear()
        self._avail = mock.patch.object(
            asr, "faster_whisper_available", return_value=True)
        self._avail.start()
        self.addCleanup(self._avail.stop)

    def tearDown(self):
        asr._SHARED_MODELS.clear()
        asr._SHARED_MODELS.update(self._saved_models)
        failures = getattr(asr, "_LAST_LOAD_FAILURE", None)
        if failures is not None:
            failures.clear()
            failures.update(self._saved_failures)

    def test_failed_load_records_plain_error(self):
        with mock.patch.object(
                asr, "_construct_whisper_model",
                side_effect=RuntimeError("boom")):
            buf = io.StringIO()
            with redirect_stdout(buf):
                model = asr.get_whisper_model("small")
        self.assertIsNone(model)
        note = asr.last_whisper_load_error("small")
        self.assertIsInstance(note, str)
        self.assertIn("boom", note)

    def test_successful_load_clears_error(self):
        calls = []

        def _construct(model_arg):
            calls.append(model_arg)
            if len(calls) == 1:
                raise RuntimeError("boom")
            return _SENTINEL

        with mock.patch.object(
                asr, "_construct_whisper_model", side_effect=_construct):
            buf = io.StringIO()
            with redirect_stdout(buf):
                self.assertIsNone(asr.get_whisper_model("small"))
                model = asr.get_whisper_model("small")
        self.assertIs(model, _SENTINEL)
        self.assertIsNone(asr.last_whisper_load_error("small"))

    def test_concurrent_loads_construct_once(self):
        calls = []

        def _construct(model_arg):
            calls.append(model_arg)
            time.sleep(0.5)
            return _SENTINEL

        with mock.patch.object(
                asr, "_construct_whisper_model", side_effect=_construct):
            results = []

            def _load():
                results.append(asr.get_whisper_model("small"))

            threads = [threading.Thread(target=_load) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=10)
        self.assertEqual(len(calls), 1)
        self.assertEqual(results, [_SENTINEL, _SENTINEL])


class _LocalBase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from core.voice import local_client_mic as _mic
        self._mic = _mic
        self._patch_hallucination = mock.patch.object(
            _mic, "_is_probable_hallucination", return_value=False)
        self._patch_hallucination.start()
        self.addCleanup(self._patch_hallucination.stop)
        self._patch_detector = mock.patch.object(
            _mic, "_consult_turn_detector", return_value=None)
        self._patch_detector.start()
        self.addCleanup(self._patch_detector.stop)
        self._patch_memory = mock.patch.object(
            _mic.memory_store, "log_message", return_value=None)
        self._patch_memory.start()
        self.addCleanup(self._patch_memory.stop)
        self.clock = _Clock()
        from core.voice.local_client import LocalLiveSession
        self.session = LocalLiveSession.__new__(LocalLiveSession)
        self.session._turn_lock = asyncio.Lock()
        self.session._turn_timer = None
        self.session._session_started_at = self.clock.at
        self.session._turn_directedness = DirectednessGate(
            now_fn=self.clock)
        self.session._turn_directedness.note_directed_turn_ended(
            now=self.clock.at)
        self.clock.at = 1005.0
        self.session._transcribe = lambda pcm: self._text
        self.session._speaking = False
        self.session._turn_tasks = set()
        self.session._last_utterance_at = 0.0
        self.session._last_brain_activity = 0.0
        self.session._last_stt_activity = 0.0
        self.session._session_tasks = []
        self.session._last_stt_error = None
        self.session._last_reported_stt_error = None
        self.brain_turns = []
        self.brain_started = asyncio.Event()
        self.echoes = []
        self.statuses = []
        self.spoken = []

        async def _brain(text):
            self.brain_turns.append(text)
            self.brain_started.set()
            await asyncio.sleep(3600)

        self.session._brain_turn = _brain
        self.session.on_transcript = lambda role, text: self.echoes.append(
            (role, text))
        self.session._notify_status = lambda status: self.statuses.append(
            status)
        self.session._interrupt_playback = lambda: None
        self.session._drain_speech_queue = lambda: None

        async def _speak(text):
            self.spoken.append(text)

        self.session._speak = _speak
        self._text = "what's the time"


class LocalDeadWhisperTests(_LocalBase):
    async def test_dead_whisper_reports_plainly_once(self):
        self._text = ""
        self.session._last_stt_error = "Whisper model failed to load: boom"
        await self.session._process_utterance_turn(_pcm(), 0.0)
        await self.session._process_utterance_turn(_pcm(), 0.0)
        reported = [text for role, text in self.echoes
                    if role == "assistant"]
        self.assertEqual(len(reported), 1)
        self.assertIn("speech recognition", reported[0])
        self.assertIn("boom", reported[0])
        self.assertIn("LISTENING", self.statuses)

    async def test_empty_transcription_without_error_stays_silent(self):
        self._text = ""
        self.session._last_stt_error = None
        await self.session._process_utterance_turn(_pcm(), 0.0)
        self.assertEqual(self.echoes, [])

    def test_transcribe_records_whisper_failure(self):
        del self.session._transcribe
        self.session._ensure_whisper = lambda: False
        text = self.session._transcribe(_pcm())
        self.assertEqual(text, "")
        error = getattr(self.session, "_last_stt_error", None)
        self.assertIsInstance(error, str)
        self.assertTrue(error)

    def test_dead_whisper_not_retried_within_cooldown(self):
        del self.session._transcribe
        ensure = mock.Mock(return_value=False)
        self.session._ensure_whisper = ensure
        self.assertEqual(self.session._transcribe(_pcm()), "")
        self.assertEqual(self.session._transcribe(_pcm()), "")
        self.assertEqual(ensure.call_count, 1)


class LocalStopTests(_LocalBase):
    async def test_stop_cancels_stuck_brain_turn(self):
        self._text = "open notepad"
        first = asyncio.create_task(
            self.session._process_utterance_turn(_pcm(), 0.0))
        self.session._turn_tasks.add(first)
        first.add_done_callback(self.session._turn_tasks.discard)
        try:
            await asyncio.wait_for(self.brain_started.wait(), timeout=5)
            self._text = "stop"
            await asyncio.wait_for(
                self.session._process_utterance_turn(_pcm(), 0.0),
                timeout=5)
            await asyncio.sleep(0.1)
            self.assertTrue(first.done())
            self.assertIn(("assistant", "Stopped."), self.echoes)
            self.assertIn("Stopped.", self.spoken)
        finally:
            first.cancel()
            await asyncio.sleep(0)

    async def test_stop_lands_while_stt_blocks_on_load(self):
        unblock = threading.Event()
        calls = []

        def _transcribe(pcm):
            calls.append(1)
            if len(calls) == 1:
                unblock.wait(timeout=30)
                return "open notepad"
            return "stop"

        self.session._transcribe = _transcribe
        first = asyncio.create_task(
            self.session._process_utterance_turn(_pcm(), 0.0))
        self.session._turn_tasks.add(first)
        first.add_done_callback(self.session._turn_tasks.discard)
        try:
            deadline = time.monotonic() + 5
            while len(calls) < 1 and time.monotonic() < deadline:
                await asyncio.sleep(0.05)
            self.assertEqual(len(calls), 1)
            await asyncio.wait_for(
                self.session._process_utterance_turn(_pcm(), 0.0),
                timeout=5)
            await asyncio.sleep(0.1)
            self.assertTrue(first.done())
            self.assertIn(("assistant", "Stopped."), self.echoes)
        finally:
            unblock.set()
            first.cancel()
            await asyncio.sleep(0)


class _LiteBase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from core.voice import lite_client_session as _lite
        self._lite = _lite
        self._patch_memory = mock.patch.object(
            _lite.memory_store, "log_message", return_value=None)
        self._patch_memory.start()
        self.addCleanup(self._patch_memory.stop)
        self._patch_notes = mock.patch.object(
            _lite, "note_session_turn", return_value=None)
        self._patch_notes.start()
        self.addCleanup(self._patch_notes.stop)
        self._patch_detector = mock.patch.object(
            _lite, "_consult_turn_detector", return_value=None)
        self._patch_detector.start()
        self.addCleanup(self._patch_detector.stop)
        self._patch_hallucination = mock.patch(
            "core.voice.local_client._is_probable_hallucination",
            return_value=False)
        self._patch_hallucination.start()
        self.addCleanup(self._patch_hallucination.stop)
        self.clock = _Clock()
        from core.voice.lite_client_session import LiteLiveSession
        self.session = LiteLiveSession.__new__(LiteLiveSession)
        self.session._turn_lock = asyncio.Lock()
        self.session._turn_timer = None
        self.session._session_started_at = self.clock.at
        self.session._turn_directedness = DirectednessGate(
            now_fn=self.clock)
        self.session._turn_directedness.note_directed_turn_ended(
            now=self.clock.at)
        self.clock.at = 1005.0
        self.session._transcribe = lambda pcm: self._text
        self.session._speaking = False
        self.session._turn_tasks = set()
        self.session._speech_helper = None
        self.session._audio_manager = None
        self.session._upgraded = False
        self.session._inner = None
        self.session._connected = True
        self.session._last_stt_error = None
        self.session._last_reported_stt_error = None
        self.echoes = []
        self.statuses = []
        self.spoken = []
        self.respond_calls = []
        self.respond_started = asyncio.Event()
        self.session.on_transcript = lambda role, text: self.echoes.append(
            (role, text))
        self.session._notify_status = lambda status: self.statuses.append(
            status)

        async def _speak(text):
            self.spoken.append(text)

        self.session._speak = _speak

        async def _respond(text):
            self.respond_calls.append(text)
            self.respond_started.set()
            await asyncio.sleep(3600)

        self.session._respond = _respond
        self._text = "what's the time"


class LiteDeadWhisperTests(_LiteBase):
    async def test_dead_whisper_reports_plainly_once(self):
        self._text = ""
        self.session._last_stt_error = "Whisper model failed to load: boom"
        await self.session._process_utterance_turn(_pcm(), 0.0)
        await self.session._process_utterance_turn(_pcm(), 0.0)
        reported = [text for role, text in self.echoes
                    if role == "assistant"]
        self.assertEqual(len(reported), 1)
        self.assertIn("speech recognition", reported[0])
        self.assertIn("boom", reported[0])
        self.assertIn("LISTENING", self.statuses)

    async def test_empty_transcription_without_error_stays_silent(self):
        self._text = ""
        self.session._last_stt_error = None
        await self.session._process_utterance_turn(_pcm(), 0.0)
        self.assertEqual(self.echoes, [])


class LiteStopTests(_LiteBase):
    async def test_stop_cancels_stuck_respond(self):
        self._text = "open notepad"
        first = asyncio.create_task(
            self.session._process_utterance_turn(_pcm(), 0.0))
        self.session._turn_tasks.add(first)
        first.add_done_callback(self.session._turn_tasks.discard)
        try:
            await asyncio.wait_for(self.respond_started.wait(), timeout=5)
            self._text = "stop"
            await asyncio.wait_for(
                self.session._process_utterance_turn(_pcm(), 0.0),
                timeout=5)
            await asyncio.sleep(0.1)
            self.assertTrue(first.done())
            self.assertIn(("assistant", "Stopped."), self.echoes)
            self.assertIn("Stopped.", self.spoken)
        finally:
            first.cancel()
            await asyncio.sleep(0)

    async def test_send_text_stop_cancels_stuck_respond(self):
        self._text = "open notepad"
        first = asyncio.create_task(
            self.session._process_utterance_turn(_pcm(), 0.0))
        self.session._turn_tasks.add(first)
        first.add_done_callback(self.session._turn_tasks.discard)
        try:
            await asyncio.wait_for(self.respond_started.wait(), timeout=5)
            result = await asyncio.wait_for(
                self.session.send_text("stop"), timeout=5)
            await asyncio.sleep(0.1)
            self.assertEqual(result, {"status": "accepted"})
            self.assertTrue(first.done())
            self.assertIn(("assistant", "Stopped."), self.echoes)
        finally:
            first.cancel()
            await asyncio.sleep(0)


class _GroqBase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from core.voice import cloud_text_lifecycle as _life
        self._life = _life
        self._patch_memory = mock.patch.object(
            _life.memory_store, "log_message", return_value=None)
        self._patch_memory.start()
        self.addCleanup(self._patch_memory.stop)
        self._patch_notes = mock.patch.object(
            _life, "note_session_turn", return_value=None)
        self._patch_notes.start()
        self.addCleanup(self._patch_notes.stop)
        self._patch_detector = mock.patch.object(
            _life, "_consult_turn_detector", return_value=None)
        self._patch_detector.start()
        self.addCleanup(self._patch_detector.stop)
        self.clock = _Clock()
        from core.voice.cloud_text_lifecycle import GroqSessionLifecycleMixin
        self.session = GroqSessionLifecycleMixin.__new__(
            GroqSessionLifecycleMixin)
        self.session._turn_lock = asyncio.Lock()
        self.session._turn_timer = None
        self.session._turn_tasks = set()
        self.session._speaking = False
        self.session._speech_helper = None
        self.session._audio_manager = None
        self.session._session_started_at = self.clock.at
        self.session._turn_directedness = DirectednessGate(
            now_fn=self.clock)
        self.session._turn_directedness.note_directed_turn_ended(
            now=self.clock.at)
        self.clock.at = 1005.0
        self.session._transcribe = lambda pcm: self._text
        self.session._last_stt_error = None
        self.session._last_reported_stt_error = None
        self.session._last_hearing = "uncertain"
        self.brain_turns = []
        self.brain_started = asyncio.Event()
        self.echoes = []
        self.statuses = []
        self.spoken = []

        async def _brain(text):
            self.brain_turns.append(text)
            self.brain_started.set()
            await asyncio.sleep(3600)

        self.session._brain_turn = _brain
        self.session.on_transcript = lambda role, text: self.echoes.append(
            (role, text))
        self.session._notify_status = lambda status: self.statuses.append(
            status)

        async def _speak(text):
            self.spoken.append(text)

        self.session._speak = _speak
        self._text = "what's the time"


class GroqDeadWhisperTests(_GroqBase):
    async def test_dead_whisper_reports_plainly_once(self):
        self._text = ""
        self.session._last_stt_error = "Whisper model failed to load: boom"
        await self.session._process_utterance_turn(_pcm(), 0.0)
        await self.session._process_utterance_turn(_pcm(), 0.0)
        reported = [text for role, text in self.echoes
                    if role == "assistant"]
        self.assertEqual(len(reported), 1)
        self.assertIn("speech recognition", reported[0])
        self.assertIn("boom", reported[0])
        self.assertIn("LISTENING", self.statuses)

    async def test_empty_transcription_without_error_stays_silent(self):
        self._text = ""
        self.session._last_stt_error = None
        await self.session._process_utterance_turn(_pcm(), 0.0)
        self.assertEqual(self.echoes, [])


class GroqStopTests(_GroqBase):
    async def test_stop_cancels_stuck_brain_turn(self):
        self._text = "open notepad"
        first = asyncio.create_task(
            self.session._process_utterance_turn(_pcm(), 0.0))
        self.session._turn_tasks.add(first)
        first.add_done_callback(self.session._turn_tasks.discard)
        try:
            await asyncio.wait_for(self.brain_started.wait(), timeout=5)
            self._text = "stop"
            await asyncio.wait_for(
                self.session._process_utterance_turn(_pcm(), 0.0),
                timeout=5)
            await asyncio.sleep(0.1)
            self.assertTrue(first.done())
            self.assertIn(("assistant", "Stopped."), self.echoes)
            self.assertIn("Stopped.", self.spoken)
        finally:
            first.cancel()
            await asyncio.sleep(0)
