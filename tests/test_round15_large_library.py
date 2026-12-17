import json
import os
import sqlite3
import tempfile
import time
import unittest
from unittest import mock


def _bulk_store(tmp, notes=0, contacts=0, misc=0, messages=0):
    from core.memory.memory import MemoryStore

    path = os.path.join(tmp, "assistant.db")
    store = MemoryStore(db_path=path)
    rows = []
    for i in range(notes):
        rows.append((
            "notes", f"20260101-{i:06d}",
            json.dumps({
                "title": f"Note {i} invoice",
                "text": f"body {i} invoice total payment meeting " * 5,
                "added": "2026-01-01"})))
    for i in range(contacts):
        rows.append((
            "contact", f"person{i} | abc{i}",
            json.dumps({
                "person": f"Person {i:05d}",
                "detail": f"phone: +91 90000{i:05d}"})))
    for i in range(misc):
        rows.append(("misc", f"k{i}", "x" * 500))
    conn = sqlite3.connect(path)
    try:
        conn.executemany(
            "INSERT INTO facts(category, key, value) VALUES (?, ?, ?)",
            rows)
        conn.executemany(
            "INSERT INTO conversation_logs(role, content) "
            "VALUES (?, ?)",
            [("user", f"message {i} about invoice plans")
             for i in range(messages)])
        conn.commit()
    finally:
        conn.close()
    return store


