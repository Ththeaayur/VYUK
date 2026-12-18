"""Round-4 concurrency audit (worker K3): regression tests.

Each test pins one race proven by deterministic interleaving:
a stale Stop silencing the next Live reply, concurrent update
checks fetching twice and clobbering each other's record, the
download-state save wiping persisted history, a stale weather
worker overwriting the current city, the state bus created on a
worker thread never draining on the GUI thread, receipt failure
counters racing under parallel tool dispatch, a double hangup
raising KeyError, the sentence FIFO compound operations racing
the playback callback, and the toast tag store racing parallel
notifications.
"""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

if "voice_assistant" not in sys.modules:
    _pkg = types.ModuleType("voice_assistant")
    _pkg.__path__ = [str(ROOT)]
    sys.modules["voice_assistant"] = _pkg
if "voice_assistant.core" not in sys.modules:
    _core = types.ModuleType("voice_assistant.core")
    _core.__path__ = [str(ROOT / "core")]
    sys.modules["voice_assistant.core"] = _core
if "voice_assistant.gui" not in sys.modules:
    _gui = types.ModuleType("voice_assistant.gui")
    _gui.__path__ = [str(ROOT / "gui")]
    sys.modules["voice_assistant.gui"] = _gui


def _content(text="", finished=False):
    return SimpleNamespace(
        output_transcription=SimpleNamespace(
            text=text, finished=finished),
        input_transcription=None, turn_complete=False,
        interrupted=False, model_turn=None)


class _RecorderStore:
    def __init__(self):
        self.logged = []

    def log_message(self, role, text):
        self.logged.append((role, text))


class StaleStopTests(unittest.TestCase):
    def setUp(self):
        from voice_assistant.core.voice import live_client
        from voice_assistant.core.voice import (
            live_client_receive as recv_mod)
        self.live_client = live_client
        self.recv_mod = recv_mod
        self.store = _RecorderStore()
        self._saved = (live_client.memory_store,
                       recv_mod.memory_store)
        live_client.memory_store = self.store
        recv_mod.memory_store = self.store
        self.session = live_client.GeminiLiveSession()
        self.chunks = []
        self.transcripts = []
        self.session.on_transcript_chunk = (
            lambda role, text: self.chunks.append((role, text)))
        self.session.on_transcript = (
            lambda role, text: self.transcripts.append((role, text)))

    def tearDown(self):
        (self.live_client.memory_store,
         self.recv_mod.memory_store) = self._saved

    def test_stop_between_turns_does_not_silence_next_reply(self):
        self.assertFalse(self.session.stop_reply())
        self.assertFalse(self.session._reply_stop_requested)
        self.session._handle_output_transcription(
            _content("Hello there.", finished=True))
        self.assertEqual(self.chunks,
                         [("assistant", "Hello there.")])
        self.assertEqual(self.transcripts,
                         [("assistant", "Hello there.")])
        self.session._reply_turn_active = False
        self.assertTrue(self.session.stop_reply(force=True))
        self.assertTrue(self.session._reply_stop_requested)

    def test_stop_during_reply_still_suppresses(self):
        self.session._handle_output_transcription(
            _content("First part. ", finished=False))
        self.assertTrue(self.session.stop_reply())
        self.session._handle_output_transcription(
            _content("Second part.", finished=True))
        self.assertEqual(self.chunks,
                         [("assistant", "First part. ")])
        self.assertEqual(self.transcripts, [])
        self.assertEqual(
            self.store.logged,
            [("assistant", "First part. Second part.")])


