import asyncio
import importlib.util
import json
import socket
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _wait_any(events, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for event in events:
            if event.is_set():
                return event
        time.sleep(0.005)
    return None


class RoutineDoubleRunTests(unittest.TestCase):
    def test_same_routine_second_concurrent_run_refused(self):
        from core.brain import planner_routines as pr
        from core.funnel import tools_registry

        entered = []
        release = threading.Event()
        first_entered = threading.Event()

        class FakeRegistry:
            def get_declarations(self):
                return [{"name": "fake_step"}]

            def execute(self, tool, args):
                entered.append(tool)
                first_entered.set()
                release.wait(5)
                return {"status": "success", "result": "done"}

        routine = {"name": "Morning",
                   "actions": [{"tool": "fake_step", "args": {}}]}
        results = {}
        with mock.patch.object(pr, "_load_routines",
                               return_value=([routine], [])), \
                mock.patch.object(tools_registry, "tools",
                                  FakeRegistry()):
            first = threading.Thread(
                target=lambda: results.__setitem__(
                    "first", pr.run_routine("Morning")))
            first.start()
            self.assertTrue(first_entered.wait(5))
            second = threading.Thread(
                target=lambda: results.__setitem__(
                    "second", pr.run_routine("morning")))
            second.start()
            second.join(2)
            second_finished = not second.is_alive()
            release.set()
            first.join(5)
            second.join(5)
        self.assertTrue(second_finished,
                        "second concurrent run was not refused promptly")
        self.assertEqual(entered, ["fake_step"])
        self.assertIn("already running", str(results.get("second", "")))
        self.assertIn("finished", str(results.get("first", "")))

    def test_scheduler_concurrent_ticks_fire_once(self):
        from core import w6_wiring, w7_wiring, w10_wiring
        from core.brain import routine_scheduler as rs
        import datetime

        now = datetime.datetime(2025, 1, 1, 9, 0)
        routine = {"name": "morning",
                   "schedule": {"kind": "daily", "time": "09:00"}}
        fired = []
        release = threading.Event()
        entered = threading.Event()

        def on_fire(item):
            fired.append(item["name"])
            entered.set()
            release.wait(5)

        with tempfile.TemporaryDirectory() as tmp:
            schedulers = [rs.RoutineScheduler(on_fire=on_fire,
                                              now_fn=lambda: now)
                          for _ in range(2)]
            with mock.patch.object(rs, "_STATE_PATH",
                                   Path(tmp) / "routine_state.json"), \
                    mock.patch.object(rs.planner, "get_routines",
                                      return_value=[routine]), \
                    mock.patch.object(
                        rs.planner, "next_run",
                        side_effect=lambda routine, at, last: (
                            now if last is None
                            else now + datetime.timedelta(days=1))), \
                    mock.patch.object(w7_wiring, "daily_tick"), \
                    mock.patch.object(w6_wiring, "w6_tick"), \
                    mock.patch.object(
                        w10_wiring, "collect_portability_settings",
                        return_value={}), \
                    mock.patch.object(w10_wiring, "backup_tick"):
                threads = [threading.Thread(target=s.tick)
                           for s in schedulers]
                threads[0].start()
                self.assertTrue(entered.wait(5))
                threads[1].start()
                release.set()
                for thread in threads:
                    thread.join(5)
        self.assertEqual(fired, ["morning"])


class TurnMachineTests(unittest.TestCase):
    def _double_create(self, factory, attr, cls_name):
        from core.brain import turn_machine_state as tms

        real_cls = getattr(tms, cls_name)
        entered = []
        second_entered = threading.Event()
        release = threading.Event()
        lock = threading.Lock()

        def slow_cls(*args, **kwargs):
            with lock:
                entered.append(1)
                if len(entered) == 2:
                    second_entered.set()
            release.wait(5)
            return real_cls(*args, **kwargs)

        session = types.SimpleNamespace()
        results = {}
        done = [threading.Event(), threading.Event()]

        def run(index):
            results[index] = factory(session)
            done[index].set()

        with mock.patch.object(tms, cls_name, slow_cls):
            first = threading.Thread(target=run, args=(0,))
            first.start()
            deadline = time.monotonic() + 5
            while not entered and time.monotonic() < deadline:
                time.sleep(0.005)
            second = threading.Thread(target=run, args=(1,))
            second.start()
            _wait_any([second_entered, done[1]], timeout=2)
            release.set()
            first.join(5)
            second.join(5)
        self.assertIs(results[0], results[1])
        self.assertIs(getattr(session, attr), results[0])
        self.assertEqual(len(entered), 1)

    def test_machine_for_creates_once_under_concurrency(self):
        from core.brain import turn_machine_state as tms
        self._double_create(tms.machine_for, "_turn_state_machine",
                            "TurnStateMachine")

    def test_gate_for_creates_once_under_concurrency(self):
        from core.brain import turn_machine_state as tms
        self._double_create(tms.gate_for, "_turn_directedness",
                            "DirectednessGate")

    def test_end_turn_stale_completion_cannot_overwrite_newer(self):
        from core.brain import turn_machine_state as tms

        tms.reset_turn_tracking()
        self.addCleanup(tms.reset_turn_tracking)
        real_finish = tms.TurnTimings.finish
        finish_entered = threading.Event()
        release_finish = threading.Event()
        calls = []
        lock = threading.Lock()

        def slow_finish(self, *, at=None):
            with lock:
                calls.append(1)
                first = len(calls) == 1
            if first:
                finish_entered.set()
                release_finish.wait(5)
            return real_finish(self, at=at)

        first_id = tms.begin_turn()
        with mock.patch.object(tms.TurnTimings, "finish", slow_finish):
            ender = threading.Thread(target=tms.end_turn)
            ender.start()
            self.assertTrue(finish_entered.wait(5))
            newer = {}

            def begin_and_end():
                newer["id"] = tms.begin_turn()
                newer["ended"] = tms.end_turn()

            other = threading.Thread(target=begin_and_end)
            other.start()
            other.join(1)
            release_finish.set()
            ender.join(5)
            other.join(5)
        self.assertNotEqual(newer.get("id"), first_id)
        summary = tms.summarize_turn_timings()
        self.assertEqual(summary.get("turn_id"), newer.get("id"))


class StateBusTests(unittest.TestCase):
    def test_emit_during_drain_is_delivered_same_drain(self):
        from core import state_bus as sb

        bus = sb.StateBus()
        seen = []

        def on_step(event):
            seen.append(event.n)
            if event.n == 1:
                bus.emit(sb.StepEvent(n=2, m=2))

        bus.subscribe(sb.StepEvent, on_step)
        bus.emit(sb.StepEvent(n=1, m=2))
        bus.drain()
        self.assertEqual(seen, [1, 2])
        self.assertEqual(bus.queued_count(), 0)

    def test_emit_without_app_does_not_strand_posted_flag(self):
        from core import state_bus as sb

        if not sb.QT_AVAILABLE:
            self.skipTest("Qt unavailable")
        from PySide6.QtCore import QCoreApplication

        bus = sb.StateBus()
        seen = []
        bus.subscribe(sb.StepEvent, lambda event: seen.append(event.n))
        invokes = []

        class FakeMeta:
            @staticmethod
            def invokeMethod(obj, name, connection):
                invokes.append(name)
                return True

        real_instance = QCoreApplication.instance
        try:
            QCoreApplication.instance = staticmethod(lambda: None)
            with mock.patch.object(sb, "QMetaObject", FakeMeta):
                bus.emit(sb.StepEvent(n=1, m=2))
                self.assertEqual(invokes, [])
                self.assertEqual(bus.queued_count(), 1)
                fake_app = types.SimpleNamespace(
                    thread=lambda: bus.thread())
                QCoreApplication.instance = staticmethod(
                    lambda: fake_app)
                bus.emit(sb.StepEvent(n=2, m=2))
                self.assertEqual(invokes, ["_drain"])
        finally:
            QCoreApplication.instance = real_instance
        bus.drain()
        self.assertEqual(seen, [1, 2])


def _load_typed_mixin():
    saved = {}
    names = ["gui", "voice_assistant", "voice_assistant.core",
             "voice_assistant.core.gui_facade",
             "voice_assistant.core.screen_qa",
             "voice_assistant.core.phone_link"]
    for name in names:
        saved[name] = sys.modules.get(name)
    gui_package = types.ModuleType("gui")
    gui_package.__path__ = [str(ROOT / "gui")]
    sys.modules["gui"] = gui_package
    package = types.ModuleType("voice_assistant")
    package.__path__ = []
    core = types.ModuleType("voice_assistant.core")
    core.__path__ = []
    facade = types.ModuleType("voice_assistant.core.gui_facade")
    facade.live_session = types.SimpleNamespace(is_connected=False)
    facade.vision_manager = None
    sys.modules["voice_assistant"] = package
    sys.modules["voice_assistant.core"] = core
    sys.modules["voice_assistant.core.gui_facade"] = facade
    spec = importlib.util.spec_from_file_location(
        "round9_window_session_typed",
        ROOT / "gui" / "window_session_typed.py")
    module = importlib.util.module_from_spec(spec)
    module.__package__ = "gui"
    spec.loader.exec_module(module)
    return module, saved


def _restore_modules(saved):
    for name, module in saved.items():
        if module is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = module


class _FakeSignal:
    def __init__(self, slot):
        self._slot = slot
        self.emitted = []
        self.emitted_event = threading.Event()

    def emit(self, *args):
        self.emitted.append(args)
        self.emitted_event.set()
        self._slot(*args)


class TypedTurnTests(unittest.TestCase):
    def _window(self, module):
        window = object.__new__(module.SessionTypedMixin)
        window.posted = []
        window._add_system = window.posted.append
        window.confirm_calls = []

        def confirm(*args):
            window.confirm_calls.append(args)
            return False

        window._views_confirm_write = confirm
        window.signals = types.SimpleNamespace(
            screen_qa_completed=_FakeSignal(
                window._on_screen_qa_completed),
            phone_link_completed=_FakeSignal(
                window._on_phone_link_completed),
            game_play_completed=_FakeSignal(
                window._on_game_play_completed),
            game_play_status=_FakeSignal(
                window._on_game_play_status))
        return window

    def test_stale_screen_qa_completion_dropped(self):
        module, saved = _load_typed_mixin()
        self.addCleanup(_restore_modules, saved)
        window = self._window(module)
        releases = {"first": threading.Event(),
                    "second": threading.Event()}
        entered = {"first": threading.Event(),
                   "second": threading.Event()}

        screen_qa = types.ModuleType("voice_assistant.core.screen_qa")
        screen_qa.matches_screen_question = lambda text: text

        def answer(question):
            entered[question].set()
            releases[question].wait(5)
            return "answer-" + question

        screen_qa.answer_screen_question = answer
        sys.modules["voice_assistant.core.screen_qa"] = screen_qa
        self.assertTrue(window._try_screen_qa_turn("first"))
        self.assertTrue(entered["first"].wait(5))
        self.assertTrue(window._try_screen_qa_turn("second"))
        self.assertTrue(entered["second"].wait(5))
        releases["second"].set()
        deadline = time.monotonic() + 5
        while not window.posted and time.monotonic() < deadline:
            time.sleep(0.005)
        releases["first"].set()
        deadline = time.monotonic() + 5
        while len(window.signals.screen_qa_completed.emitted) < 2 \
                and time.monotonic() < deadline:
            time.sleep(0.005)
        self.assertEqual(window.posted, ["answer-second"])

    def test_stale_phone_link_resolution_never_asks_or_dials(self):
        module, saved = _load_typed_mixin()
        self.addCleanup(_restore_modules, saved)
        window = self._window(module)
        release = threading.Event()
        entered = threading.Event()
        screen_release = threading.Event()

        phone = types.ModuleType("voice_assistant.core.phone_link")
        phone.matches_phone_link_call = lambda text: "Mom"
        phone.matches_end_phone_link_call = lambda text: False

        def resolve(target):
            entered.set()
            release.wait(5)
            return ("Mom", "5550100", None)

        phone.resolve_phone_link_target = resolve
        phone.check_phone_link_preconditions = lambda: []
        sys.modules["voice_assistant.core.phone_link"] = phone
        facade = sys.modules["voice_assistant.core.gui_facade"]
        facade.phone_link = phone

        screen_qa = types.ModuleType("voice_assistant.core.screen_qa")
        screen_qa.matches_screen_question = lambda text: text
        screen_qa.answer_screen_question = (
            lambda question: screen_release.wait(5) or "newer")
        sys.modules["voice_assistant.core.screen_qa"] = screen_qa

        self.assertTrue(window._try_phone_link_turn("call Mom"))
        self.assertTrue(entered.wait(5))
        self.assertTrue(window._try_screen_qa_turn("newer"))
        release.set()
        deadline = time.monotonic() + 5
        while not window.signals.phone_link_completed.emitted \
                and time.monotonic() < deadline:
            time.sleep(0.005)
        screen_release.set()
        self.assertEqual(window.confirm_calls, [])
        self.assertEqual(
            [line for line in window.posted if "Mom" in line], [])


class AsyncExecutorTests(unittest.TestCase):
    def test_cancelled_call_serializes_next_same_key(self):
        from core.async_executor import run_blocking_in_context

        order = []
        release_first = threading.Event()
        first_entered = threading.Event()
        second_entered = threading.Event()

        def first():
            order.append("first-start")
            first_entered.set()
            release_first.wait(5)
            order.append("first-end")
            return "first"

        def second():
            order.append("second-start")
            second_entered.set()
            return "second"

        async def main():
            task = asyncio.create_task(run_blocking_in_context(
                first, serialize_key="round9-local"))
            for _ in range(400):
                if first_entered.is_set() or task.done():
                    break
                await asyncio.sleep(0.005)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            nxt = asyncio.create_task(run_blocking_in_context(
                second, serialize_key="round9-local"))
            await asyncio.sleep(0.2)
            overlapped = second_entered.is_set()
            release_first.set()
            try:
                result = await nxt
            finally:
                release_first.set()
            return overlapped, result

        overlapped, result = asyncio.run(main())
        self.assertFalse(overlapped)
        self.assertEqual(result, "second")
        self.assertEqual(order, ["first-start", "first-end",
                                 "second-start"])

    def test_cancelled_queued_call_never_runs(self):
        from core.async_executor import run_blocking_in_context

        release_first = threading.Event()
        first_entered = threading.Event()
        queued_ran = threading.Event()

        def first():
            first_entered.set()
            release_first.wait(5)
            return "first"

        def queued():
            queued_ran.set()
            return "queued"

        async def main():
            task = asyncio.create_task(run_blocking_in_context(
                first, serialize_key="round9-queued"))
            for _ in range(400):
                if first_entered.is_set() or task.done():
                    break
                await asyncio.sleep(0.005)
            second = asyncio.create_task(run_blocking_in_context(
                queued, serialize_key="round9-queued"))
            await asyncio.sleep(0.1)
            second.cancel()
            try:
                with self.assertRaises(asyncio.CancelledError):
                    await second
            finally:
                release_first.set()
            await task
            third = await run_blocking_in_context(
                lambda: "third", serialize_key="round9-queued")
            return third

        self.assertEqual(asyncio.run(main()), "third")
        self.assertFalse(queued_ran.is_set())


class S7ThreadingTests(unittest.TestCase):
    def test_concurrent_tasks_do_not_share_context(self):
        from core.desktop import s7_threading as s7

        barrier = threading.Barrier(2)
        results = {}
        errors = []

        def run(name, handle):
            try:
                s7.begin_task(name)
                barrier.wait(5)
                s7.note_produced(handle, stamp="stamp-" + handle)
                barrier.wait(5)
                results[name] = s7.resolve_for_call()
                if name == "task-a":
                    s7.end_task()
                    barrier.wait(5)
                else:
                    barrier.wait(5)
                    results["after-a-end"] = s7.resolve_for_call()
                    s7.end_task()
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=run,
                                     args=("task-a", "handle-a")),
                   threading.Thread(target=run,
                                     args=("task-b", "handle-b"))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(5)
        self.assertEqual(errors, [])
        self.assertEqual(results.get("task-a"),
                         ("handle-a", "stamp-handle-a"))
        self.assertEqual(results.get("task-b"),
                         ("handle-b", "stamp-handle-b"))
        self.assertEqual(results.get("after-a-end"),
                         ("handle-b", "stamp-handle-b"))

    def test_single_task_worker_thread_note_still_threads(self):
        from core.desktop import s7_threading as s7

        s7.begin_task("only-task")
        try:
            worker = threading.Thread(
                target=lambda: s7.note_produced(
                    "worker-handle", stamp="worker-stamp"))
            worker.start()
            worker.join(5)
            self.assertEqual(s7.threaded(),
                             ("worker-handle", "worker-stamp"))
        finally:
            s7.end_task()


