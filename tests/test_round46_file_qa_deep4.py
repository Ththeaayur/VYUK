import os
import sqlite3
import sys
import tempfile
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


class ForgetDeletedTests(unittest.TestCase):
    def test_forget_deleted_file_removes_passages(self):
        with tempfile.TemporaryDirectory() as folder:
            db, src = synced(folder)
            os.remove(src)
            out = dm.forget_documents(src, db_path=db)
            self.assertTrue(out["ok"])
            self.assertEqual(out["kind"], "file")
            self.assertEqual(out["passages_removed"], 1)
            self.assertEqual(out["verified_remaining"], 0)
            self.assertEqual(
                dm.get_document_passages(src, db_path=db)["count"], 0)

    def test_forget_deleted_folder_removes_passages(self):
        with tempfile.TemporaryDirectory() as folder:
            db, src = synced(folder, os.path.join("sub", "a.txt"))
            sub = os.path.join(folder, "sub")
            os.remove(src)
            os.rmdir(sub)
            out = dm.forget_documents(sub, db_path=db)
            self.assertTrue(out["ok"])
            self.assertEqual(out["kind"], "folder")
            self.assertEqual(out["files_removed"], 1)
            self.assertEqual(out["passages_removed"], 1)
            self.assertEqual(
                dm.get_document_passages(src, db_path=db)["count"], 0)

    def test_forget_missing_never_indexed_still_refuses(self):
        with tempfile.TemporaryDirectory() as folder:
            db = os.path.join(folder, "k.db")
            out = dm.forget_documents(
                os.path.join(folder, "nope.txt"), db_path=db)
            self.assertFalse(out["ok"])
            out = dm.forget_documents(
                os.path.join(folder, "nope"), db_path=db)
            self.assertFalse(out["ok"])

    def test_forget_spelling_variants(self):
        with tempfile.TemporaryDirectory() as folder:
            db, src = synced(folder, "Report.txt")
            out = dm.forget_documents(src.lower() + ".", db_path=db)
            self.assertTrue(out["ok"])
            self.assertEqual(out["passages_removed"], 1)
            db, src = synced(folder, "b.txt")
            with mock.patch.dict(os.environ, {"HO_DIR": folder}):
                out = dm.forget_documents(
                    "$HO_DIR/b.txt", db_path=db)
            self.assertTrue(out["ok"])
            self.assertEqual(out["passages_removed"], 1)

    def test_forget_broken_symlink_removes_target_passages(self):
        with tempfile.TemporaryDirectory() as folder:
            db, src = synced(folder)
            link = os.path.join(folder, "link.txt")
            os.symlink(src, link)
            os.remove(src)
            out = dm.forget_documents(link, db_path=db)
            self.assertTrue(out["ok"])
            self.assertEqual(out["passages_removed"], 1)
            self.assertEqual(
                dm.get_document_passages(src, db_path=db)["count"], 0)

    def test_forget_deleted_protected_row_removes_it(self):
        with tempfile.TemporaryDirectory() as folder:
            db = os.path.join(folder, "k.db")
            cred = os.path.join(folder, "credentials.json")
            store = dm._store(db_path=db)
            store.add_document(
                "disk:aaaa:0", "credentials.json",
                "invoice secret", cred, "local")
            out = dm.forget_documents(cred, db_path=db)
            self.assertTrue(out["ok"])
            self.assertEqual(out["passages_removed"], 1)


class IndexFolderShapeTests(unittest.TestCase):
    def test_empty_or_junk_folder_never_refreshes_roots(self):
        with mock.patch.object(dm, "index_files") as index:
            for bad in (None, "", "   ", 123, ["/x"], {"a": 1}):
                out = dm.index_folder(bad, db_path="/tmp/x.db")
                self.assertIn("No folder was given", out)
            index.assert_not_called()

    def test_file_or_missing_folder_refused_plainly(self):
        with tempfile.TemporaryDirectory() as folder:
            src = os.path.join(folder, "a.txt")
            Path(src).write_text("invoice", encoding="utf-8")
            with mock.patch.object(dm, "index_files") as index:
                for bad in (src, os.path.join(folder, "nope")):
                    out = dm.index_folder(bad, db_path="/tmp/x.db")
                    self.assertIn("not a folder", out)
                index.assert_not_called()


