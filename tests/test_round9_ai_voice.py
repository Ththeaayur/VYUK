import collections
import queue
import sys
import threading
import time
import types
import unittest
from pathlib import Path

import numpy as np

TREE_ROOT = Path(__file__).resolve().parent.parent
if str(TREE_ROOT) not in sys.path:
    sys.path.insert(0, str(TREE_ROOT))

try:
    import sounddevice
except Exception:
    sounddevice = types.ModuleType("sounddevice")
    sys.modules["sounddevice"] = sounddevice

from core import permission_grants as pg
from core.desktop import kokoro_isolate as ki
from core.voice import audio as audio_mod
from core.voice import audio_devices_mic as mic_mod
from core.voice import wake_word as wake_mod


class FakeStream:
    instances = []
    on_construct = None

    def __init__(self, *args, **kwargs):
        self.kwargs = kwargs
        self.started = False
        self.closed = False
        self.on_stop = None
        FakeStream.instances.append(self)
        if FakeStream.on_construct is not None:
            FakeStream.on_construct(self)

    def start(self):
        self.started = True

    def stop(self):
        self.started = False
        if self.on_stop is not None:
            self.on_stop()

    def close(self):
        self.closed = True


def fake_query_devices(kind=None):
    devices = [
        {"name": "Fake Mic", "max_input_channels": 2,
         "max_output_channels": 0},
        {"name": "Other Mic", "max_input_channels": 2,
         "max_output_channels": 0},
        {"name": "Fake Speaker", "max_input_channels": 0,
         "max_output_channels": 2},
    ]
    if kind == "input":
        return {"name": "Fake Mic"}
    if kind == "output":
        return {"name": "Fake Speaker"}
    return devices


