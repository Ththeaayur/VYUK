import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import document_memory as dm
from core import file_qa as fq


def synced(folder, name="a.txt", text="invoice total 42"):
    db = os.path.join(folder, "k.db")
    src = os.path.join(folder, name)
    Path(src).parent.mkdir(parents=True, exist_ok=True)
    Path(src).write_text(text, encoding="utf-8")
    dm.sync_file(src, db_path=db)
    return db, src


class SyncSuppliedTextTests(unittest.TestCase):
    def test_executable_and_image_text_never_indexed(self):
        with tempfile.TemporaryDirectory() as folder:
            db = os.path.join(folder, "k.db")
            for name in ("evil.exe", "pic.png", "run.sh"):
                src = os.path.join(folder, name)
                Path(src).write_text("secret invoice", encoding="utf-8")
                out = dm.sync_file(src, text="secret invoice",
                                   db_path=db)
                self.assertEqual(out["status"], "skipped", name)
                self.assertEqual(out["passages"], 0, name)
                self.assertEqual(
                    dm.get_document_passages(src, db_path=db)["count"],
                    0, name)
            self.assertEqual(
                dm.search_documents("secret invoice",
                                    db_path=db)["results"], [])

    def test_folder_text_never_indexed_and_stale_dropped(self):
        with tempfile.TemporaryDirectory() as folder:
            db, src = synced(folder, os.path.join("dir.txt", "a.txt"))
            folder_path = os.path.join(folder, "dir.txt")
            out = dm.sync_file(folder_path, text="invoice",
                               db_path=db)
            self.assertEqual(out["status"], "skipped")
            self.assertIn("not a file", out["reason"])
            self.assertEqual(
                dm.get_document_passages(
                    folder_path, db_path=db)["count"], 0)
            self.assertEqual(
                dm.get_document_passages(src, db_path=db)["count"], 1)

    def test_huge_stat_numbers_refused_plainly(self):
        with tempfile.TemporaryDirectory() as folder:
            db, src = synced(folder)

            class HugeMtime:
                st_mtime = 10 ** 400
                st_size = 16

            class HugeSize:
                st_mtime = 1.0
                st_size = 10 ** 400

            for stat in (HugeMtime(), HugeSize()):
                out = dm.sync_file(src, stat=stat, db_path=db)
                self.assertFalse(out["ok"])
                self.assertIn("could not be read", out["reason"])
            self.assertEqual(
                dm.get_document_passages(src, db_path=db)["count"], 1)


class RootBoundTests(unittest.TestCase):
    def test_purge_vanished_under_filesystem_root(self):
        with tempfile.TemporaryDirectory() as folder:
            db, src = synced(folder)
            out = dm.purge_vanished(set(), ["/"], db_path=db)
            self.assertEqual(out["files"], 1)
            self.assertEqual(
                dm.get_document_passages(src, db_path=db)["count"], 0)

    def test_forget_filesystem_root_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            db, src = synced(folder)
            for root in ("/", "\\", "C:\\", "C:"):
                out = dm.forget_documents(root, db_path=db)
                self.assertFalse(out["ok"], root)
                self.assertIn("root of the drive", out["reason"])
            self.assertEqual(
                dm.get_document_passages(src, db_path=db)["count"], 1)

    def test_index_filesystem_root_refused(self):
        with mock.patch.object(dm, "index_files") as index:
            for root in ("/", "C:\\"):
                out = dm.index_folder(root, db_path="/tmp/x.db")
                self.assertIn("root of the drive", out)
            index.assert_not_called()


class AmbiguousSpellingTests(unittest.TestCase):
    def _both(self, folder):
        db, upper = synced(folder, "Report.txt", "alpha invoice")
        lower = os.path.join(folder, "report.txt")
        Path(lower).write_text("beta invoice", encoding="utf-8")
        dm.sync_file(lower, db_path=db)
        return db, upper, lower

    def test_passages_ambiguous_spelling_named(self):
        with tempfile.TemporaryDirectory() as folder:
            db, _upper, _lower = self._both(folder)
            out = dm.get_document_passages(
                os.path.join(folder, "REPORT.txt"), db_path=db)
            self.assertEqual(out["count"], 0)
            self.assertTrue(out["ambiguous"])
            self.assertEqual(len(out["candidates"]), 2)

    def test_forget_and_purge_ambiguous_delete_nothing(self):
        with tempfile.TemporaryDirectory() as folder:
            db, upper, lower = self._both(folder)
            variant = os.path.join(folder, "REPORT.txt")
            out = dm.forget_documents(variant, db_path=db)
            self.assertFalse(out["ok"])
            self.assertEqual(len(out["candidates"]), 2)
            out = dm.purge_file(variant, db_path=db)
            self.assertFalse(out["ok"])
            self.assertEqual(
                dm.get_document_passages(upper, db_path=db)["count"], 1)
            self.assertEqual(
                dm.get_document_passages(lower, db_path=db)["count"], 1)
            out = dm.forget_documents(upper, db_path=db)
            self.assertTrue(out["ok"])
            self.assertEqual(
                dm.get_document_passages(lower, db_path=db)["count"], 1)


