from __future__ import annotations

import gc
import json
import os
import pathlib
import sys
import tempfile
import threading
import time
import types
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtCore import QEvent, QTimer
    from PySide6.QtWidgets import QApplication, QListWidget
    _QT = True
except Exception:
    _QT = False

_RESULTS = {"phases": {}, "counts": {}}


def _rss_mb():
    try:
        for line in pathlib.Path("/proc/self/status").read_text(
                encoding="utf-8").splitlines():
            if line.startswith("VmRSS:"):
                return round(int(line.split()[1]) / 1024.0, 2)
    except Exception:
        pass
    try:
        import resource
        return round(
            resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0, 2)
    except Exception:
        return None


def _fd_count():
    try:
        return len(os.listdir("/proc/self/fd"))
    except Exception:
        return None


def _snapshot(label, extra=None):
    gc.collect()
    snap = {
        "rss_mb": _rss_mb(),
        "threads": threading.active_count(),
        "thread_names": sorted(t.name for t in threading.enumerate()),
        "fds": _fd_count(),
        "gc_objects": len(gc.get_objects()),
        "at_s": round(time.monotonic(), 3),
    }
    if extra:
        snap.update(extra)
    _RESULTS["phases"][label] = snap
    return snap


def _save():
    path = os.environ.get("VYUK_SOAK_JSON")
    if path:
        pathlib.Path(path).parent.mkdir(parents=True, exist_ok=True)
        pathlib.Path(path).write_text(
            json.dumps(_RESULTS, indent=2, sort_keys=True),
            encoding="utf-8")


def tearDownModule():
    _save()


def _pump(app):
    for _ in range(3):
        app.processEvents()
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


