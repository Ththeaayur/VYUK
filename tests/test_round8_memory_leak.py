from __future__ import annotations

import gc
import os
import pathlib
import sys
import tempfile
import types
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if "voice_assistant" not in sys.modules:
    _pkg = types.ModuleType("voice_assistant")
    _pkg.__path__ = [str(ROOT)]
    sys.modules["voice_assistant"] = _pkg


class ReceiptStoreBoundTests(unittest.TestCase):
    def test_attempts_and_file_stay_bounded_over_long_run(self):
        from core.tool_receipts_store import ReceiptStore

        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "receipts.jsonl"
            store = ReceiptStore(path=path, max_lines=20)
            guarding = store.record_attempt(
                tool="quick_math", args={"expression": "guard"})
            store.mark_dispatched(guarding["receipt_id"])
            store.record_outcome(
                guarding["receipt_id"], status="unknown")
            for i in range(300):
                attempt = store.record_attempt(
                    tool="quick_math", args={"expression": f"{i}+1"})
                store.mark_dispatched(attempt["receipt_id"])
                store.record_outcome(
                    attempt["receipt_id"], status="succeeded",
                    summary="ok")
            attempts = store.attempts()
            self.assertLessEqual(len(attempts), 21)
            self.assertIn(
                guarding["receipt_id"],
                [a["receipt_id"] for a in attempts])
            found = store.find_unknown(
                tool="quick_math", args={"expression": "guard"})
            self.assertIsNotNone(found)
            lines = [
                ln for ln in path.read_text(
                    encoding="utf-8").splitlines() if ln.strip()]
            self.assertLessEqual(len(lines), 61)


class RegistryBoundTests(unittest.TestCase):
    def test_undo_registry_evicts_oldest(self):
        from core import record_family

        saved = dict(record_family._undo_registry)
        record_family._undo_registry.clear()
        try:
            for i in range(260):
                record_family.register_undo(
                    f"scratch:item{i}", lambda: {"ok": True})
            pending = record_family.pending_undos()
            self.assertEqual(len(pending), 200)
            self.assertNotIn("scratch:item0", pending)
            self.assertIn("scratch:item259", pending)
        finally:
            record_family._undo_registry.clear()
            record_family._undo_registry.update(saved)

    def test_egress_dedupe_bounded(self):
        from core import record_family

        saved = dict(record_family._egress_dedupe_last)
        record_family._egress_dedupe_last.clear()
        try:
            for i in range(700):
                record_family.record_egress_quiet(
                    f"dest{i}", "what", dedupe_seconds=3600)
            self.assertLessEqual(
                len(record_family._egress_dedupe_last), 512)
        finally:
            record_family._egress_dedupe_last.clear()
            record_family._egress_dedupe_last.update(saved)

    def test_download_manager_retains_bounded_lines(self):
        import time

        from core.voice import local_assets_ensure as lae

        original = lae.ensure_local_assets

        def fake(progress_cb, cancel_event=None):
            lines = []
            for i in range(3000):
                line = f"chunk {i}"
                lines.append(line)
                progress_cb(line)
            return lines

        lae.ensure_local_assets = fake
        try:
            manager = lae.DownloadManager()
            self.assertTrue(manager.start(lambda line: None))
            deadline = time.monotonic() + 30
            while manager.is_running() and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertFalse(manager.is_running())
            retained = manager.last_lines()
            self.assertLessEqual(len(retained), 500)
            self.assertEqual(retained[-1], "chunk 2999")
        finally:
            lae.ensure_local_assets = original

    def test_plugin_discover_cache_bounded(self):
        from core import plugin_loader

        saved_cache = dict(plugin_loader._DISCOVER_CACHE)
        original = plugin_loader._discover_plugins_uncached
        plugin_loader._DISCOVER_CACHE.clear()
        plugin_loader._discover_plugins_uncached = (
            lambda existing_names=None: [])
        try:
            for i in range(30):
                plugin_loader.discover_plugins(
                    existing_names={f"plugin{i}"})
            self.assertLessEqual(
                len(plugin_loader._DISCOVER_CACHE), 8)
        finally:
            plugin_loader._discover_plugins_uncached = original
            plugin_loader._DISCOVER_CACHE.clear()
            plugin_loader._DISCOVER_CACHE.update(saved_cache)

    def test_prefetch_state_bounded(self):
        from core.desktop import uia_marks

        saved = dict(uia_marks._prefetch_state)
        uia_marks._prefetch_state.clear()
        try:
            for i in range(50):
                uia_marks._set_prefetch_state(
                    (i, f"title{i}", None), "done", "")
            self.assertLessEqual(
                len(uia_marks._prefetch_state),
                uia_marks._LAYOUT_CACHE_MAX)
        finally:
            uia_marks._prefetch_state.clear()
            uia_marks._prefetch_state.update(saved)

    def test_booking_trails_bounded(self):
        from core import proof_chain_tools

        saved = dict(proof_chain_tools._TRAILS)
        proof_chain_tools._TRAILS.clear()
        try:
            for i in range(60):
                proof_chain_tools.booking_trail_handler(
                    action="start", trail_id=f"trail{i}",
                    request={"what": "flight"})
            self.assertLessEqual(len(proof_chain_tools._TRAILS), 32)
            self.assertIn("trail59", proof_chain_tools._TRAILS)
        finally:
            proof_chain_tools._TRAILS.clear()
            proof_chain_tools._TRAILS.update(saved)

    def test_repin_log_bounded(self):
        from core.brain import reflection

        saved_log = list(reflection._REPIN_LOG)
        saved_structures = {
            k: dict(v)
            for k, v in reflection.REASONING_STRUCTURES.items()}
        task_type = next(iter(reflection.REASONING_STRUCTURES))
        try:
            for i in range(150):
                reflection.re_pin(task_type, f"prompt {i}")
            self.assertLessEqual(len(reflection._REPIN_LOG), 100)
        finally:
            reflection._REPIN_LOG[:] = saved_log
            reflection.REASONING_STRUCTURES.clear()
            reflection.REASONING_STRUCTURES.update(saved_structures)

    def test_re_read_violations_bounded_count_kept(self):
        from core.brain import turn_machine_state as tms

        tms.reset_turn_tracking()
        try:
            tms.begin_turn()
            self.assertFalse(tms.note_screen_read("frame-a"))
            for _ in range(300):
                self.assertTrue(tms.note_screen_read("frame-a"))
            self.assertLessEqual(len(tms.re_read_violations()), 200)
            self.assertEqual(tms.re_read_violation_count(), 300)
        finally:
            tms.reset_turn_tracking()

    def test_anticipation_history_bounded(self):
        from core.anticipation_predictor import NextActionPredictor

        predictor = NextActionPredictor()
        for i in range(5000):
            predictor.observe(f"app{i % 50}")
        self.assertLessEqual(predictor.stats()["history_len"], 512)


