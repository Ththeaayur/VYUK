from __future__ import annotations

import asyncio
import json
import os
import pathlib
import sys
import tempfile
import threading
import types
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import failsafe as fs
from core import session_epoch
from core.brain import brain_session_core as bsc
from core.brain.brain import BrainSession
from core.funnel import tool_cancel as tc
from core.provider_identity import Engine


class _FakeReleaser:
    def __init__(self):
        self.released = []

    def release(self, obj):
        self.released.append(obj)


class _FailsafeBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        fs.stop()
        fs.configure(
            poll_s=0.01,
            stop_flag_path=pathlib.Path(self._tmp.name) / "absent.flag")
        fs.reset()
        fs.clear_pressed_registry()
        self.mouse = _FakeReleaser()
        self.keyboard = _FakeReleaser()
        fs.set_input_backend(mouse=self.mouse, keyboard=self.keyboard)
        fs.set_trip_callback(None)
        self.addCleanup(self._restore)

    def _restore(self):
        fs.stop()
        fs.set_trip_callback(None)
        fs.clear_pressed_registry()
        fs.reset()
        for call in tc.live_calls():
            tc.unregister_live_call(call["handle"])


class TripEpochTests(_FailsafeBase):
    def test_trip_bumps_session_epoch(self):
        stamp = session_epoch.current_epoch()
        fs.trip_now("round9 probe")
        self.assertTrue(fs.tripped())
        self.assertNotEqual(session_epoch.current_epoch(), stamp)

    def test_token_registered_after_trip_is_cancelled(self):
        tc.ensure_trip_cancels_live_calls()
        fs.trip_now("round9 probe")
        token = tc.CancellationToken()
        handle = tc.register_live_call(token, "run_command")
        self.addCleanup(tc.unregister_live_call, handle)
        self.assertTrue(token.cancelled)
        self.assertEqual(token.cancelled_by, "stop")

    def test_read_token_registered_after_trip_is_not_cancelled(self):
        tc.ensure_trip_cancels_live_calls()
        fs.trip_now("round9 probe")
        token = tc.CancellationToken()
        handle = tc.register_live_call(
            token, "get_time", cancel_if_tripped=False)
        self.addCleanup(tc.unregister_live_call, handle)
        self.assertFalse(token.cancelled)


class TripResetRaceTests(_FailsafeBase):
    def test_stale_trip_does_not_release_or_cancel_next_epoch(self):
        tc.ensure_trip_cancels_live_calls()
        entered = threading.Event()
        release = threading.Event()
        original = fs._release_inputs

        def blocking_release(*args, **kwargs):
            entered.set()
            release.wait(5)
            return original(*args, **kwargs)

        fs.note_input_pressed("key", "ctrl", "ctrl")
        with mock.patch.object(fs, "_release_inputs", blocking_release):
            tripper = threading.Thread(
                target=fs.trip_now, args=("round9 stale",))
            tripper.start()
            self.assertTrue(entered.wait(5))
            self.assertTrue(fs.reset())
            fs.note_input_pressed("key", "shift", "shift")
            token = tc.CancellationToken()
            handle = tc.register_live_call(token, "run_command")
            release.set()
            tripper.join(5)
        self.addCleanup(tc.unregister_live_call, handle)
        self.assertFalse(tripper.is_alive())
        self.assertIn("ctrl", self.keyboard.released)
        self.assertNotIn("shift", self.keyboard.released)
        self.assertEqual(fs.tracked_pressed(), [("key", "shift")])
        self.assertFalse(token.cancelled)

    def test_pressed_registry_refcounts_overlapping_holds(self):
        fs.note_input_pressed("key", "ctrl", "ctrl")
        fs.note_input_pressed("key", "ctrl", "ctrl")
        fs.note_input_released("key", "ctrl")
        self.assertEqual(fs.tracked_pressed(), [("key", "ctrl")])
        fs.trip_now("round9 refcount")
        self.assertEqual(self.keyboard.released, ["ctrl"])

    def test_stale_monitor_iteration_does_not_trip_after_reset(self):
        calls = {"count": 0}
        entered = threading.Event()
        release = threading.Event()

        class _Flag:
            def exists(self):
                calls["count"] += 1
                if calls["count"] == 1:
                    entered.set()
                    release.wait(5)
                    return True
                return False

            def __str__(self):
                return "round9-flag"

        fs._stop_flag_path = _Flag()
        fs._stop_event.clear()
        gen = fs._gen
        monitor = threading.Thread(
            target=fs._monitor_loop, args=(gen,), daemon=True)
        monitor.start()
        self.assertTrue(entered.wait(5))
        fs.stop()
        self.assertTrue(fs.reset())
        release.set()
        monitor.join(5)
        self.assertFalse(fs.tripped())


class _FakeInner:
    def __init__(self, engine=Engine.LOCAL, connected=False):
        self.engine = engine
        self.connected_model = None
        self.is_connected = connected
        self.started = False
        self.stopped = False
        self.on_status_change = None
        self.on_transcript = None
        self.on_transcript_chunk = None
        self.on_audio_data = None
        self.on_tool_call = None

    def stop(self):
        self.stopped = True
        self.is_connected = False

    def release_model(self):
        return None

    async def start(self, audio_manager):
        self.started = True
        self.is_connected = True