class CoreSoakTests(unittest.TestCase):
    def setUp(self):
        from tests._journey_base import DataGuard
        from core import confirm_gate, injection
        from core.funnel import tools_gate
        from core.config import config as app_config
        self._guard = DataGuard()
        self._guard.__enter__()
        self._confirm_gate = confirm_gate
        self._injection = injection
        self._tools_gate = tools_gate
        self._app_config = app_config
        injection.clear_taint(force=True)
        confirm_gate.clear_handler()
        self._orig_prov = tools_gate.session_provenance()
        tools_gate.set_session_provenance("user")
        self._orig_lock = getattr(
            app_config, "session_provenance_lock", False)
        app_config.session_provenance_lock = False
        self._tmp = pathlib.Path(tempfile.mkdtemp(prefix="soak_core_"))

    def tearDown(self):
        self._confirm_gate.clear_handler()
        self._injection.clear_taint(force=True)
        self._tools_gate.set_session_provenance(self._orig_prov)
        self._app_config.session_provenance_lock = self._orig_lock
        self._guard.__exit__(None, None, None)
        import shutil
        shutil.rmtree(self._tmp, ignore_errors=True)
        _save()

    def test_long_session_core_cycles(self):
        from core.chat_thread import ChatThread, StreamingReveal
        from core.conversation import check_turn
        from core.funnel.tools_registry import tools
        from core.memory.memory import MemoryStore
        from core.query_routing import record_turn_outcome, score_query
        from core.state_bus import AppState, StateBus, ToolFinished
        from core import skill_runtime

        store = MemoryStore(self._tmp / "assistant.db")
        thread = ChatThread()
        bus = StateBus()
        delivered = []
        token = bus.subscribe(ToolFinished, delivered.append)

        def warmup():
            for i in range(20):
                tools.execute("get_current_time_date", {})
                store.save_fact("general", "warm%d" % i, "value %d" % i)
                bus.emit(ToolFinished(status="success"))
            bus.drain()

        warmup()
        delivered.clear()
        base = _snapshot("core_after_warmup")

        turns = 0
        for i in range(300):
            text = "soak question %d about topic %d" % (i, i % 17)
            check_turn(text)
            decision = score_query(text)
            reveal = StreamingReveal()
            for chunk in ("answer ", "%d " % i, "with detail"):
                reveal.feed(chunk)
            answer = reveal.finalize()
            thread.add_user(text)
            thread.add_assistant(answer)
            record_turn_outcome(
                {"tier": decision["band"]}, ok=True, tool_calls=1)
            turns += 1
        tool_ok = 0
        tool_refused = 0
        for i in range(90):
            result = tools.execute("get_current_time_date", {})
            if isinstance(result, dict) and result.get("status") != "refused":
                tool_ok += 1
        for i in range(50):
            result = tools.execute("no_such_tool_soak_%d" % i, {})
            if isinstance(result, dict):
                tool_refused += 1
            result = tools.execute(
                "get_current_time_date", {"bogus": i})
            if isinstance(result, dict):
                tool_refused += 1
        facts = 0
        for i in range(200):
            if store.save_fact(
                    "general", "soak_key_%d" % i, "soak value %d" % i):
                facts += 1
            store.log_message("user", "soak message %d" % i)
        recalls = 0
        for i in range(200):
            if store.get_fact("general", "soak_key_%d" % i):
                recalls += 1
            if i % 2 == 0:
                store.search_facts("soak value %d" % i)
                store.get_recent_history(limit=15)
            store.save_fact("general", "soak_key_0", "updated %d" % i)
        for i in range(2000):
            bus.emit(ToolFinished(status="success"))
            if i % 100 == 0:
                bus.drain()
        bus.drain()
        self.assertEqual(bus.queued_count(), 0)
        self.assertGreaterEqual(len(delivered), 2000)
        delivered.clear()
        for i in range(5000):
            bus.emit(AppState(status="LISTENING", detail=str(i)))
        queued = bus.queued_count()
        dropped = bus.dropped_count()
        self.assertLessEqual(queued, 512)
        self.assertGreater(dropped, 4000)
        bus.drain()
        self.assertEqual(bus.queued_count(), 0)
        self.assertTrue(bus.unsubscribe(token))
        skill_runtime.clear_refusal_log()
        for i in range(500):
            skill_runtime._refuse("soak%d" % i, "denied", "soak")
        refusals = len(skill_runtime.refusal_log())
        self.assertLessEqual(refusals, 200)
        skill_runtime.clear_refusal_log()
        undo_pending = self._undo_cycle()
        downloads = self._download_cycles()
        after = _snapshot("core_after_cycles", {
            "chat_messages": len(thread.visible_thread()),
            "bus_queued_peak": queued,
            "bus_dropped": dropped,
            "refusals_kept": refusals,
            "undo_pending_peak": undo_pending,
            "download_lines_peak": downloads,
        })
        _RESULTS["counts"].update({
            "brain_turns": turns,
            "tool_ok": tool_ok,
            "tool_refused_or_error": tool_refused,
            "facts_saved": facts,
            "fact_recalls": recalls,
        })
        self.assertEqual(turns, 300)
        self.assertGreater(tool_ok, 80)
        self.assertEqual(facts, 200)
        self.assertEqual(recalls, 200)
        self.assertLessEqual(after["threads"] - base["threads"], 2)
        if base["fds"] is not None and after["fds"] is not None:
            self.assertLessEqual(after["fds"] - base["fds"], 6)
        if base["rss_mb"] and after["rss_mb"]:
            self.assertLessEqual(after["rss_mb"] - base["rss_mb"], 160.0)
        _save()

    def _undo_cycle(self):
        from core import record_family
        ids = []
        for i in range(200):
            action_id = "scratch:soak%d" % i
            record_family.register_undo(
                action_id, lambda: {"ok": True})
            ids.append(action_id)
        pending = len([
            a for a in record_family.pending_undos()
            if a.startswith("scratch:soak")])
        for action_id in ids:
            record_family.execute_undo(action_id)
        return pending

    def _download_cycles(self):
        import core.voice.local_assets_ensure as ensure_mod
        original = ensure_mod.ensure_local_assets
        peak = 0

        def fake_ensure(progress_cb, cancel_event=None):
            lines = []
            for i in range(200):
                if cancel_event is not None and cancel_event.is_set():
                    lines.append("paused at %d" % i)
                    break
                line = "downloading soak pack %d%%" % (i % 101)
                lines.append(line)
                progress_cb(line)
            return lines

        ensure_mod.ensure_local_assets = fake_ensure
        try:
            for cycle in range(30):
                manager = ensure_mod.DownloadManager()
                seen = []
                self.assertTrue(manager.start(seen.append))
                if cycle % 3 == 0:
                    manager.cancel()
                deadline = time.monotonic() + 10.0
                while manager.is_running() and time.monotonic() < deadline:
                    time.sleep(0.005)
                self.assertFalse(manager.is_running())
                peak = max(peak, len(manager.last_lines()), len(seen))
        finally:
            ensure_mod.ensure_local_assets = original
        return peak