try:
    from PySide6.QtCore import QEvent
    from PySide6.QtWidgets import QApplication
    _QT = True
except Exception:
    _QT = False


@unittest.skipIf(not _QT, "Qt unavailable")
class HomeFetchWorkerLeakTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def _pump(self):
        for _ in range(5):
            self.app.processEvents()
            self.app.sendPostedEvents(
                None, QEvent.Type.DeferredDelete)
        gc.collect()
        self.app.processEvents()

    def test_instrument_row_class_is_shared(self):
        from gui.task_state import instrument_row

        rows = [instrument_row() for _ in range(20)]
        self.assertEqual(len({type(row) for row in rows}), 1)
        for row in rows:
            row.deleteLater()
        self._pump()

    def test_repeated_home_fetches_do_not_accumulate(self):
        from gui.window_home_hud import _HomeFetchWorker

        def spawn():
            worker = _HomeFetchWorker(lambda: (1, 2, 3), (0, 0, 0))
            worker.finished.connect(
                lambda: worker.result)
            worker.finished.connect(worker.deleteLater)
            worker.start()
            worker.wait(5000)
            return worker

        current = spawn()
        self._pump()
        current = None
        self._pump()
        baseline = len(gc.get_objects())
        baseline_functions = sum(
            1 for o in gc.get_objects()
            if type(o).__name__ == "function")
        for _ in range(30):
            current = spawn()
            self._pump()
            current = None
        self._pump()
        self.assertLess(len(gc.get_objects()) - baseline, 60)
        functions = sum(
            1 for o in gc.get_objects()
            if type(o).__name__ == "function")
        self.assertLess(functions - baseline_functions, 10)


if __name__ == "__main__":
    unittest.main()