class PurgeShapeTests(unittest.TestCase):
    def test_string_seen_or_roots_purges_nothing(self):
        with tempfile.TemporaryDirectory() as folder:
            db, src = synced(folder)
            self.assertEqual(
                dm.purge_vanished(src, [folder], db_path=db)["files"], 0)
            self.assertEqual(
                dm.purge_vanished(set(), folder, db_path=db)["files"], 0)
            self.assertEqual(
                dm.purge_vanished({src: 1}, [folder],
                                  db_path=db)["files"], 0)
            self.assertEqual(
                dm.get_document_passages(src, db_path=db)["count"], 1)

    def test_root_trailing_slash_still_purges_vanished(self):
        with tempfile.TemporaryDirectory() as folder:
            db, src = synced(folder)
            out = dm.purge_vanished(
                set(), [folder + os.sep], db_path=db)
            self.assertEqual(out["files"], 1)
            self.assertEqual(
                dm.get_document_passages(src, db_path=db)["count"], 0)

    def test_purge_file_spelling_variant_and_shapes(self):
        with tempfile.TemporaryDirectory() as folder:
            db, src = synced(folder, "Report.txt")
            out = dm.purge_file(src.lower(), db_path=db)
            self.assertTrue(out["ok"])
            self.assertEqual(out["passages"], 1)
            self.assertFalse(dm.purge_file(None, db_path=db)["ok"])
            self.assertFalse(dm.purge_file("", db_path=db)["ok"])


class SyncHonestyTests(unittest.TestCase):
    def test_junk_stat_refused_plainly(self):
        with tempfile.TemporaryDirectory() as folder:
            db, src = synced(folder)

            class Junk:
                st_mtime = "x"
                st_size = "y"

            out = dm.sync_file(src, stat=Junk(), db_path=db)
            self.assertFalse(out["ok"])
            self.assertIn("could not be read", out["reason"])
            self.assertEqual(
                dm.get_document_passages(src, db_path=db)["count"], 1)

    def test_unchanged_state_with_rows_gone_resyncs(self):
        with tempfile.TemporaryDirectory() as folder:
            db, src = synced(folder)
            conn = sqlite3.connect(db)
            conn.execute("DELETE FROM documents")
            conn.commit()
            conn.close()
            dm._STORE_CACHE.clear()
            self.assertEqual(
                dm.list_documents(db_path=db)["total_passages"], 0)
            out = dm.sync_file(src, db_path=db)
            self.assertEqual(out["status"], "updated")
            self.assertEqual(out["passages"], 1)
            self.assertEqual(
                dm.get_document_passages(src, db_path=db)["count"], 1)
            self.assertEqual(
                dm.list_documents(db_path=db)["total_passages"], 1)
            self.assertEqual(
                dm.document_memory_status(db_path=db)["passages"], 1)

    def test_non_path_shapes_refused_plainly(self):
        with tempfile.TemporaryDirectory() as folder:
            db = os.path.join(folder, "k.db")
            self.assertFalse(dm.sync_file(None, db_path=db)["ok"])
            self.assertFalse(dm.sync_file(123, db_path=db)["ok"])
            text, reason = dm.extract_file_text(None)
            self.assertIsNone(text)
            self.assertEqual(reason, "no file given")
            self.assertEqual(
                dm.get_document_passages(None, db_path=db)["count"], 0)


class PassageSpellingTests(unittest.TestCase):
    def test_case_dot_and_link_spellings_find_passages(self):
        with tempfile.TemporaryDirectory() as folder:
            db, src = synced(folder, "Report.txt")
            link = os.path.join(folder, "link.txt")
            os.symlink(src, link)
            for variant in (src.lower(), src + ".", src + " ", link):
                self.assertEqual(
                    dm.get_document_passages(
                        variant, db_path=db)["count"], 1, variant)

    def test_exact_case_wins_between_case_variants(self):
        with tempfile.TemporaryDirectory() as folder:
            db, upper = synced(folder, "Report.txt", "alpha invoice")
            lower = os.path.join(folder, "report.txt")
            Path(lower).write_text("beta invoice", encoding="utf-8")
            dm.sync_file(lower, db_path=db)
            got = dm.get_document_passages(upper, db_path=db)
            self.assertEqual(got["passages"][0]["passage"],
                             "alpha invoice")
            got = dm.get_document_passages(lower, db_path=db)
            self.assertEqual(got["passages"][0]["passage"],
                             "beta invoice")