class RtpTests(unittest.TestCase):
    def test_receive_buffers_bounded_and_keep_latest(self):
        from core import voice_agent as va

        total = 3000
        packets = [va.rtp_pack(0, index & 0xFFFF, index, 7,
                               bytes([index % 251]) * 160)
                   for index in range(total)]
        consumed = threading.Event()

        class FakeSock:
            def __init__(self):
                self.index = 0
                self.closed = False

            def settimeout(self, value):
                pass

            def bind(self, addr):
                pass

            def getsockname(self):
                return ("127.0.0.1", 40000)

            def recvfrom(self, size):
                if self.index < len(packets):
                    packet = packets[self.index]
                    self.index += 1
                    if self.index == len(packets):
                        consumed.set()
                    return packet, ("127.0.0.1", 40001)
                time.sleep(0.01)
                raise socket.timeout()

            def close(self):
                self.closed = True

        session = va.RTPSession(sock=FakeSock())
        session.start()
        try:
            self.assertTrue(consumed.wait(5))
            deadline = time.monotonic() + 5
            while len(session.audio) < 1 and time.monotonic() < deadline:
                time.sleep(0.005)
            time.sleep(0.05)
            self.assertLessEqual(len(session.audio), 1500)
            self.assertEqual(session.audio[-1][1],
                             bytes([(total - 1) % 251]) * 160)
        finally:
            session.close()

    def test_close_then_start_receives_again(self):
        from core import voice_agent as va

        session = va.RTPSession()
        session.start()
        session.close()
        session.start()
        try:
            packet = va.rtp_pack(0, 1, 1, 7, b"\xff" * 160)
            sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sender.connect(("127.0.0.1", session.local_port))
            received = b""
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline and not received:
                sender.send(packet)
                time.sleep(0.02)
                received = session.drain_audio()
            sender.close()
            self.assertEqual(received, b"\xff" * 160)
        finally:
            session.close()