class UpdateCheckRaceTests(unittest.TestCase):
    def test_concurrent_manual_checks_fetch_once(self):
        from voice_assistant.core.health import (
            updater_quiet_check as uqc)
        calls = []
        entered = threading.Event()
        release = threading.Event()

        def check_fn():
            calls.append(1)
            entered.set()
            release.wait(timeout=5)
            return {"state": "up_to_date", "version": "1.0.0"}

        with tempfile.TemporaryDirectory() as tmp:
            results = []
            first = threading.Thread(
                target=lambda: results.append(uqc.manual_check(
                    data_dir=Path(tmp), check_fn=check_fn)))
            first.start()
            self.assertTrue(entered.wait(timeout=5))
            second = threading.Thread(
                target=lambda: results.append(uqc.manual_check(
                    data_dir=Path(tmp), check_fn=check_fn)))
            second.start()
            release.set()
            first.join(timeout=10)
            second.join(timeout=10)
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(results), 2)
        self.assertEqual(
            sorted(bool(r.get("cached")) for r in results),
            [False, True])

    def test_quiet_check_waits_for_manual_record(self):
        from voice_assistant.core.health import (
            updater_quiet_check as uqc)
        entered = threading.Event()
        release = threading.Event()

        def manual_fn():
            entered.set()
            release.wait(timeout=5)
            return {"state": "available", "version": "9.9.9"}

        quiet_calls = []

        def quiet_fn():
            quiet_calls.append(1)
            return {"state": "up_to_date", "version": "1.0.0"}

        with tempfile.TemporaryDirectory() as tmp:
            manual = threading.Thread(
                target=lambda: uqc.manual_check(
                    data_dir=Path(tmp), check_fn=manual_fn))
            manual.start()
            self.assertTrue(entered.wait(timeout=5))
            quiet_results = []
            quiet = threading.Thread(
                target=lambda: quiet_results.append(
                    uqc.maybe_quiet_check(
                        data_dir=Path(tmp), check_fn=quiet_fn,
                        voice_active_fn=lambda: False)))
            quiet.start()
            release.set()
            manual.join(timeout=10)
            quiet.join(timeout=10)
            offer = uqc.read_offer(Path(tmp))
        self.assertEqual(quiet_calls, [])
        self.assertFalse(quiet_results[0]["checked"])
        self.assertEqual(offer["version"], "9.9.9")


class DownloadStateRaceTests(unittest.TestCase):
    def test_save_before_load_keeps_persisted_history(self):
        from voice_assistant.core.voice import (
            local_assets_progress as prog)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "download_state.json"
            path.write_text(json.dumps({
                "last_error": "network down",
                "last_failed_at": 123.0,
                "last_served_by": "old-host"}), encoding="utf-8")
            saved_path = prog._download_state_path
            saved_cache = prog._dl_state
            prog._download_state_path = lambda: path
            prog._dl_state = None
            try:
                prog._record_served_by("new-host")
                state = prog.last_download_info()
            finally:
                prog._download_state_path = saved_path
                prog._dl_state = saved_cache
            on_disk = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(state["last_error"], "network down")
        self.assertEqual(state["last_served_by"], "new-host")
        self.assertEqual(on_disk["last_error"], "network down")
        self.assertEqual(on_disk["last_served_by"], "new-host")


class WeatherStaleWorkerTests(unittest.TestCase):
    def test_stale_worker_does_not_overwrite_current(self):
        from voice_assistant.gui.window_home_hud import HomeHudMixin
        hud = object.__new__(HomeHudMixin)
        labels = {}

        class _Label:
            def __init__(self, name):
                self.name = name
                self.text = ""

            def setText(self, text):
                self.text = text

            def setVisible(self, visible):
                pass

            def setToolTip(self, tip):
                self.tooltip = tip

        for name in ("temp", "glyph", "cond"):
            labels[name] = _Label(name)
        hud._home_weather_temp = labels["temp"]
        hud._home_weather_glyph = labels["glyph"]
        hud._home_weather_cond = labels["cond"]
        hud._home_weather_block = _Label("block")
        hud._home_weather_city = "NewCity"
        current = SimpleNamespace(
            result={"ok": True, "temp_c": 30, "condition": "Sunny"})
        stale = SimpleNamespace(
            result={"ok": True, "temp_c": 5, "condition": "Snow"})
        hud._home_weather_worker = current
        hud._on_home_weather_done(current)
        self.assertEqual(labels["temp"].text, "30°")
        hud._on_home_weather_done(stale)
        self.assertEqual(labels["temp"].text, "30°")
        self.assertEqual(hud._home_weather_city, "NewCity")


class StateBusAffinityTests(unittest.TestCase):
    def test_bus_created_on_worker_thread_drains_on_gui(self):
        from PySide6.QtCore import QCoreApplication
        from voice_assistant.core import state_bus
        app = QCoreApplication.instance() or QCoreApplication([])
        state_bus._BUS = None
        holder = {}

        def make():
            holder["bus"] = state_bus.get_state_bus()

        worker = threading.Thread(target=make)
        worker.start()
        worker.join(timeout=5)
        bus = holder["bus"]
        self.assertIs(bus.thread(), app.thread())
        seen = []
        bus.subscribe(state_bus.FailsafeTripped,
                      lambda event: seen.append(
                          threading.get_ident()))
        bus.emit(state_bus.FailsafeTripped(reason="probe"))
        for _ in range(50):
            app.processEvents()
            if seen:
                break
            threading.Event().wait(0.01)
        self.assertEqual(seen, [threading.get_ident()])
        state_bus.reset_state_bus()