class AnswerShapeTests(unittest.TestCase):
    def _search(self, passage):
        def search(query, limit=10):
            return {"results": [{
                "source": "/x/notes.txt", "title": "notes.txt",
                "passage": passage, "doc_id": "disk:abc:0"}],
                "semantic_available": True}
        return search

    def test_bidi_controls_stripped_from_quoted_passage(self):
        out = fq.answer_file_question(
            "invoice total",
            search=self._search("invoice \u202etotal 42\u202c fake"),
            roots=lambda: ["/x"])
        self.assertNotIn("\u202e", out)
        self.assertNotIn("\u202c", out)
        self.assertIn("invoice total 42 fake", out)

    def test_non_text_passage_never_quoted_as_repr(self):
        out = fq.answer_file_question(
            "12345", search=self._search(12345),
            roots=lambda: ["/x"])
        self.assertIn("couldn't find", out)
        self.assertNotIn("12345", out.split("Indexed")[0])

    def test_decimal_and_thousands_tokens_ground(self):
        self.assertIn("3.14", fq._tokens("pi is 3.14"))
        self.assertNotIn("14", fq._tokens("pi is 3.14"))
        self.assertIn("1000", fq._tokens("total 1,000"))
        self.assertIn("7", fq._tokens("gate 7"))


class PhotoShapeTests(unittest.TestCase):
    def test_year_zero_named_not_raised(self):
        out = fq.collect_photo_evidence("photos from march 0000")
        self.assertIn("real year", out["photo_note"])

    def test_forget_photos_count_shapes(self):
        for bad in ("false", -5, True, 2.5, None):
            out = fq.forget_photos(
                True, count_fn=lambda: "3 photos",
                forget_fn=lambda bad=bad: bad)
            self.assertIn("couldn't forget", out, bad)
        out = fq.forget_photos(
            True, count_fn=lambda: "3 photos", forget_fn=lambda: 3)
        self.assertIn("3 photo(s) dropped", out)

    def test_duplicate_person_record_not_ambiguous(self):
        out = fq.resolve_person_birthday(
            "dad",
            people=[{"key": "Dad", "value": "father"},
                    {"key": "Dad", "value": "father"}],
            facts=[{"category": "family", "key": "Dad birthday",
                    "value": "3 March"}])
        self.assertTrue(out["ok"])
        self.assertEqual((out["month"], out["day"]), (3, 3))

    def test_birthday_fact_needs_whole_person_name(self):
        out = fq.resolve_person_birthday(
            "al",
            people=[{"key": "Al", "value": "friend"}],
            facts=[{"category": "x", "key": "also",
                    "value": "birthday 3 March"}])
        self.assertFalse(out["ok"])
        self.assertEqual(out["reason"], "no_birthday")


class IntakeSpellingTests(unittest.TestCase):
    def tearDown(self):
        fq.clear_current_files()

    def test_executable_trailing_dot_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            evil = os.path.join(folder, "evil.exe.")
            Path(evil).write_text("x", encoding="utf-8")
            out = fq.set_current_files([evil])
            self.assertEqual(out["accepted"], [])
            self.assertIn("executables", out["refused"][0]["reason"])

    def test_image_trailing_dot_still_held(self):
        with tempfile.TemporaryDirectory() as folder:
            pic = os.path.join(folder, "pic.png.")
            Path(pic).write_bytes(b"png")
            out = fq.set_current_files([pic])
            self.assertEqual(len(out["accepted"]), 1)
            self.assertTrue(out["accepted"][0]["image_held"])


if __name__ == "__main__":
    unittest.main()
