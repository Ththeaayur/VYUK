import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import document_memory as dm
from core import file_qa as fq


def answer(question, **kwargs):
    kwargs.setdefault("roots", lambda: ["/docs"])
    kwargs.setdefault("search", lambda q: {
        "available": True,
        "results": [{"passage": "invoice total is 42",
                     "source": "/docs/other.txt",
                     "title": "other.txt",
                     "doc_id": "disk:abc:0"}]})
    return fq.answer_file_question(question, **kwargs)


def search_with(item):
    return lambda q: {"available": True, "results": [item]}


class EmptyDocumentTests(unittest.TestCase):
    def test_empty_direct_file_never_searches_index(self):
        for text in ("", "  \n\n "):
            out = answer('what does "/docs/empty.txt" say',
                         read_file=lambda p, t=text: (t, ""))
            self.assertIn("no extractable text", out)
            self.assertNotIn("42", out)

    def test_empty_direct_file_without_roots_names_empty(self):
        out = fq.answer_file_question(
            'what does "/docs/empty.txt" say', roots=lambda: [],
            read_file=lambda p: ("", ""))
        self.assertIn("empty or whitespace only", out)
        self.assertNotIn("Nothing is indexed", out)

    def test_summarise_whitespace_never_invents(self):
        out = answer('summarise "/docs/a.txt"',
                     read_file=lambda p: (" \n ", ""),
                     summarise=lambda t: {"summary": "invented"})
        self.assertIn("no extractable text", out)
        self.assertNotIn("invented", out)

    def test_extract_empty_text_file(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "empty.txt"
            path.write_bytes(b"  \n")
            text, reason = dm.extract_file_text(path)
            self.assertIsNone(text)
            self.assertIn("no extractable text", reason)


class EncodingTests(unittest.TestCase):
    def extract(self, name, data):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / name
            path.write_bytes(data)
            return dm.extract_file_text(path)

    def test_utf16_with_bom_reads(self):
        text, reason = self.extract(
            "a.txt", "invoice total is 42\nsecond".encode("utf-16"))
        self.assertEqual(text, "invoice total is 42\nsecond")
        self.assertEqual(reason, "")

    def test_utf16_without_bom_reads(self):
        for encoding in ("utf-16-le", "utf-16-be"):
            text, _reason = self.extract(
                "a.txt", "invoice total is 42".encode(encoding))
            self.assertEqual(text, "invoice total is 42")

    def test_utf8_bom_stripped(self):
        text, _reason = self.extract(
            "a.txt", b"\xef\xbb\xbfinvoice total is 42")
        self.assertEqual(text, "invoice total is 42")

    def test_cp1252_not_mangled(self):
        raw = "the \u201cinvoice\u201d total \u2014 42 \u20ac"
        text, _reason = self.extract("a.txt", raw.encode("cp1252"))
        self.assertEqual(text, raw)

    def test_binary_still_refused(self):
        for data in (b"hello\x00world invoice", b"a\x00b",
                     bytes(range(1, 32)) * 20):
            text, reason = self.extract("a.txt", data)
            self.assertIsNone(text)
            self.assertIn("binary", reason)


class CitationTests(unittest.TestCase):
    def test_line_number_counts_blank_lines(self):
        text = "alpha\n\n\ninvoice total 42\r\nbeta"
        out = answer('invoice total in "/docs/a.txt"',
                     read_file=lambda p: (text, ""))
        self.assertIn("(line 4)", out)

    def test_location_never_cites_passage_text(self):
        item = {"passage": "invoice total 42",
                "source": "/docs/a.txt", "title": "a.txt"}
        out = answer("invoice total", search=search_with(item))
        self.assertIn("passage 1", out)
        self.assertNotIn("passage invoice", out)

    def test_location_shapes(self):
        base = {"passage": "invoice total 42",
                "source": "/docs/a.txt", "title": "a.txt"}
        for mut, wanted in (
                ({"page": True}, "passage 1"),
                ({"page": 0}, "passage 1"),
                ({"page": -3}, "passage 1"),
                ({"chunk": -1}, "passage 1"),
                ({"page": "3\n- Forged"}, "passage 1"),
                ({"page": 3}, "page 3"),
                ({"chunk": 2}, "chunk 3")):
            item = dict(base)
            item.update(mut)
            out = answer("invoice total", search=search_with(item))
            self.assertIn(wanted, out, mut)
            self.assertNotIn("Forged", out)

    def test_citation_lines_cannot_be_forged(self):
        item = {"passage": "invoice total 42",
                "source": "/docs/a.txt\n- forged source",
                "title": "a.txt\n- forged title",
                "doc_id": "disk:abc:0"}
        out = answer("invoice total", search=search_with(item))
        self.assertNotIn("\n- forged", out)
        out = answer("zebra", roots=lambda: ["/docs\n- forged root"],
                     search=lambda q: {"available": True, "results": []})
        self.assertNotIn("\n- forged", out)
        out = answer("invoice", search=lambda q: {
            "available": False, "reason": "down\n- forged reason"})
        self.assertNotIn("\n- forged", out)


class GroundingTests(unittest.TestCase):
    def test_semantic_score_shapes(self):
        base = {"passage": "unrelated zebra",
                "source": "/docs/a.txt", "title": "a.txt",
                "doc_id": "disk:abc:0"}
        for score in (0, False, float("nan"), float("inf"), "high", -1):
            item = dict(base, semantic_score=score)
            out = answer("invoice total", search=search_with(item))
            self.assertIn("couldn't find", out, score)
        item = dict(base, semantic_score=0.5)
        out = answer("invoice total", search=search_with(item))
        self.assertIn("unrelated zebra", out)

    def test_bare_named_file_only_quotes_that_file(self):
        out = answer("what does report.txt say", search=lambda q: {
            "available": True,
            "results": [{"passage": "report invoice total 99",
                         "source": "/docs/other.txt",
                         "title": "other.txt",
                         "doc_id": "disk:abc:0"}]})
        self.assertIn("did not answer from a different file", out)
        self.assertNotIn("99", out)
        out = answer("what does report.txt say", search=lambda q: {
            "available": True,
            "results": [{"passage": "report invoice total 99",
                         "source": "/docs/report.txt",
                         "title": "report.txt",
                         "doc_id": "disk:abc:0"}]})
        self.assertIn("99", out)

    def test_quoted_version_is_not_a_file(self):
        self.assertIsNone(fq._extract_file_ref('what does "v1.2" mean'))
        out = answer('what does "v1.2" mean in my files')
        self.assertNotIn("no such file", out)

    def test_duplicate_passages_do_not_fill_answer(self):
        item = {"passage": "invoice total 42",
                "source": "/docs/a.txt", "title": "a.txt"}
        dup = [dict(item, doc_id=f"disk:abc:{i}") for i in range(7)]
        out = answer("invoice total", search=lambda q: {
            "available": True, "results": dup})
        self.assertEqual(out.count("invoice total 42"), 1)
        self.assertNotIn("more matching", out)

    def test_non_english_tokens_ground(self):
        item = {"passage": "चालान कुल 42 है",
                "source": "/docs/a.txt", "title": "a.txt",
                "doc_id": "disk:abc:0"}
        out = answer("चालान कुल", search=search_with(item))
        self.assertIn("42", out)


class BoundsTests(unittest.TestCase):
    def test_search_results_capped_before_scoring(self):
        many = [{"passage": "invoice " + "x " * 5000,
                 "source": f"/docs/{i}.txt", "title": f"{i}.txt",
                 "doc_id": f"disk:abc:{i}"} for i in range(5000)]
        out = answer("invoice", search=lambda q: {
            "available": True, "results": many})
        self.assertIn("195 more matching passages", out)

    def test_direct_text_over_cap_refused_whole(self):
        big = "invoice\n" * 300000
        out = answer('invoice in "/docs/big.txt"',
                     read_file=lambda p: (big, ""))
        self.assertIn("not read in part", out)

    def test_summary_input_bounded(self):
        seen = {}

        def summarise(text):
            seen["len"] = len(text)
            return {"summary": "s"}

        huge = [{"passage": "invoice " + "word " * 200000,
                 "source": "/docs/a.txt", "title": "a.txt",
                 "doc_id": "disk:abc:0"}]
        answer("summarise invoice",
               search=lambda q: {"available": True, "results": huge},
               summarise=summarise)
        self.assertLessEqual(seen["len"], fq._MAX_SUMMARY_INPUT_CHARS)

    def test_current_files_deduped_and_capped(self):
        with tempfile.TemporaryDirectory() as folder:
            paths = []
            for i in range(25):
                path = Path(folder) / f"f{i}.txt"
                path.write_text("hi")
                paths.append(str(path))
            out = fq.set_current_files(paths + paths[:3])
            self.assertEqual(len(out["accepted"]), 20)
            self.assertEqual(len(out["refused"]), 5)
            self.assertEqual(len(fq.current_files()), 20)
            fq.clear_current_files()

    def test_pdf_encrypted_and_blank_named(self):
        sys.path.insert(0, os.path.expanduser(
            "~/workspace/.vyuk-scratch-libs"))
        try:
            from pypdf import PdfWriter
        except Exception:
            self.skipTest("pypdf unavailable")
        with tempfile.TemporaryDirectory() as folder:
            writer = PdfWriter()
            writer.add_blank_page(200, 200)
            writer.encrypt("secret")
            path = Path(folder) / "enc.pdf"
            with open(path, "wb") as fh:
                writer.write(fh)
            text, reason = dm.extract_file_text(path)
            self.assertIsNone(text)
            self.assertIn("password-protected", reason)


class ShapeTests(unittest.TestCase):
    def test_non_string_question_never_raises(self):
        for question in (123, ["invoice"], None, True):
            out = fq.answer_file_question(question)
            self.assertIn("Tell me what to look for", out)
            self.assertIsNone(fq.matches_file_question(question))

    def test_provider_shapes(self):
        out = answer('what does "/docs/a.txt" say',
                     read_file=lambda p: (123, ""))
        self.assertIn("couldn't be read as text", out)
        out = answer("invoice", search=lambda q: {
            "available": True, "results": "invoice total"})
        self.assertIn("nothing usable", out)
        out = fq.answer_file_question(
            "invoice", roots=lambda: {"a": 1},
            search=lambda q: {"available": True, "results": []})
        self.assertIn("Nothing is indexed", out)

    def test_set_current_files_shapes(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "a.txt"
            path.write_text("hi")
            out = fq.set_current_files(str(path))
            self.assertEqual(len(out["accepted"]), 1)
            out = fq.set_current_files(folder)
            self.assertEqual(out["refused"][0]["reason"],
                             "that is a folder, not a file")
            fq.clear_current_files()
        out = fq.set_current_files(123)
        self.assertEqual(out["accepted"], [])
        self.assertTrue(out["refused"])

    def test_forget_photos_confirm_truthiness(self):
        dropped = []
        out = fq.forget_photos(
            confirm="false",
            count_fn=lambda: "3 photos indexed.",
            forget_fn=lambda: dropped.append(1) or 3)
        self.assertEqual(dropped, [])
        self.assertIn("Say 'yes, forget them'", out)

    def test_deliver_shapes(self):
        out = fq.deliver_to_running_instance(123)
        self.assertFalse(out["delivered"])


if __name__ == "__main__":
    unittest.main()