class TestMemoryPromptScale(unittest.TestCase):
    def test_prompt_10k_facts_bounded_and_fast(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = _bulk_store(tmp, notes=5000, contacts=5000)
            env = {"VYUK_MEMORIES_DIR": os.path.join(tmp, "mem")}
            with mock.patch.dict(os.environ, env):
                store.get_memory_context_prompt()
                start = time.perf_counter()
                block = store.get_memory_context_prompt()
                elapsed = time.perf_counter() - start
            self.assertLess(elapsed, 5.0)
            self.assertLessEqual(len(block), 6100)
            self.assertIn("more remembered item(s) not shown", block)

    def test_prompt_small_store_unchanged_shape(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = _bulk_store(tmp)
            store.save_fact("general", "city", "Pune")
            conn = sqlite3.connect(store.db_path)
            try:
                conn.execute(
                    "INSERT INTO facts(category, key, value) "
                    "VALUES (?, ?, ?)",
                    ("general", "wifi_password", "hunter2"))
                conn.commit()
            finally:
                conn.close()
            env = {"VYUK_MEMORIES_DIR": os.path.join(tmp, "mem")}
            with mock.patch.dict(os.environ, env):
                block = store.get_memory_context_prompt()
            self.assertIn("city: Pune", block)
            self.assertNotIn("hunter2", block)
            self.assertIn("credential-like item(s)", block)

    def test_get_facts_by_category_only_that_category(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = _bulk_store(tmp, notes=50, contacts=30, misc=20)
            notes = store.get_facts_by_category("notes")
            self.assertEqual(len(notes), 50)
            self.assertTrue(
                all(f["category"] == "notes" for f in notes))
            self.assertEqual(store.get_facts_by_category("nope"), [])

    def test_search_facts_limit_skips_credentials(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = _bulk_store(tmp, notes=200)
            conn = sqlite3.connect(store.db_path)
            try:
                conn.executemany(
                    "INSERT INTO facts(category, key, value) "
                    "VALUES (?, ?, ?)",
                    [("general", f"invoice_password_{i}",
                      "invoice secret")
                     for i in range(30)])
                conn.commit()
            finally:
                conn.close()
            start = time.perf_counter()
            hits = store.search_facts("invoice", limit=10)
            self.assertLess(time.perf_counter() - start, 5.0)
            self.assertEqual(len(hits), 10)
            self.assertTrue(all(
                "password" not in f["key"] for f in hits))

    def test_count_history_matches_true_total(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = _bulk_store(tmp, messages=300)
            self.assertEqual(
                store.count_history_matches("invoice"), 300)
            self.assertEqual(
                len(store.search_history("invoice", 50)), 50)
            self.assertEqual(store.count_history_matches(""), 0)
            self.assertEqual(store.count_history_matches("%"), 0)


class TestNotesContactsCaps(unittest.TestCase):
    def test_notes_list_and_search_caps_disclosed(self):
        import core.skills_notes as sn

        rows = [{
            "id": i, "key": f"20260101-{i:06d}",
            "value": json.dumps({
                "title": f"Note {i} invoice",
                "text": "invoice body", "added": "2026-01-01"}),
        } for i in range(300)]
        with mock.patch.object(
                sn, "_facts", lambda category: list(rows)):
            listed = sn.notes(action="list")
            searched = sn.notes(action="search", query="invoice")
        self.assertIn("Notes (300):", listed)
        self.assertIn("250 more notes not shown", listed)
        self.assertLess(len(listed), 6000)
        self.assertIn("(300):", searched)
        self.assertIn("Showing the first 5 of 300 matches", searched)

    def test_contacts_voice_json_capped_with_total(self):
        import core.skills_admin_schedules as sas

        people = [{
            "person": f"Person {i:04d}",
            "details": [f"phone: +91 90000{i:05d}"],
        } for i in range(1000)]
        with mock.patch.object(
                sas, "list_contacts", lambda: list(people)):
            payload = json.loads(sas.list_contacts_voice())
        self.assertEqual(payload["total"], 1000)
        self.assertTrue(payload["truncated"])
        self.assertEqual(len(payload["contacts"]), 100)
        self.assertIn("980 more", payload["message"])


class TestDiskIndexScale(unittest.TestCase):
    def test_index_refresh_search_and_reset_at_scale(self):
        import core.disk_index as di
        from core.document_memory import reset_document_store

        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "docs")
            os.makedirs(root)
            for i in range(300):
                with open(os.path.join(
                        root, f"file{i:04d}.txt"), "w") as handle:
                    handle.write(
                        f"invoice total payment meeting {i} " * 10)
            kdb = os.path.join(tmp, "knowledge.db")
            di.set_data_dir(tmp)
            try:
                start = time.perf_counter()
                result = di.index_files(
                    folders=root, knowledge_db_path=kdb)
                self.assertLess(time.perf_counter() - start, 20.0)
                self.assertIn("300 new", result)
                start = time.perf_counter()
                again = di.index_files(
                    folders=root, knowledge_db_path=kdb)
                self.assertLess(time.perf_counter() - start, 10.0)
                self.assertIn("300 unchanged", again)
                capped = di.search_indexed_files("invoice", 5)
                self.assertIn("Found 5 indexed file(s)", capped)
                self.assertIn("More matches exist", capped)
                full = di.search_indexed_files("invoice", 50)
                self.assertIn("More matches exist", full)
                reset = reset_document_store(db_path=kdb)
                self.assertEqual(reset["files"], 300)
                self.assertEqual(reset["passages"], 300)
            finally:
                di.set_data_dir(None)

    def test_search_no_more_line_when_all_shown(self):
        import core.disk_index as di

        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "docs")
            os.makedirs(root)
            for i in range(3):
                with open(os.path.join(
                        root, f"file{i}.txt"), "w") as handle:
                    handle.write("invoice total")
            di.set_data_dir(tmp)
            try:
                di.index_files(
                    folders=root,
                    knowledge_db_path=os.path.join(tmp, "k.db"))
                result = di.search_indexed_files("invoice", 10)
            finally:
                di.set_data_dir(None)
            self.assertIn("Found 3 indexed file(s)", result)
            self.assertNotIn("More matches exist", result)


class TestKnowledgeBulk(unittest.TestCase):
    def test_bulk_delete_and_count_passages(self):
        from core.memory.knowledge import KnowledgeStore

        with tempfile.TemporaryDirectory() as tmp:
            store = KnowledgeStore(
                db_path=os.path.join(tmp, "k.db"))
            for i in range(50):
                store.replace_documents_by_source(
                    f"/docs/file{i}.txt",
                    [(f"disk:{i}:0", f"file{i}.txt",
                      "invoice passage", f"/docs/file{i}.txt",
                      "local")],
                    mtime=1.0, size=10, passages=1)
            self.assertEqual(
                store.count_document_passages("/docs/file7.txt"), 1)
            removed = store.delete_documents_by_sources(
                [f"/docs/file{i}.txt" for i in range(50)])
            self.assertEqual(removed["documents"], 50)
            self.assertEqual(removed["files"], 50)
            self.assertEqual(
                store.count_document_passages("/docs/file7.txt"), 0)
            store.close()

    def test_failed_write_rolls_back_on_reused_connection(self):
        from core.memory.knowledge import KnowledgeStore

        with tempfile.TemporaryDirectory() as tmp:
            store = KnowledgeStore(
                db_path=os.path.join(tmp, "k.db"))
            store.add_document(
                "disk:1:0", "a.txt", "invoice", "/docs/a.txt",
                "local")
            with self.assertRaises(Exception):
                store.replace_documents_by_source(
                    "/docs/a.txt",
                    [("disk:1:0", "a.txt", None, "/docs/a.txt",
                      "local")])
            self.assertEqual(
                store.count_document_passages("/docs/a.txt"), 1)
            store.close()


class TestMemoryFilesCache(unittest.TestCase):
    def test_list_facts_cache_invalidates_on_change(self):
        from core.memory import memory_files as mf

        with tempfile.TemporaryDirectory() as tmp:
            record = {
                "category": "people", "key": "Ada",
                "kind": "person", "source": "user_stated",
                "value": "Ada - friend"}
            path, _wrote = mf.write_fact(record, base=tmp)
            records, skipped = mf.list_facts(base=tmp)
            self.assertEqual(skipped, 0)
            self.assertEqual(records[0]["value"], "Ada - friend")
            records[0]["value"] = "mutated by caller"
            again, _skipped = mf.list_facts(base=tmp)
            self.assertEqual(again[0]["value"], "Ada - friend")
            record["value"] = "Ada - sister"
            mf.write_fact(record, base=tmp)
            stat = os.stat(path)
            os.utime(path, ns=(stat.st_atime_ns,
                               stat.st_mtime_ns + 1_000_000))
            changed, _skipped = mf.list_facts(base=tmp)
            self.assertEqual(changed[0]["value"], "Ada - sister")
            os.remove(path)
            gone, _skipped = mf.list_facts(base=tmp)
            self.assertEqual(gone, [])


class TestSecretShapeStillFires(unittest.TestCase):
    def test_prefix_entropy_and_plain_word(self):
        from core.confirm_gate_scrub import _looks_like_secret

        self.assertTrue(_looks_like_secret("sk-proj-abc"))
        self.assertTrue(_looks_like_secret("eyJhbGciOiJIUzI1NiJ9"))
        self.assertTrue(_looks_like_secret(
            "aB3dF6hJ9kL2mN5pQ8sT1vW4xY7zA0cE"))
        self.assertFalse(_looks_like_secret(
            "internationalisation"))
        self.assertFalse(_looks_like_secret("invoice"))
        self.assertFalse(_looks_like_secret(
            "meeting-notes-2026-01-01-final-version"))


class TestGuiRenderCaps(unittest.TestCase):
    def test_notes_page_renders_first_500_with_honest_count(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        import pathlib
        import sys
        import types

        root = pathlib.Path(__file__).resolve().parent.parent
        for name, path in (
                ("voice_assistant", root),
                ("voice_assistant.core", root / "core"),
                ("voice_assistant.gui", root / "gui")):
            if name not in sys.modules:
                pkg = types.ModuleType(name)
                pkg.__path__ = [str(path)]
                sys.modules[name] = pkg
        from PySide6.QtWidgets import QApplication
        from gui.window_pages_p5 import NotesPage

        app = QApplication.instance() or QApplication([])
        entries = [{
            "key": f"note-{i:04d}", "title": f"Note {i}",
            "text": "body", "added": "2026-01-01",
            "pinned": False, "edited": "",
        } for i in range(600)]
        page = NotesPage(None, providers={
            "load": lambda: (list(entries), 0)})
        try:
            page.show()
            page.refresh()
            app.processEvents()
            self.assertEqual(page._notes_list.count(), 500)
            self.assertIn(
                "Showing first 500 of 600 notes",
                page._count_label.text())
        finally:
            page.deleteLater()
            app.processEvents()


if __name__ == "__main__":
    unittest.main()
