import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import document_memory as dm
from core import file_qa as fq
from core.disk_index import _decode_text_bytes


class ForgetShapeTests(unittest.TestCase):
    def test_empty_source_never_forgets_cwd(self):
        with tempfile.TemporaryDirectory() as folder:
            db = os.path.join(folder, "k.db")
            src = os.path.join(folder, "a.txt")
            Path(src).write_text("invoice total 42", encoding="utf-8")
            dm.sync_file(src, db_path=db)
            for bad in ("", "   ", None, 123, ["x"]):
                out = dm.forget_documents(bad, db_path=db)
                self.assertFalse(out["ok"], bad)
            self.assertEqual(
                dm.get_document_passages(src, db_path=db)["count"], 1)

    def test_forget_via_symlink_removes_target_passages(self):
        with tempfile.TemporaryDirectory() as folder:
            db = os.path.join(folder, "k.db")
            src = os.path.join(folder, "a.txt")
            Path(src).write_text("invoice total 42", encoding="utf-8")
            dm.sync_file(src, db_path=db)
            link = os.path.join(folder, "link.txt")
            os.symlink(src, link)
            out = dm.forget_documents(link, db_path=db)
            self.assertTrue(out["ok"])
            self.assertEqual(out["passages_removed"], 1)
            self.assertEqual(
                dm.get_document_passages(src, db_path=db)["count"], 0)


class SyncShapeTests(unittest.TestCase):
    def _synced(self, folder):
        db = os.path.join(folder, "k.db")
        src = os.path.join(folder, "a.txt")
        Path(src).write_text("invoice total 42", encoding="utf-8")
        dm.sync_file(src, db_path=db)
        return db, src

    def test_oversize_text_drops_stale_passages(self):
        with tempfile.TemporaryDirectory() as folder:
            db, src = self._synced(folder)
            out = dm.sync_file(
                src, text="x" * (dm.MAX_EXTRACT_CHARS + 1),
                db_path=db)
            self.assertEqual(out["status"], "skipped")
            self.assertEqual(out["removed"], 1)
            self.assertEqual(
                dm.search_documents("invoice", db_path=db)["results"],
                [])

    def test_non_text_text_never_indexed_as_repr(self):
        with tempfile.TemporaryDirectory() as folder:
            db, src = self._synced(folder)
            out = dm.sync_file(src, text=b"hello bytes", db_path=db)
            self.assertEqual(out["status"], "skipped")
            self.assertEqual(
                dm.get_document_passages(src, db_path=db)["count"], 0)

    def test_chunk_text_shapes_and_crlf(self):
        self.assertEqual(dm.chunk_text(12345), [])
        self.assertEqual(dm.chunk_text(b"hello"), [])
        self.assertEqual(dm.chunk_text("one\r\n\r\ntwo"),
                         ["one\n\ntwo"])


class ExtractShapeTests(unittest.TestCase):
    def test_office_result_shapes_never_raise_or_coerce(self):
        from core.desktop import document_convert
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "a.docx")
            Path(path).write_bytes(b"PK fake")
            for ret in (None, [], {"ok": True, "markdown": 12345},
                        {"ok": "false", "markdown": "hello"}):
                with mock.patch.object(
                        document_convert, "convert", return_value=ret):
                    text, reason = dm.extract_file_text(path)
                self.assertIsNone(text, ret)
                self.assertTrue(reason, ret)

    def test_trailing_dot_and_space_suffix_reads(self):
        with tempfile.TemporaryDirectory() as folder:
            for name in ("notes.txt.", "notes.txt "):
                path = os.path.join(folder, name)
                Path(path).write_text("hello invoice",
                                      encoding="utf-8")
                text, reason = dm.extract_file_text(path)
                self.assertEqual(text, "hello invoice", name)
                self.assertFalse(reason, name)

    def test_pdf_blank_page_named_not_silent(self):
        from core import pdf_common

        class Page:
            def __init__(self, text):
                self._text = text

            def extract_text(self):
                return self._text

        class Reader:
            pages = [Page("invoice total 42"), Page("")]

        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "a.pdf")
            Path(path).write_bytes(b"%PDF fake")
            with mock.patch.object(
                    pdf_common, "open_pdf_reader",
                    return_value=(Reader(), "", "")):
                text, reason = dm.extract_file_text(path)
            self.assertIn("invoice total 42", text)
            self.assertIn("page 2 had no extractable text", text)
            self.assertFalse(reason)

    def test_pdf_all_blank_still_no_text(self):
        from core import pdf_common

        class Page:
            def extract_text(self):
                return ""

        class Reader:
            pages = [Page(), Page()]

        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "a.pdf")
            Path(path).write_bytes(b"%PDF fake")
            with mock.patch.object(
                    pdf_common, "open_pdf_reader",
                    return_value=(Reader(), "", "")):
                text, reason = dm.extract_file_text(path)
            self.assertIsNone(text)
            self.assertIn("no extractable text", reason)