class AudioRaceTests(unittest.TestCase):
    def setUp(self):
        self.sd = audio_mod.sd
        self.saved = {}
        for name in ("InputStream", "OutputStream", "query_devices",
                     "default"):
            self.saved[name] = getattr(self.sd, name, None)
        self.sd.InputStream = FakeStream
        self.sd.OutputStream = FakeStream
        self.sd.query_devices = fake_query_devices
        self.sd.default = types.SimpleNamespace(device=(0, 2))
        self.saved_tick = mic_mod._MIC_WATCHDOG_TICK_S
        mic_mod._MIC_WATCHDOG_TICK_S = 30.0
        FakeStream.instances.clear()
        FakeStream.on_construct = None
        pg.grant_session_only("microphone")
        self.managers = []

    def tearDown(self):
        for manager in self.managers:
            try:
                manager.stop()
            except Exception:
                pass
        FakeStream.on_construct = None
        mic_mod._MIC_WATCHDOG_TICK_S = self.saved_tick
        for name, value in self.saved.items():
            if value is None:
                if hasattr(self.sd, name):
                    delattr(self.sd, name)
            else:
                setattr(self.sd, name, value)
        pg.clear_session_grants()

    def make_manager(self):
        manager = audio_mod.AudioManager()
        self.managers.append(manager)
        return manager

    def test_concurrent_start_opens_one_input(self):
        manager = self.make_manager()
        entered = threading.Event()
        release = threading.Event()
        calls = []

        def on_construct(stream):
            calls.append(stream)
            entered.set()
            release.wait(5)

        FakeStream.on_construct = on_construct
        first = threading.Thread(target=manager.start, daemon=True)
        first.start()
        self.assertTrue(entered.wait(5))
        second = threading.Thread(target=manager.start, daemon=True)
        second.start()
        release.set()
        first.join(5)
        second.join(5)
        self.assertFalse(first.is_alive())
        self.assertFalse(second.is_alive())
        inputs = [s for s in FakeStream.instances
                  if s.kwargs.get("callback") == manager._mic_callback]
        self.assertEqual(len(inputs), 1)
        self.assertIs(manager._in_stream, inputs[0])

    def test_device_switch_reopen_cannot_resurrect_after_stop(self):
        manager = self.make_manager()
        manager.start()
        self.assertIsNotNone(manager._in_stream)
        real_start = manager.start
        entered = threading.Event()
        release = threading.Event()

        def blocking_start():
            entered.set()
            release.wait(5)
            return real_start()

        manager.start = blocking_start
        reopen = threading.Thread(
            target=manager._reopen_for_device_switch, daemon=True)
        reopen.start()
        self.assertTrue(entered.wait(5))
        stopped = threading.Event()

        def user_stop():
            manager.stop()
            stopped.set()

        stopper = threading.Thread(target=user_stop, daemon=True)
        stopper.start()
        stopped.wait(0.5)
        release.set()
        reopen.join(5)
        stopper.join(5)
        self.assertFalse(reopen.is_alive())
        self.assertFalse(stopper.is_alive())
        self.assertIsNone(manager._in_stream)
        self.assertFalse(manager.is_recording)

    def test_silence_guard_cannot_close_newer_stream(self):
        manager = self.make_manager()
        manager.start()
        old_stream = manager._in_stream
        manager._input_opened_at = time.monotonic() - 100.0
        manager._last_nonzero_at = None
        entered = threading.Event()
        release = threading.Event()
        real_query = self.sd.query_devices

        def blocking_query(kind=None):
            entered.set()
            release.wait(5)
            return real_query(kind=kind)

        self.sd.query_devices = blocking_query
        guard = threading.Thread(
            target=manager._silence_guard_fired,
            args=(old_stream, 1), daemon=True)
        guard.start()
        self.assertTrue(entered.wait(5))
        self.sd.query_devices = real_query
        user_stream = []
        user_done = threading.Event()

        def user_restart():
            manager.stop()
            manager.start()
            user_stream.append(manager._in_stream)
            user_done.set()

        user = threading.Thread(target=user_restart, daemon=True)
        user.start()
        user_done.wait(0.5)
        release.set()
        guard.join(5)
        user.join(5)
        self.assertFalse(guard.is_alive())
        self.assertFalse(user.is_alive())
        self.assertEqual(len(user_stream), 1)
        self.assertIs(manager._in_stream, user_stream[0])
        self.assertFalse(user_stream[0].closed)

    def test_output_retry_double_open_leaks_no_stream(self):
        manager = self.make_manager()
        entered = []
        release = threading.Event()
        both_entered = threading.Event()

        def on_construct(stream):
            entered.append(stream)
            if len(entered) >= 2:
                both_entered.set()
            release.wait(5)

        FakeStream.on_construct = on_construct
        results = []
        threads = [
            threading.Thread(
                target=lambda: results.append(
                    manager._try_open_output()), daemon=True)
            for _ in range(2)]
        for thread in threads:
            thread.start()
        both_entered.wait(0.5)
        release.set()
        for thread in threads:
            thread.join(5)
        self.assertEqual(results, [True, True])
        self.assertEqual(len(FakeStream.instances), 1)
        self.assertIs(manager._out_stream, FakeStream.instances[0])

    def test_watchdog_retry_cannot_resurrect_after_stop(self):
        manager = self.make_manager()
        mic_mod._MIC_WATCHDOG_TICK_S = 0.01
        manager._in_stream = None
        manager._open_error = "boom"
        manager._open_error_at = time.monotonic() - 100.0
        manager._mic_watchdog_gen = 1
        manager._mic_watchdog_stop.clear()
        real_start = manager.start
        entered = threading.Event()
        release = threading.Event()

        def blocking_start():
            entered.set()
            release.wait(5)
            return real_start()

        manager.start = blocking_start
        watchdog = threading.Thread(
            target=manager._mic_watchdog_loop, args=(1,), daemon=True)
        watchdog.start()
        self.assertTrue(entered.wait(5))
        stopped = threading.Event()

        def user_stop():
            manager.stop()
            stopped.set()

        stopper = threading.Thread(target=user_stop, daemon=True)
        stopper.start()
        stopped.wait(0.5)
        release.set()
        stopper.join(5)
        watchdog.join(5)
        self.assertFalse(stopper.is_alive())
        self.assertIsNone(manager._in_stream)
        self.assertFalse(manager.is_recording)

    def test_watchdog_stop_event_is_per_generation(self):
        manager = self.make_manager()
        manager.start()
        first_event = manager._mic_watchdog_stop
        first_thread = manager._mic_watchdog_thread
        manager.stop()
        self.assertTrue(first_event.is_set())
        manager.start()
        self.assertIsNot(manager._mic_watchdog_stop, first_event)
        self.assertTrue(first_event.is_set())
        self.assertFalse(manager._mic_watchdog_stop.is_set())
        self.assertIsNot(manager._mic_watchdog_thread, first_thread)

    def test_concurrent_ensure_watchdog_spawns_one(self):
        manager = self.make_manager()
        created = []
        entered = []
        release = threading.Event()
        both_entered = threading.Event()
        real_thread = threading.Thread

        class FakeThread:
            def __init__(self, *args, **kwargs):
                entered.append(self)
                if len(entered) >= 2:
                    both_entered.set()
                release.wait(5)
                created.append(self)
                self.alive = False

            def start(self):
                self.alive = True

            def is_alive(self):
                return self.alive

        mic_mod.threading.Thread = FakeThread
        try:
            threads = [
                real_thread(target=manager._ensure_mic_watchdog,
                            daemon=True)
                for _ in range(2)]
            for thread in threads:
                thread.start()
            both_entered.wait(0.5)
            release.set()
            for thread in threads:
                thread.join(5)
        finally:
            mic_mod.threading.Thread = real_thread
        self.assertEqual(len(created), 1)

    def test_stop_streams_does_not_close_replacement(self):
        manager = self.make_manager()
        old = FakeStream()
        new = FakeStream()
        manager._in_stream = old
        manager._out_stream = None
        old.on_stop = lambda: setattr(manager, "_in_stream", new)
        manager._stop_streams()
        self.assertTrue(old.closed)
        self.assertFalse(new.closed)
        self.assertIs(manager._in_stream, new)


