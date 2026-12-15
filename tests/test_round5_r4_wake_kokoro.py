import asyncio
import contextlib
import queue
import sys
import threading
import time
import unittest
from unittest import mock

import numpy as np

from core.desktop import kokoro_isolate as _isolate
from core.voice import local_assets
from core.voice.audio import AudioManager
from core.voice.local_client import LocalLiveSession
from core.voice.wake_word import WakeWordDetector


def _manager():
    manager = object.__new__(AudioManager)
    manager.mic_queue = queue.Queue(maxsize=4)
    manager._mic_consumer_active = False
    manager.mic_drop_count = 0
    return manager


class TestWakeConnectPreservation(unittest.TestCase):
    def test_reassert_active_preserves_connect_audio(self):
        manager = _manager()
        manager.mic_queue.put_nowait(b"stale")
        manager.set_mic_consumer_active(True)
        self.assertEqual(manager.mic_queue.qsize(), 0)
        manager.mic_queue.put_nowait(b"open")
        manager.mic_queue.put_nowait(b"chrome")
        manager.mic_drop_count = 2
        manager.set_mic_consumer_active(True)
        self.assertEqual(
            [manager.mic_queue.get_nowait() for _ in range(2)],
            [b"open", b"chrome"])
        self.assertEqual(manager.mic_drop_count, 2)

    def test_disconnect_transition_clears(self):
        manager = _manager()
        manager.set_mic_consumer_active(True)
        manager.mic_queue.put_nowait(b"command")
        manager.set_mic_consumer_active(False)
        self.assertEqual(manager.mic_queue.qsize(), 0)
        manager.set_mic_consumer_active(False)
        self.assertEqual(manager.mic_queue.qsize(), 0)

    def test_prepend_order_and_bound(self):
        manager = _manager()
        manager.mic_queue.put_nowait(b"live")
        kept = manager.prepend_mic_chunks([b"a", b"b", b"c", b"d"])
        self.assertEqual(kept, 3)
        self.assertEqual(
            [manager.mic_queue.get_nowait() for _ in range(4)],
            [b"b", b"c", b"d", b"live"])
        self.assertEqual(manager.prepend_mic_chunks([]), 0)

    def test_stop_clears_queue_and_consumer(self):
        manager = _manager()
        manager._mic_watchdog_gen = 0
        manager._mic_watchdog_stop = threading.Event()
        manager._open_error = "x"
        manager._open_error_at = 1.0
        manager._open_retries = 1
        manager._output_error = "y"
        manager._output_error_at = 1.0
        manager._in_stream = None
        manager._out_stream = None
        manager.is_recording = True
        manager.set_mic_consumer_active(True)
        manager.mic_queue.put_nowait(b"command")
        manager.stop()
        self.assertEqual(manager.mic_queue.qsize(), 0)
        self.assertFalse(manager._mic_consumer_active)


class _Ring:
    def __init__(self, chunks):
        self.chunks = chunks

    def get_recent_mic_audio(self, seconds=2.0):
        return list(self.chunks)


class TestPostWakeRingHandoff(unittest.TestCase):
    def _detector(self, chunks):
        detector = WakeWordDetector(wake_words=["via oak"])
        detector._audio_manager = _Ring(chunks)
        return detector

    def test_only_post_marker_chunks_once(self):
        chunks = [np.array([value], dtype=np.int16)
                  for value in (1, 2, 3, 4)]
        detector = self._detector(chunks)
        detector._note_wake_fire(chunks[1])
        chunks.append(np.array([5], dtype=np.int16))
        self.assertEqual(
            detector.take_post_wake_pcm(),
            [np.array([value], dtype=np.int16).tobytes()
             for value in (3, 4, 5)])
        self.assertEqual(detector.take_post_wake_pcm(), [])

    def test_expired_and_discarded_and_rolled_out(self):
        chunks = [np.array([1], dtype=np.int16),
                  np.array([2], dtype=np.int16)]
        detector = self._detector(chunks)
        detector._note_wake_fire(chunks[0])
        detector._post_wake_at = time.monotonic() - 10.0
        self.assertEqual(detector.take_post_wake_pcm(), [])
        detector._note_wake_fire(chunks[0])
        detector.discard_post_wake()
        self.assertEqual(detector.take_post_wake_pcm(), [])
        detector._note_wake_fire(np.array([9], dtype=np.int16))
        self.assertEqual(detector.take_post_wake_pcm(), [])
        detector._note_wake_fire(chunks[0])
        detector.stop()
        self.assertEqual(detector.take_post_wake_pcm(), [])