class SendToBoundTests(unittest.TestCase):
    def test_huge_path_never_claimed_delivered(self):
        with tempfile.TemporaryDirectory() as folder:
            with mock.patch.object(fq, "_data_dir",
                                   return_value=folder):
                out = fq.deliver_to_running_instance(
                    ["/x/" + "a" * 2000000 + ".txt"])
                self.assertFalse(out["delivered"])
                out = fq.deliver_to_running_instance(
                    ["/x/" + "a" * 2000000 + ".txt", "/y/real.txt"])
                self.assertTrue(out["delivered"])
                self.assertEqual(fq.collect_send_to_inbox(),
                                 ["/y/real.txt"])

    def test_duplicate_keys_and_junk_entries_dropped(self):
        with tempfile.TemporaryDirectory() as folder:
            inbox = os.path.join(folder, "send_to_inbox.json")
            with mock.patch.object(fq, "_data_dir",
                                   return_value=folder):
                Path(inbox).write_text(
                    '[{"path": "/a.txt", "path": "/b.txt", '
                    '"ts": %f}]' % time.time(), encoding="utf-8")
                self.assertEqual(fq.collect_send_to_inbox(), [])
            entries = fq._send_to_entries(
                [{"path": "/a.txt", "ts": "now"},
                 {"path": "/b.txt", "ts": True},
                 {"path": "x" * 9000, "ts": 100},
                 {"path": "/c.txt", "ts": 100}], 100)
            self.assertEqual([e["path"] for e in entries], ["/c.txt"])


class PhotoShapeTests(unittest.TestCase):
    def test_december_9999_and_unknown_month_named(self):
        out = fq.collect_photo_evidence("photos from december 9999")
        self.assertIn("photo", out["photo_note"].lower())
        out = fq.collect_photo_evidence("photos from banana 2024")
        self.assertIn("real month", out["photo_note"])

    def test_junk_search_shapes_never_raise(self):
        out = fq.collect_photo_evidence(
            "photo from dad's birthday",
            people=[{"key": "Dad", "value": "father"}],
            facts=[{"category": "f", "key": "Dad birthday",
                    "value": "3 March"}],
            search_fn=lambda m, d, window_days=3, limit=10: {
                "results": [], "checked": "x", "roots": [123],
                "no_exif_date": None, "available": True})
        self.assertIn("checked 0", out["photo_note"])
        out = fq.collect_photo_evidence(
            "photos of beach",
            name_search_fn=lambda q, limit=10: {
                "results": "junk", "checked": "x",
                "available": "false"})
        self.assertEqual(out["photo_results"], [])
        self.assertIn("No photos are indexed", out["photo_note"])


class EchoShapeTests(unittest.TestCase):
    def test_search_exception_echo_clean_and_capped(self):
        def boom(query, limit=10):
            raise RuntimeError("x\u202e" + "y" * 5000)

        out = fq.answer_file_question(
            "invoice", search=boom, roots=lambda: ["/a"])
        self.assertNotIn("\u202e", out)
        self.assertLess(len(out), 500)

    def test_person_and_status_echoes_clean(self):
        out = fq.resolve_person_birthday(
            "x\u202e" + "y" * 5000, people=[], facts=[])
        self.assertNotIn("\u202e", out["ask"])
        self.assertLess(len(out["ask"]), 300)
        out = fq.forget_photos(False, count_fn=lambda: {"n": 3},
                               forget_fn=lambda: 0)
        self.assertNotIn("{'n'", out)
        out = fq.forget_photos(
            False, count_fn=lambda: "3\u202e photos",
            forget_fn=lambda: 0)
        self.assertNotIn("\u202e", out)


class NamedFileTests(unittest.TestCase):
    def _search(self, results):
        return lambda query, limit=10: {
            "results": results, "semantic_available": True}

    def test_quoted_bare_name_never_reads_cwd(self):
        read = mock.Mock(return_value=("cwd invoice 999", ""))
        out = fq.answer_file_question(
            '"report.txt" invoice total',
            search=self._search([{
                "source": "/docs/report.txt", "title": "report.txt",
                "passage": "invoice total 42",
                "doc_id": "disk:aa:0"}]),
            roots=lambda: ["/docs"], read_file=read)
        read.assert_not_called()
        self.assertIn("42", out)
        self.assertNotIn("999", out)

    def test_same_basename_sources_named_ambiguous(self):
        out = fq.answer_file_question(
            "report.txt invoice total",
            search=self._search([
                {"source": "/a/report.txt", "title": "report.txt",
                 "passage": "invoice total 111",
                 "doc_id": "disk:aa:0"},
                {"source": "/b/report.txt", "title": "report.txt",
                 "passage": "invoice total 222",
                 "doc_id": "disk:bb:0"}]),
            roots=lambda: ["/a", "/b"])
        self.assertIn("More than one indexed file", out)
        self.assertIn("/a/report.txt", out)
        self.assertIn("/b/report.txt", out)
        self.assertIn("111", out)
        self.assertIn("222", out)


if __name__ == "__main__":
    unittest.main()