class FakeAliveThread:
    def __init__(self):
        self.alive = True
        self.joins = []

    def is_alive(self):
        return self.alive

    def join(self, timeout=None):
        self.joins.append(timeout)


class WakeRaceTests(unittest.TestCase):
    def make_detector(self):
        detector = wake_mod.WakeWordDetector(wake_words=["via oak"])
        detector._arm_custom_model = lambda: None
        return detector

    def test_start_after_join_timeout_spawns_no_second_loop(self):
        detector = self.make_detector()
        old = FakeAliveThread()
        detector._thread = old
        detector._running = False
        spawned = []
        detector._detection_loop = lambda gen=None: spawned.append(gen)
        detector.start(types.SimpleNamespace())
        self.assertEqual(spawned, [])
        self.assertFalse(detector._running)
        self.assertIs(detector._thread, old)

    def test_stop_keeps_handle_to_live_thread(self):
        detector = self.make_detector()
        old = FakeAliveThread()
        detector._thread = old
        detector._running = True
        detector.stop()
        self.assertFalse(detector._running)
        self.assertIs(detector._thread, old)

    def test_stale_generation_cannot_fire_after_stop(self):
        detector = self.make_detector()
        detector.enabled = True
        detector._running = True
        detector._wake_gen = 1
        chunks = [np.zeros(4, dtype=np.int16),
                  np.ones(4, dtype=np.int16)]
        calls = []

        def get_recent(seconds=2.5):
            calls.append(1)
            return chunks[:1] if len(calls) == 1 else list(chunks)

        detector._audio_manager = types.SimpleNamespace(
            get_recent_mic_audio=get_recent, sample_rate_in=16000,
            mic_level=0.0)
        entered = threading.Event()
        release = threading.Event()

        class Spotter:
            def accept(self, pcm):
                entered.set()
                release.wait(5)
                return "via oak"

            def reset(self):
                pass

        detector._arm_spotter = lambda: Spotter()
        fired = []
        detector.on_wake = lambda: fired.append(1)
        loop = threading.Thread(
            target=detector._detection_loop, args=(1,), daemon=True)
        detector._thread = loop
        loop.start()
        self.assertTrue(entered.wait(5))
        stopper = threading.Thread(target=detector.stop, daemon=True)
        stopper.start()
        stopper.join(5)
        release.set()
        loop.join(5)
        self.assertFalse(loop.is_alive())
        self.assertEqual(fired, [])

    def test_post_wake_take_hands_out_chunks_once(self):
        detector = self.make_detector()
        chunks = [np.array([1], dtype=np.int16),
                  np.array([2], dtype=np.int16),
                  np.array([3], dtype=np.int16)]
        detector._audio_manager = types.SimpleNamespace(
            get_recent_mic_audio=lambda seconds=2.5: list(chunks))
        detector._note_wake_fire(chunks[0])
        real_discard = detector.discard_post_wake
        entered = threading.Event()
        release = threading.Event()
        state = {"blocked": False}

        def blocking_discard():
            if not state["blocked"]:
                state["blocked"] = True
                entered.set()
                release.wait(5)
            return real_discard()

        detector.discard_post_wake = blocking_discard
        results = []
        first = threading.Thread(
            target=lambda: results.append(detector.take_post_wake_pcm()),
            daemon=True)
        first.start()
        self.assertTrue(entered.wait(5))
        second_done = threading.Event()

        def second_take():
            results.append(detector.take_post_wake_pcm())
            second_done.set()

        second = threading.Thread(target=second_take, daemon=True)
        second.start()
        second_done.wait(0.5)
        release.set()
        first.join(5)
        second.join(5)
        nonempty = [result for result in results if result]
        self.assertEqual(len(nonempty), 1)
        self.assertEqual(len(nonempty[0]), 2)

    def test_post_wake_note_survives_concurrent_take(self):
        detector = self.make_detector()
        chunks = [np.array([1], dtype=np.int16),
                  np.array([2], dtype=np.int16),
                  np.array([3], dtype=np.int16),
                  np.array([4], dtype=np.int16)]
        detector._audio_manager = types.SimpleNamespace(
            get_recent_mic_audio=lambda seconds=2.5: list(chunks))
        detector._note_wake_fire(chunks[0])
        real_discard = detector.discard_post_wake
        entered = threading.Event()
        release = threading.Event()
        state = {"blocked": False}

        def blocking_discard():
            if not state["blocked"]:
                state["blocked"] = True
                entered.set()
                release.wait(5)
            return real_discard()

        detector.discard_post_wake = blocking_discard
        take = threading.Thread(
            target=detector.take_post_wake_pcm, daemon=True)
        take.start()
        self.assertTrue(entered.wait(5))
        noted = threading.Event()

        def note():
            detector._note_wake_fire(chunks[2])
            noted.set()

        noter = threading.Thread(target=note, daemon=True)
        noter.start()
        noted.wait(0.5)
        release.set()
        take.join(5)
        noter.join(5)
        detector.discard_post_wake = real_discard
        result = detector.take_post_wake_pcm()
        self.assertEqual(len(result), 1)
        self.assertEqual(
            np.frombuffer(result[0], dtype=np.int16).tolist(), [4])