class _FakeChild:
    def __init__(self, fail_on=None):
        self.calls = []
        self.fail_on = fail_on

    def synthesize(self, request):
        self.calls.append(request["text"])
        if self.fail_on and self.fail_on in request["text"]:
            return {"ok": False, "reason": "fake failure"}
        samples = np.full(2400, 0.25, dtype=np.float32)
        return {"ok": True, "rate": 24000, "samples": samples}

    def close(self):
        pass


class TestKokoroSentenceStreaming(unittest.TestCase):
    def _session(self, child):
        stack = contextlib.ExitStack()
        stack.enter_context(mock.patch.object(
            local_assets, "kokoro_ready", lambda: True))
        stack.enter_context(mock.patch.object(
            _isolate, "probe_engine",
            lambda *a, **k: {"available": True,
                             "reason": "fake probe",
                             "python": sys.executable}))
        session = LocalLiveSession()
        session._kokoro_child = child
        session._speaking = True
        session._running = True
        return session, stack

    def test_multi_sentence_order_and_overlap(self):
        child = _FakeChild()
        session, stack = self._session(child)
        played = []
        second_started = asyncio.Event()
        real_synth = session._kokoro_synthesize

        def synth(text, speed_mult=1.0):
            pcm = real_synth(text, speed_mult)
            if "Second" in text:
                loop.call_soon_threadsafe(second_started.set)
            return pcm

        async def play(pcm, text_len=None):
            played.append(len(pcm))
            if len(played) == 1:
                await asyncio.wait_for(second_started.wait(), 5.0)

        session._kokoro_synthesize = synth
        session._play_pcm = play
        with stack:
            loop = asyncio.new_event_loop()
            try:
                result = loop.run_until_complete(
                    session._speak_kokoro(
                        "First sentence here. Second sentence here. "
                        "Third sentence here."))
            finally:
                loop.close()
        self.assertTrue(result)
        self.assertEqual(len(played), 3)
        self.assertEqual(
            child.calls,
            ["First sentence here.", "Second sentence here.",
             "Third sentence here."])

    def test_first_failure_returns_false(self):
        child = _FakeChild(fail_on="First")
        session, stack = self._session(child)
        played = []

        async def play(pcm, text_len=None):
            played.append(pcm)

        session._play_pcm = play
        with stack:
            result = asyncio.run(session._speak_kokoro(
                "First sentence here. Second sentence here."))
        self.assertFalse(result)
        self.assertEqual(played, [])

    def test_mid_failure_plays_partial_without_replay(self):
        child = _FakeChild(fail_on="Second")
        session, stack = self._session(child)
        played = []

        async def play(pcm, text_len=None):
            played.append(pcm)

        session._play_pcm = play
        with stack:
            result = asyncio.run(session._speak_kokoro(
                "First sentence here. Second sentence here. "
                "Third sentence here."))
        self.assertTrue(result)
        self.assertEqual(len(played), 1)
        self.assertNotIn("Third sentence here.", child.calls)

    def test_barge_stops_before_next_sentence(self):
        child = _FakeChild()
        session, stack = self._session(child)
        played = []

        async def play(pcm, text_len=None):
            played.append(pcm)
            session._speaking = False

        session._play_pcm = play
        with stack:
            result = asyncio.run(session._speak_kokoro(
                "First sentence here. Second sentence here. "
                "Third sentence here."))
        self.assertTrue(result)
        self.assertEqual(len(played), 1)


if __name__ == "__main__":
    unittest.main()