class EncodingTests(unittest.TestCase):
    def test_utf32_bom_reads(self):
        raw = "hello invoice".encode("utf-32")
        self.assertEqual(_decode_text_bytes(raw), "hello invoice")
        raw_be = b"\x00\x00\xfe\xff" + "hello invoice".encode(
            "utf-32-be")
        self.assertEqual(_decode_text_bytes(raw_be), "hello invoice")

    def test_ansi_log_reads_without_escapes(self):
        raw = b"\x1b[31mred invoice\x1b[0m plain text"
        self.assertEqual(_decode_text_bytes(raw),
                         "red invoice plain text")


class AnswerHonestyTests(unittest.TestCase):
    def test_direct_summary_truncation_named(self):
        big = "\n".join(f"line {i} invoice" for i in range(30000))
        out = fq.answer_file_question(
            'summarise "/tmp/big.txt"', roots=lambda: ["/tmp"],
            read_file=lambda p: (big, ""),
            summarise=lambda t: {"summary": "short"})
        self.assertIn("not included", out)

    def test_direct_hits_remainder_named(self):
        many = "\n".join(f"invoice total line {i}"
                         for i in range(20))
        out = fq.answer_file_question(
            'what does "/tmp/m.txt" say about invoice total',
            roots=lambda: ["/tmp"],
            read_file=lambda p: (many, ""))
        self.assertIn("15 more matching lines", out)

    def test_summary_shapes_fall_back_named(self):
        for record in ({"summary": 12345}, {"summary": ""},
                       ["x"], "text"):
            out = fq.answer_file_question(
                'summarise "/tmp/a.txt"', roots=lambda: ["/tmp"],
                read_file=lambda p: ("invoice total 42", ""),
                summarise=lambda t, r=record: r)
            self.assertIn("couldn't summarise", out, record)
            self.assertIn("invoice total 42", out, record)

    def test_topic_summary_scope_named(self):
        results = [{"passage": f"invoice total {i}",
                    "source": f"/docs/{i}.txt",
                    "title": f"{i}.txt"} for i in range(9)]
        out = fq.answer_file_question(
            "summarise invoice total", roots=lambda: ["/docs"],
            search=lambda q: {"available": True,
                              "results": results},
            summarise=lambda t: {"summary": "short"})
        self.assertIn("first 5 of 9", out)

    def test_location_bounds(self):
        self.assertEqual(fq._location({"page": 10 ** 30}, 0),
                         "passage 1")
        self.assertEqual(
            fq._location({"doc_id": "disk:ABCDEF0123:3"}, 0),
            "passage 4")


class RefAndRootTests(unittest.TestCase):
    def test_spaced_path_extracted_whole(self):
        self.assertEqual(
            fq._extract_file_ref(
                "what does C:\\My Documents\\report.txt say"),
            "C:\\My Documents\\report.txt")
        self.assertEqual(
            fq._extract_file_ref(
                "what does docs/my report.txt say about totals"),
            "docs/my report.txt")

    def test_root_containment_edges(self):
        self.assertTrue(fq._is_under_roots("/home/x/docs", ["/"]))
        self.assertTrue(fq._is_under_roots("C:\\docs", ["C:\\"]))
        self.assertFalse(
            fq._is_under_roots("/home/xy/docs", ["/home/x"]))


class IntakeTests(unittest.TestCase):
    def tearDown(self):
        fq.clear_current_files()

    def test_symlink_to_executable_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            exe = os.path.join(folder, "evil.exe")
            Path(exe).write_bytes(b"MZ hello")
            link = os.path.join(folder, "notes.txt")
            os.symlink(exe, link)
            out = fq.set_current_files([link])
            self.assertEqual(out["accepted"], [])
            self.assertEqual(len(out["refused"]), 1)

    def test_protected_handed_file_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            cred = os.path.join(folder, "credentials.json")
            Path(cred).write_text('{"secret": 1}', encoding="utf-8")
            out = fq.set_current_files([cred])
            self.assertEqual(out["accepted"], [])
            self.assertIn("protected", out["refused"][0]["reason"])

    def test_non_string_paths_refused_plainly(self):
        out = fq.set_current_files([123, None, b"/tmp/x.txt"])
        self.assertEqual(out["accepted"], [])
        self.assertEqual(len(out["refused"]), 3)
        for entry in out["refused"]:
            self.assertEqual(entry["path"], "")

    def test_deliver_non_string_paths_not_delivered(self):
        out = fq.deliver_to_running_instance([123, None])
        self.assertFalse(out["delivered"])


if __name__ == "__main__":
    unittest.main()
