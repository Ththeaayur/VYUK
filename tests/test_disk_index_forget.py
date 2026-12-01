"""Forget-path integration regressions for the legacy disk index."""

import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from core import disk_index, document_memory
from core.memory.knowledge import KnowledgeStore


class DiskIndexForgetTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(
            prefix="disk_index_forget_")
        self.addCleanup(self._tmp.cleanup)

        self._old_data_dir = disk_index.DATA_DIR
        disk_index.DATA_DIR = Path(self._tmp.name) / "data"
        disk_index.DATA_DIR.mkdir()
        self.addCleanup(setattr, disk_index, "DATA_DIR",
                        self._old_data_dir)

        self._old_knowledge_dir = os.environ.get(
            "VYUK_KNOWLEDGE_DIR")
        os.environ["VYUK_KNOWLEDGE_DIR"] = str(
            Path(self._tmp.name) / "knowledge")
        self.addCleanup(self._restore_knowledge_dir)

        self.root = Path(self._tmp.name) / "documents"
        self.root.mkdir()
        self.document = self.root / "private.txt"
        self.document.write_text(
            "A private corpus marker belongs only to this test.",
            encoding="utf-8")

    def _restore_knowledge_dir(self):
        if self._old_knowledge_dir is None:
            os.environ.pop("VYUK_KNOWLEDGE_DIR", None)
        else:
            os.environ["VYUK_KNOWLEDGE_DIR"] = (
                self._old_knowledge_dir)

    def test_forget_root_removes_legacy_disk_index_content(self):
        if not disk_index.fts5_available():
            self.skipTest("SQLite FTS5 is unavailable")

        indexed = disk_index.index_files(folders=str(self.root))
        self.assertIn("Indexed 1 file(s)", indexed)
        before = disk_index.search_indexed_files("private corpus")
        self.assertIn("private corpus", before.lower())

        forgotten = document_memory.forget_documents(str(self.root))

        self.assertTrue(forgotten["ok"])
        self.assertNotIn(str(self.root), disk_index._load_roots())
        self.assertEqual(
            KnowledgeStore().get_document_passages(str(self.document)), [])
        after = disk_index.search_indexed_files("private corpus")
        self.assertNotIn("private corpus", after.lower())
        self.assertNotIn(str(self.document), after)

    def test_forget_file_removes_legacy_disk_index_content(self):
        if not disk_index.fts5_available():
            self.skipTest("SQLite FTS5 is unavailable")

        disk_index.index_files(folders=str(self.root))
        before = disk_index.search_indexed_files("private corpus")
        self.assertIn("private corpus", before.lower())

        forgotten = document_memory.forget_documents(str(self.document))

        self.assertTrue(forgotten["ok"])
        after = disk_index.search_indexed_files("private corpus")
        self.assertNotIn("private corpus", after.lower())
        self.assertNotIn(str(self.document), after)

    def test_refresh_cannot_resurrect_a_root_forgotten_mid_run(self):
        if not disk_index.fts5_available():
            self.skipTest("SQLite FTS5 is unavailable")
        disk_index.index_files(folders=str(self.root))

        save_entered = threading.Event()
        release_save = threading.Event()
        forget_started = threading.Event()
        forget_done = threading.Event()
        index_results = []
        forget_results = []
        errors = []
        index_thread = None
        forget_thread = None
        original_save = disk_index._save_roots

        def pause_index_save(roots):
            if threading.current_thread() is index_thread:
                save_entered.set()
                if not release_save.wait(timeout=5):
                    raise TimeoutError("test did not release root save")
            return original_save(roots)

        def refresh():
            try:
                index_results.append(disk_index.index_files())
            except Exception as exc:  # surfaced in the test thread
                errors.append(exc)

        def forget():
            forget_started.set()
            try:
                forget_results.append(
                    document_memory.forget_documents(str(self.root)))
            except Exception as exc:  # surfaced in the test thread
                errors.append(exc)
            finally:
                forget_done.set()

        with mock.patch.object(
                disk_index, "_save_roots", side_effect=pause_index_save):
            index_thread = threading.Thread(target=refresh)
            index_thread.start()
            try:
                self.assertTrue(save_entered.wait(timeout=5))
                forget_thread = threading.Thread(target=forget)
                forget_thread.start()
                self.assertTrue(forget_started.wait(timeout=5))
                self.assertFalse(forget_done.wait(timeout=0.2))
            finally:
                release_save.set()
                index_thread.join(timeout=5)
                if forget_thread is not None:
                    forget_thread.join(timeout=5)

        self.assertFalse(index_thread.is_alive())
        self.assertIsNotNone(forget_thread)
        self.assertFalse(forget_thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(len(index_results), 1)
        self.assertTrue(forget_results[0]["ok"])
        self.assertNotIn(str(self.root), disk_index._load_roots())
        after = disk_index.search_indexed_files("private corpus")
        self.assertNotIn("private corpus", after.lower())
        self.assertEqual(
            KnowledgeStore().get_document_passages(str(self.document)), [])


if __name__ == "__main__":
    unittest.main()