class FakeHandle:
    def __init__(self, on_close=None):
        self.on_close = on_close
        self.closed = False
        self.written = []

    def write(self, text):
        self.written.append(text)

    def flush(self):
        pass

    def close(self):
        if self.on_close is not None:
            self.on_close()
        self.closed = True


class FakeProc:
    def __init__(self, stdin=None):
        self.stdin = stdin or FakeHandle()
        self.stdout = FakeHandle()
        self.stderr = FakeHandle()
        self.killed = False
        self.dead = False

    def poll(self):
        return 0 if self.dead else None

    def kill(self):
        self.killed = True
        self.dead = True

    def wait(self, timeout=None):
        self.dead = True
        return 0


class KokoroRaceTests(unittest.TestCase):
    def request(self):
        return {"text": "hello", "voice": "v", "lang": "en",
                "speed": 1.0, "model_path": "m", "voices_path": "b"}

    def test_close_cannot_kill_respawned_child(self):
        child = ki.KokoroChild()
        entered = threading.Event()
        release = threading.Event()

        close_calls = []

        def blocking_close():
            close_calls.append(1)
            if len(close_calls) == 1:
                entered.set()
                release.wait(5)

        first = FakeProc(stdin=FakeHandle(on_close=blocking_close))
        child._proc = first
        closer = threading.Thread(target=child.close, daemon=True)
        closer.start()
        self.assertTrue(entered.wait(5))
        child.reset()
        second = FakeProc()
        child._proc = second
        release.set()
        closer.join(5)
        self.assertFalse(closer.is_alive())
        self.assertFalse(second.killed)
        self.assertIs(child._proc, second)

    def test_failed_synthesize_cannot_kill_respawned_child(self):
        child = ki.KokoroChild()
        first = FakeProc()
        child._proc = first
        child._responses = queue.Queue()
        child._spawn = lambda: None
        results = []
        worker = threading.Thread(
            target=lambda: results.append(
                child.synthesize(self.request())), daemon=True)
        worker.start()
        deadline = time.monotonic() + 5
        while not first.stdin.written and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(first.stdin.written)
        responses = child._responses
        child.reset()
        second = FakeProc()
        child._proc = second
        child._responses = queue.Queue()
        responses.put("not json\n")
        worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(len(results), 1)
        self.assertFalse(results[0]["ok"])
        self.assertFalse(second.killed)
        self.assertIs(child._proc, second)

    def test_stderr_tail_survives_concurrent_append(self):
        class MutatingDeque(collections.deque):
            def __init__(self):
                super().__init__(["first", "second"], maxlen=50)
                self.mutated = False

            def __iter__(self):
                iterator = super().__iter__()
                yield next(iterator)
                if not self.mutated:
                    self.mutated = True
                    self.append("third")
                yield from iterator

        child = ki.KokoroChild()
        child._stderr_lines = MutatingDeque()
        tail = child._stderr_tail()
        self.assertIn("first", tail)

    def test_response_queue_is_bounded(self):
        child = ki.KokoroChild()
        self.assertGreater(child._responses.maxsize, 0)
        self.assertLessEqual(child._responses.maxsize, 16)

    def test_line_reader_stops_when_queue_full(self):
        lines = {"count": 0}

        class EndlessStream:
            def readline(self, limit):
                lines["count"] += 1
                return "line\n"

        out = queue.Queue(maxsize=2)
        reader = ki._LineReader(EndlessStream(), out)
        reader.start()
        reader.join(2)
        self.assertFalse(reader.is_alive())
        self.assertLessEqual(out.qsize(), 2)


if __name__ == "__main__":
    unittest.main()
