import asyncio
import contextvars
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from core import failsafe
from core.async_executor import run_blocking, run_blocking_in_context
from core.voice import live_latency, local_client_guards
from core.voice import local_client_ollama as ollama_mod
from core.voice.local_client import LocalLiveSession


class RunBlockingInContextTests(unittest.TestCase):
    def test_contextvar_visible_in_worker(self):
        var = contextvars.ContextVar("fieldcheck_turn", default=None)
        var.set("turn-1")
        seen = asyncio.run(run_blocking_in_context(lambda: var.get()))
        self.assertEqual(seen, "turn-1")

    def test_plain_run_blocking_loses_contextvar(self):
        var = contextvars.ContextVar("fieldcheck_turn2", default=None)
        var.set("turn-1")
        seen = asyncio.run(run_blocking(lambda: var.get()))
        self.assertIsNone(seen)

    def test_loop_stays_responsive_during_slow_call(self):
        async def main():
            ticks = []
            stop = asyncio.Event()

            async def ticker():
                while not stop.is_set():
                    ticks.append(1)
                    await asyncio.sleep(0.05)

            task = asyncio.create_task(ticker())
            await run_blocking_in_context(time.sleep, 1.0)
            stop.set()
            await task
            return len(ticks)

        self.assertGreaterEqual(asyncio.run(main()), 10)

    def test_cancellation_propagates(self):
        async def main():
            task = asyncio.create_task(
                run_blocking_in_context(time.sleep, 5.0))
            await asyncio.sleep(0.2)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

        asyncio.run(main())


class _SlowBus:
    def __init__(self, test):
        self.test = test
        self.calls = []

    def execute(self, name, args):
        self.calls.append((name, dict(args)))
        self.test.marks.append(self.test.ticks)
        time.sleep(1.2)
        self.test.marks.append(self.test.ticks)
        return {"status": "success", "result": "music started"}

    def get_declarations(self):
        return []


class OllamaTurnResponsivenessTests(unittest.TestCase):
    def setUp(self):
        self.ticks = 0
        self.marks = []
        self.bus = _SlowBus(self)
        self._patch(ollama_mod, "tools", self.bus)
        self._patch(ollama_mod, "_memory_block",
                    lambda user_text: "")
        self._patch(ollama_mod, "_to_ollama_tools",
                    lambda *a, **k: [])
        self._patch(ollama_mod, "planner", SimpleNamespace(
            observe_tool_execution=lambda *a, **k: []))
        self._patch(ollama_mod, "note_session_turn",
                    lambda *a, **k: None)
        self._patch(ollama_mod, "memory_store", SimpleNamespace(
            log_message=lambda *a, **k: None))
        self._patch(local_client_guards, "local_system_prompt",
                    lambda: "SYS")
        self._patch(live_latency, "mark_turn_stage",
                    lambda *a, **k: None)

    def _patch(self, module, name, value):
        orig = getattr(module, name)
        setattr(module, name, value)
        self.addCleanup(setattr, module, name, orig)

    def _session(self):
        session = object.__new__(LocalLiveSession)
        session._history = []
        session._notify_status = lambda *a, **k: None
        session.on_tool_call = None
        session.on_transcript = lambda *a, **k: None
        session._take_ambient_block = lambda: ""
        session._take_continuity_day_block = lambda: ""
        session._previous_turn_action_note = lambda: ""
        session._record_turn_actions = lambda *a, **k: None

        async def _noop(*a, **k):
            return None

        session._speak = _noop
        replies = [
            {"message": {"tool_calls": [
                {"function": {"name": "fake_tool",
                              "arguments": {}}}]}},
            {"message": {"content": "done"}},
        ]

        def _fake_chat(messages, tools):
            return replies.pop(0)

        session._ollama_chat = _fake_chat
        return session

    def test_loop_ticks_while_tool_executes(self):
        session = self._session()

        async def main():
            stop = asyncio.Event()

            async def ticker():
                while not stop.is_set():
                    self.ticks += 1
                    await asyncio.sleep(0.05)

            task = asyncio.create_task(ticker())
            await session._brain_turn_ollama("play some music")
            stop.set()
            await task

        asyncio.run(main())
        self.assertEqual(len(self.bus.calls), 1)
        self.assertEqual(len(self.marks), 2)
        self.assertGreaterEqual(self.marks[1] - self.marks[0], 10)
        self.assertIn("done", [m.get("content", "")
                               for m in session._history])