class KillChainTests(unittest.TestCase):
    def setUp(self):
        from core.funnel import kill_chain as kc

        self.kc = kc
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        kc.configure(self._tmp.name)
        self.addCleanup(kc.reset_configuration)

    def test_status_snapshot_consistent(self):
        kc = self.kc
        with mock.patch.object(
                kc, "_read_state",
                return_value={"rung": 1, "reason": "one",
                              "set_at": "t"}), \
                mock.patch.object(kc, "current_rung", return_value=5), \
                mock.patch.object(kc, "_failsafe_tripped",
                                  return_value=False):
            status = kc.status()
        self.assertEqual(status["rung"], 1)
        self.assertTrue(status["tools_frozen"])
        self.assertFalse(status["egress_frozen"])
        self.assertFalse(status["brain_frozen"])
        self.assertFalse(status["stopped"])

    def test_read_io_not_held_under_lock(self):
        kc = self.kc
        path = Path(self._tmp.name) / "kill_chain.json"
        path.write_text(json.dumps(
            {"rung": 2, "reason": "two", "set_at": "t"}),
            encoding="utf-8")
        kc.reset_cache_for_tests()
        real_read = Path.read_text
        entered = threading.Event()
        release = threading.Event()
        calls = []
        lock = threading.Lock()

        def slow_read(self_path, *args, **kwargs):
            if self_path == path:
                with lock:
                    calls.append(1)
                    first = len(calls) == 1
                if first:
                    entered.set()
                    release.wait(5)
            return real_read(self_path, *args, **kwargs)

        results = {}
        with mock.patch.object(Path, "read_text", slow_read):
            first = threading.Thread(
                target=lambda: results.__setitem__(
                    "first", kc.current_rung()))
            first.start()
            self.assertTrue(entered.wait(5))
            second = threading.Thread(
                target=lambda: results.__setitem__(
                    "second", kc.current_rung()))
            second.start()
            second.join(2)
            second_finished = not second.is_alive()
            release.set()
            first.join(5)
            second.join(5)
        self.assertTrue(second_finished)
        self.assertEqual(results, {"first": 2, "second": 2})

    def test_write_io_not_held_under_lock(self):
        kc = self.kc
        kc.escalate(1, "one")
        real_write = Path.write_text
        entered = threading.Event()
        release = threading.Event()

        def slow_write(self_path, *args, **kwargs):
            if self_path.parent == Path(self._tmp.name):
                entered.set()
                release.wait(5)
            return real_write(self_path, *args, **kwargs)

        results = {}
        with mock.patch.object(Path, "write_text", slow_write):
            writer = threading.Thread(
                target=lambda: results.__setitem__(
                    "write", kc.escalate(3, "three")))
            writer.start()
            self.assertTrue(entered.wait(5))
            reader = threading.Thread(
                target=lambda: results.__setitem__(
                    "read", kc.current_rung()))
            reader.start()
            reader.join(2)
            reader_finished = not reader.is_alive()
            release.set()
            writer.join(5)
            reader.join(5)
        self.assertTrue(reader_finished)
        self.assertEqual(results.get("read"), 1)
        self.assertEqual(kc.current_rung(), 3)


if __name__ == "__main__":
    unittest.main()