@unittest.skipUnless(_QT, "Qt unavailable")
class ListWidgetSoakTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_journal_list_refresh_does_not_orphan_rows(self):
        import gui.journal_surface as journal
        rows = [{
            "class": "unknown",
            "tool": "soak_tool_%d" % i,
            "entry_id": "soak%d" % i,
        } for i in range(13)]
        original = journal.journal_attention
        journal.journal_attention = lambda store_path=None: {
            "ok": True, "rows": list(rows), "counts": {}}
        widget = QListWidget()
        try:
            journal.refresh_journal_list(widget)
            _pump(self.app)
            base = len(widget.findChildren(object))
            for _ in range(50):
                journal.refresh_journal_list(widget)
                _pump(self.app)
            after = len(widget.findChildren(object))
            _RESULTS["phases"]["journal_list"] = {
                "children_base": base, "children_after_50": after,
                "rows": widget.count()}
            self.assertEqual(widget.count(), 13)
            self.assertLessEqual(after - base, 5)
        finally:
            journal.journal_attention = original
            widget.deleteLater()
            _pump(self.app)
            _save()


try:
    from tests.test_chat_ui import WindowBase
except Exception:
    WindowBase = None


@unittest.skipUnless(_QT and WindowBase is not None, "window harness unavailable")
class WindowSoakTests(WindowBase):
    def _window_extra(self):
        timers = self.window.findChildren(QTimer)
        active_parents = {}
        for timer in timers:
            if timer.isActive():
                parent = timer.parent()
                name = type(parent).__name__ if parent else "none"
                active_parents[name] = active_parents.get(name, 0) + 1
        return {
            "active_timer_parents": active_parents,
            "children": len(self.window.findChildren(object)),
            "timers_total": len(timers),
            "timers_active": sum(1 for t in timers if t.isActive()),
            "bubbles": len(self._bubbles()),
            "pages": self.window.pages.count(),
            "current_page": self.window.pages.currentIndex(),
        }

    def test_long_session_window_cycles(self):
        window = self.window
        fake = self._connect_fake_live()
        stops = []
        fake.stop_reply = lambda: stops.append("stop") or True
        fake.interrupt_in_flight = lambda: stops.append("interrupt")
        for index in range(window.pages.count()):
            window._show_page(index)
            _pump(self.app)
        window._show_page(0)
        _pump(self.app)
        base = _snapshot("window_after_warmup", self._window_extra())

        nav = 0
        for _cycle in range(1):
            for index in range(window.pages.count()):
                window._show_page(index)
                _pump(self.app)
                nav += 1
        window._show_page(0)
        _pump(self.app)
        after_nav = _snapshot("window_after_nav", self._window_extra())

        palette_children = self._palette_cycle()
        wake = self._wake_cycle()
        toggles = self._toggle_cycle()
        reconnects = 0
        for _ in range(8):
            self._disconnect_fake_live()
            fake = self._connect_fake_live()
            fake.stop_reply = lambda: stops.append("stop") or True
            fake.interrupt_in_flight = lambda: stops.append("interrupt")
            reconnects += 1
        after_session = _snapshot(
            "window_after_session_cycles", self._window_extra())

        exchanges = 0
        typed_stops = 0
        for i in range(40):
            window._add_bubble(
                "You", "soak window question %d" % i, True)
            if i % 6 == 5:
                window._on_transcript_chunk(
                    "assistant", "partial answer %d " % i)
                _pump(self.app)
                window.input_cmd.setText("stop")
                window._send_typed_message()
                typed_stops += 1
                _pump(self.app)
            elif i % 6 == 2:
                window._on_transcript_chunk(
                    "assistant", "streaming answer %d " % i)
                _pump(self.app)
                window._stop_live_reply()
                _pump(self.app)
            window._on_transcript(
                "assistant", "soak window answer %d" % i)
            if i % 10 == 9:
                _pump(self.app)
            exchanges += 1
        _pump(self.app)
        after = _snapshot("window_after_turns", self._window_extra())
        _RESULTS["counts"].update({
            "window_nav": nav,
            "window_exchanges": exchanges,
            "typed_stops": typed_stops,
            "wake_cycles": wake,
            "toggle_cycles": toggles,
            "reconnect_cycles": reconnects,
            "stop_calls": len(stops),
            "palette_children_delta": palette_children,
        })
        self.assertLessEqual(
            after_nav["children"] - base["children"], 120)
        self.assertLessEqual(
            after_session["children"] - after_nav["children"], 160)
        self.assertLessEqual(
            after["timers_active"] - base["timers_active"], 4)
        self.assertLessEqual(after["threads"] - base["threads"], 3)
        if base["fds"] is not None and after["fds"] is not None:
            self.assertLessEqual(after["fds"] - base["fds"], 8)
        self.assertGreaterEqual(len(stops), 10)
        _save()

    def _palette_cycle(self):
        from gui.window_widgets_palette import CommandPalette
        palette = CommandPalette(self.window)
        try:
            palette._apply_filter("")
            _pump(self.app)
            base = len(palette.findChildren(object))
            for i in range(60):
                palette._apply_filter(
                    ["", "go", "mem", "set", "tool", "zzz"][i % 6])
                if i % 10 == 9:
                    _pump(self.app)
            _pump(self.app)
            return len(palette.findChildren(object)) - base
        finally:
            palette.deleteLater()
            _pump(self.app)

    def _wake_cycle(self):
        window = self.window
        original_worker = getattr(window, "worker", None)
        window.worker = types.SimpleNamespace(is_alive=lambda: True)
        try:
            for _ in range(30):
                window._on_wake_word_activated()
            _pump(self.app)
            timers = [
                t for t in window.findChildren(QTimer)
                if t is getattr(window, "_wake_timer", None)]
            self.assertEqual(len(timers), 1)
            window._cancel_wake_timeout()
            return 30
        finally:
            window.worker = original_worker

    def _toggle_cycle(self):
        import voice_assistant.gui.window_session_connection as conn
        window = self.window
        original_worker = getattr(window, "worker", None)
        original_live = conn.live_session
        original_start = window._start_connection
        starts = []
        state = {"alive": True, "connected": True}

        def worker_stop():
            state["alive"] = False
            state["connected"] = False

        conn.live_session = types.SimpleNamespace(
            is_connected=True)
        window.worker = types.SimpleNamespace(
            is_alive=lambda: state["alive"],
            stop=worker_stop,
            loop=None)
        window._start_connection = lambda user_started=False: (
            starts.append(user_started), state.update(
                alive=True, connected=True), True)[-1]
        try:
            for _ in range(16):
                conn.live_session.is_connected = state["connected"]
                window._toggle_connection()
                _pump(self.app)
            self.assertEqual(len(starts), 8)
            return 16
        finally:
            window.worker = original_worker
            window._start_connection = original_start
            conn.live_session = original_live


if __name__ == "__main__":
    unittest.main()