class ReceiptFailureRaceTests(unittest.TestCase):
    def test_parallel_failures_count_exactly(self):
        from voice_assistant.core import tool_receipts
        tool_receipts.reset_receipt_degraded()
        old_interval = sys.getswitchinterval()
        sys.setswitchinterval(1e-6)
        self.addCleanup(sys.setswitchinterval, old_interval)
        barrier = threading.Barrier(8)

        def hammer():
            barrier.wait(timeout=5)
            for _ in range(2000):
                tool_receipts._note_failure(
                    "guard", RuntimeError("boom"))

        threads = [threading.Thread(target=hammer)
                   for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        self.assertEqual(
            tool_receipts.failure_count("guard"), 8 * 2000)
        tool_receipts.reset_receipt_degraded()


class DoubleHangupTests(unittest.TestCase):
    def test_concurrent_end_call_never_raises(self):
        from voice_assistant.core.desktop import call_control
        entered = threading.Event()
        release = threading.Event()

        class _Backend:
            def end(self, key):
                entered.set()
                release.wait(timeout=5)

            def is_live(self, key):
                return False

            def close(self):
                pass

        call_control._CALLS["c1"] = {
            "backend": _Backend(), "key": "k", "peer": "peer",
            "kind": "voice", "started_at": 0.0}
        results = []
        errors = []

        def hangup():
            try:
                results.append(call_control.end_call("c1"))
            except Exception as exc:
                errors.append(exc)

        first = threading.Thread(target=hangup)
        first.start()
        self.assertTrue(entered.wait(timeout=5))
        second = threading.Thread(target=hangup)
        second.start()
        release.set()
        first.join(timeout=10)
        second.join(timeout=10)
        self.assertEqual(errors, [])
        self.assertEqual(
            sorted(bool(r["ok"]) for r in results), [False, True])
        self.assertNotIn("c1", call_control._CALLS)


class SentenceFifoRaceTests(unittest.TestCase):
    def test_skip_and_consume_never_raise_or_lose_next(self):
        from voice_assistant.core.voice.audio import AudioManager
        manager = AudioManager()
        old_interval = sys.getswitchinterval()
        sys.setswitchinterval(1e-6)
        self.addCleanup(sys.setswitchinterval, old_interval)
        for index in range(200):
            manager.begin_sentence(1, index, 200, "line")
        errors = []
        barrier = threading.Barrier(3)

        def consume():
            barrier.wait(timeout=5)
            try:
                for _ in range(100):
                    manager._note_block_consumed()
            except Exception as exc:
                errors.append(exc)

        def skip():
            barrier.wait(timeout=5)
            try:
                for _ in range(100):
                    manager.skip_current_sentence()
            except Exception as exc:
                errors.append(exc)

        def read():
            barrier.wait(timeout=5)
            try:
                for _ in range(200):
                    _ = manager.speech_sentence
                    _ = manager.sentences_left
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=fn)
                   for fn in (consume, skip, read)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        self.assertEqual(errors, [])


class ToastTagRaceTests(unittest.TestCase):
    def test_parallel_remember_tag_caps_store(self):
        from voice_assistant.core import skills_desktop_prefs
        skills_desktop_prefs._ACTIVE_TAGS.clear()
        old_interval = sys.getswitchinterval()
        sys.setswitchinterval(1e-6)
        self.addCleanup(sys.setswitchinterval, old_interval)
        errors = []
        barrier = threading.Barrier(8)

        def hammer(base):
            barrier.wait(timeout=5)
            try:
                for offset in range(50):
                    skills_desktop_prefs._remember_tag(
                        f"tag-{base}-{offset}", "head", "body")
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=hammer, args=(base,))
                   for base in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        self.assertEqual(errors, [])
        self.assertLessEqual(
            len(skills_desktop_prefs._ACTIVE_TAGS),
            skills_desktop_prefs._MAX_ACTIVE_TAGS)
        skills_desktop_prefs._ACTIVE_TAGS.clear()


if __name__ == "__main__":
    unittest.main()