class FailsafeAutoRecoveryTests(unittest.TestCase):
    TIMEOUT = 0.5
    POLL = 0.05
    HEALTHY = 0.5

    def setUp(self):
        self._orig_healthy = failsafe.AUTO_RECOVER_HEALTHY_S
        self._orig_max = failsafe.AUTO_RECOVER_MAX
        failsafe.AUTO_RECOVER_HEALTHY_S = self.HEALTHY
        failsafe.configure(timeout_s=self.TIMEOUT, poll_s=self.POLL)
        self.assertTrue(failsafe.reset())

    def tearDown(self):
        failsafe.stop()
        failsafe.reset()
        failsafe.AUTO_RECOVER_HEALTHY_S = self._orig_healthy
        failsafe.AUTO_RECOVER_MAX = self._orig_max
        failsafe.configure(timeout_s=10.0, poll_s=0.25,
                           stop_flag_path=failsafe._default_stop_flag_path())

    def _beat_for(self, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            failsafe.beat()
            time.sleep(0.1)

    def _wait_tripped(self, timeout=3.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if failsafe.tripped():
                return True
            time.sleep(0.05)
        return False

    def test_heartbeat_trip_recovers_after_healthy_beats(self):
        failsafe.start()
        failsafe.beat()
        self.assertTrue(self._wait_tripped())
        self.assertEqual(failsafe.status()["trip_kind"], "heartbeat")
        self._beat_for(1.5)
        self.assertFalse(failsafe.tripped())
        self.assertEqual(failsafe.status()["auto_recoveries"], 1)
        self.assertTrue(failsafe.status()["last_auto_recovery"])

    def test_manual_trip_never_recovers(self):
        failsafe.start()
        failsafe.beat()
        failsafe.trip_now("manual test")
        self.assertEqual(failsafe.status()["trip_kind"], "manual")
        self._beat_for(1.5)
        self.assertTrue(failsafe.tripped())
        self.assertEqual(failsafe.status()["auto_recoveries"], 0)
        self.assertTrue(failsafe.reset())
        self.assertEqual(failsafe.status()["trip_kind"], "")

    def test_flag_trip_never_recovers(self):
        with tempfile.TemporaryDirectory() as d:
            flag = Path(d) / "nova_stop.flag"
            failsafe.configure(stop_flag_path=flag)
            failsafe.start()
            failsafe.beat()
            flag.write_text("stop", encoding="utf-8")
            self.assertTrue(self._wait_tripped())
            self.assertEqual(failsafe.status()["trip_kind"], "flag")
            self._beat_for(1.5)
            self.assertTrue(failsafe.tripped())
            self.assertEqual(failsafe.status()["auto_recoveries"], 0)
            flag.unlink()
            self.assertTrue(failsafe.reset())

    def test_auto_recovery_caps_at_max(self):
        failsafe.AUTO_RECOVER_MAX = 1
        failsafe.start()
        failsafe.beat()
        self.assertTrue(self._wait_tripped())
        self._beat_for(1.5)
        self.assertFalse(failsafe.tripped())
        self.assertEqual(failsafe.status()["auto_recoveries"], 1)
        time.sleep(1.0)
        self.assertTrue(self._wait_tripped())
        self._beat_for(1.5)
        self.assertTrue(failsafe.tripped())
        self.assertTrue(failsafe.status()["auto_recovery_exhausted"])
        self.assertEqual(failsafe.status()["auto_recoveries"], 1)

    def test_flag_appearing_mid_trip_blocks_recovery(self):
        with tempfile.TemporaryDirectory() as d:
            flag = Path(d) / "nova_stop.flag"
            failsafe.configure(stop_flag_path=flag)
            failsafe.start()
            failsafe.beat()
            self.assertTrue(self._wait_tripped())
            self._beat_for(0.2)
            flag.write_text("stop", encoding="utf-8")
            self._beat_for(1.5)
            self.assertTrue(failsafe.tripped())
            flag.unlink()
            self._beat_for(1.5)
            self.assertFalse(failsafe.tripped())


if __name__ == "__main__":
    unittest.main()