class _BrainBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.proxy = BrainSession()
        self.proxy._quota_state_path = (
            pathlib.Path(self._tmp.name) / "blocked.json")
        self.proxy._offline_probe = lambda: False
        self.proxy._engine = Engine.GEMINI
        self.proxy._requested_provider = "gemini"
        self.emitted = []
        self.proxy.on_status_change = self.emitted.append
        self.cloud = _FakeInner(engine=Engine.GEMINI, connected=False)
        self.proxy._bind(self.cloud)
        self.proxy._forward_status("ERROR: connect failed")
        self.emitted.clear()


class BrainFallbackRaceTests(_BrainBase):
    def test_stop_during_fallback_notice_prevents_local_start(self):
        local = _FakeInner()

        def on_status(status):
            self.emitted.append(status)
            if status.startswith("FALLBACK:"):
                self.proxy.stop()

        self.proxy.on_status_change = on_status
        asyncio.run(
            self.proxy._maybe_fallback_to_local(None, prepared=local))
        self.assertFalse(local.started)
        self.assertFalse(local.is_connected)

    def test_stop_during_local_start_leaves_local_stopped(self):
        entered = threading.Event()
        release = threading.Event()
        local = _FakeInner()

        async def blocking_start(audio_manager):
            local.started = True
            entered.set()
            while not release.is_set():
                await asyncio.sleep(0.001)
            local.is_connected = True

        local.start = blocking_start
        runner = threading.Thread(
            target=lambda: asyncio.run(
                self.proxy._maybe_fallback_to_local(
                    None, prepared=local)))
        runner.start()
        self.assertTrue(entered.wait(5))
        self.proxy.stop()
        release.set()
        runner.join(5)
        self.assertFalse(runner.is_alive())
        self.assertTrue(local.stopped)
        self.assertFalse(local.is_connected)

    def test_armed_start_aborts_when_stop_lands_first(self):
        arm = self.proxy.arm_start()
        self.proxy.stop()
        built = []
        self.proxy._build_local_inner = lambda: built.append(1)
        asyncio.run(self.proxy.start(None, _arm_gen=arm))
        self.assertEqual(built, [])

    def test_status_forwarding_is_ordered(self):
        delivered = []
        first_entered = threading.Event()
        release_first = threading.Event()
        second_delivered = threading.Event()

        def on_status(status):
            if status == "FIRST":
                first_entered.set()
                release_first.wait(5)
            delivered.append(status)
            if status == "SECOND":
                second_delivered.set()

        self.proxy.on_status_change = on_status
        first = threading.Thread(
            target=self.proxy._forward_status, args=("FIRST",))
        first.start()
        self.assertTrue(first_entered.wait(5))
        second = threading.Thread(
            target=self.proxy._forward_status, args=("SECOND",))
        second.start()
        second_delivered.wait(1)
        release_first.set()
        first.join(5)
        second.join(5)
        self.assertEqual(delivered, ["FIRST", "SECOND"])

    def test_quota_day_map_concurrent_provider_writes_both_survive(self):
        path = pathlib.Path(self._tmp.name) / "quota.json"
        barrier = threading.Barrier(2)

        def slow_save(target, data, expect=None):
            try:
                barrier.wait(1)
            except threading.BrokenBarrierError:
                pass
            pathlib.Path(target).write_text(
                json.dumps(data), encoding="utf-8")

        results = {}
        with mock.patch.object(
                bsc.store_base, "save_json_store", slow_save):
            threads = [
                threading.Thread(
                    target=lambda p=provider: results.__setitem__(
                        p, bsc._write_quota_blocked_day(
                            "2026-12-16", path, provider=p)))
                for provider in ("gemini", "groq")
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(5)
        raw = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(
            raw.get("providers"),
            {"gemini": "2026-12-16", "groq": "2026-12-16"})


def _load_worker_module():
    if "voice_assistant" not in sys.modules:
        pkg = types.ModuleType("voice_assistant")
        pkg.__path__ = [str(ROOT)]
        sys.modules["voice_assistant"] = pkg
    for name, sub in (("voice_assistant.core", "core"),
                      ("voice_assistant.gui", "gui")):
        if name not in sys.modules:
            mod = types.ModuleType(name)
            mod.__path__ = [str(ROOT / sub)]
            sys.modules[name] = mod
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    if QApplication.instance() is None:
        _load_worker_module.app = QApplication(sys.argv)
    from voice_assistant.gui import window_widgets_shell as mod

    return mod


class _FakeBrain:
    def __init__(self):
        self.on_status_change = None
        self.on_transcript = None
        self.on_transcript_chunk = None
        self.on_audio_data = None
        self.on_tool_call = None
        self.connected = False
        self.starts = 0
        self.stops = 0
        self._stop_gen = 0
        self.start_entered = threading.Event()
        self.release_start = threading.Event()

    def arm_start(self):
        return self._stop_gen

    def stop(self):
        self.stops += 1
        self._stop_gen += 1
        self.connected = False

    def start(self, audio_manager, _arm_gen=None):
        self.start_entered.set()
        self.release_start.wait(5)

        async def run():
            if _arm_gen is not None and _arm_gen != self._stop_gen:
                return
            self.starts += 1
            self.connected = True

        return run()


class BackendWorkerRaceTests(unittest.TestCase):
    def test_disconnect_after_claim_before_start_never_connects(self):
        mod = _load_worker_module()
        session = _FakeBrain()
        with mock.patch.object(mod, "live_session", session):
            worker = mod.BackendWorker(mod.BridgeSignals())
            worker.start()
            self.assertTrue(session.start_entered.wait(5))
            worker.stop()
            session.release_start.set()
            worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(session.starts, 0)
        self.assertFalse(session.connected)


if __name__ == "__main__":
    unittest.main()
