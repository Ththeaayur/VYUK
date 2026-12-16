import hashlib
import os
import sqlite3
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


class XlsxValidityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def _write(self, name="book.xlsx", months=None, income=None,
               outgoings=None):
        from core.brain import proof_chains as pc
        from core.proof_chain_tools import write_spreadsheet_handler
        path = os.path.join(self.tmp, name)
        with mock.patch.object(
                pc, "libreoffice_engine_values",
                return_value={"ok": False,
                              "reason": "no calc engine in test"}):
            out = write_spreadsheet_handler(
                path, months or ["Jan", "Feb"],
                income if income is not None else [100, 200],
                outgoings if outgoings is not None else [40, 50])
        return path, out

    def test_formula_shaped_labels_stay_text(self):
        from openpyxl import load_workbook
        labels = ["=1+1", "+2+2", "-3+3", "@SUM(A1:A2)",
                  "=HYPERLINK(\"http://example.invalid\")"]
        path, out = self._write(months=labels,
                                income=[1] * 5, outgoings=[0] * 5)
        self.assertIn("Wrote", out)
        ws = load_workbook(path)["Budget"]
        for row, label in enumerate(labels, start=2):
            cell = ws.cell(row=row, column=1)
            self.assertEqual(cell.value, label)
            self.assertNotEqual(cell.data_type, "f")

    def test_unicode_rtl_emoji_labels_exact(self):
        from openpyxl import load_workbook
        labels = ["जनवरी 🎉", "يناير", "café — ₹"]
        path, out = self._write(months=labels, income=[1, 2, 3],
                                outgoings=[0, 0, 0])
        self.assertIn("Wrote", out)
        ws = load_workbook(path)["Budget"]
        self.assertEqual([ws.cell(row=r, column=1).value
                          for r in (2, 3, 4)], labels)
        formulas = {c.coordinate: c.value for row in ws.iter_rows()
                    for c in row if isinstance(c.value, str)
                    and c.value.startswith("=")}
        self.assertEqual(formulas["B5"], "=SUM(B2:B4)")
        self.assertEqual(formulas["D5"], "=D4")

    def test_control_char_label_refused_not_raised(self):
        path, out = self._write(months=["Jan\x01Feb"], income=[1],
                                outgoings=[0])
        self.assertIn("control characters", out)
        self.assertFalse(os.path.exists(path))

    def test_bad_label_shapes_refused(self):
        for months in ([None], [""], ["  "], [{"a": 1}],
                       ["x" * 40000]):
            path, out = self._write(months=months, income=[1],
                                    outgoings=[0])
            self.assertNotIn("Wrote", out, months)
            self.assertFalse(os.path.exists(path), months)

    def test_bool_amount_refused(self):
        path, out = self._write(months=["Jan"], income=[True],
                                outgoings=[0])
        self.assertNotIn("Wrote", out)
        self.assertFalse(os.path.exists(path))

    def test_macro_and_template_names_refused(self):
        for name in ("book.xlsm", "book.xltx", "book.xltm",
                     "book.csv", "book"):
            path, out = self._write(name=name)
            self.assertIn(".xlsx", out, name)
            self.assertFalse(os.path.exists(path), name)

    def test_reserved_windows_name_refused(self):
        path, out = self._write(name="CON.xlsx")
        self.assertIn("reserved", out)
        self.assertFalse(os.path.exists(path))

    def test_missing_parent_created_and_reopens(self):
        from openpyxl import load_workbook
        path, out = self._write(name="deep/nested/book.xlsx")
        self.assertIn("Wrote", out)
        self.assertEqual(load_workbook(path)["Budget"]["A2"].value,
                         "Jan")

    def test_chart_categories_read_back(self):
        from core.brain.proof_chains import workbook_chart_series
        path, out = self._write()
        self.assertIn("Wrote", out)
        series = workbook_chart_series(path)
        self.assertEqual(len(series), 1)
        self.assertIn("$A$2:$A$3", series[0]["categories"])
        self.assertIn("$C$2:$C$3", series[0]["values"])

    def test_ten_thousand_rows(self):
        from openpyxl import load_workbook
        months = ["M%d" % i for i in range(10000)]
        path, out = self._write(months=months, income=[1] * 10000,
                                outgoings=[0.5] * 10000)
        self.assertIn("10000 months", out)
        ws = load_workbook(path, read_only=True)["Budget"]
        self.assertEqual(ws.max_row, 10002)

    def test_failed_save_keeps_existing_file(self):
        from core.brain import proof_chains as pc
        path = os.path.join(self.tmp, "keep.xlsx")
        Path(path).write_bytes(b"original")
        model = pc.build_budget_model(["Jan"], [1], [0])
        with mock.patch("openpyxl.workbook.workbook.Workbook.save",
                        side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                pc.write_workbook(path, model)
        self.assertEqual(Path(path).read_bytes(), b"original")
        self.assertEqual(os.listdir(self.tmp), ["keep.xlsx"])


class InvoicePdfValidityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def _data(self, **over):
        data = {"id": "INV-1",
                "customer": {"name": "Priya Sharma",
                             "company": "Sharma Traders",
                             "email": "p@example.com"},
                "status": "open", "total_cents": 123456,
                "paid_cents": 0, "note": "Thank you.",
                "lines": [{"description": "Widget",
                           "quantity": 2, "unit_cents": 61728,
                           "line_total": 123456}]}
        data.update(over)
        return data

    def _render(self, data, seller=None):
        from core import invoice as inv
        pages = inv._layout_invoice(data, "classic", seller)
        path = os.path.join(self.tmp, "inv.pdf")
        sha, count = inv._write_pdf(path, pages)
        return inv, pages, path, sha, count

    def test_winansi_punctuation_exact(self):
        from pypdf import PdfReader
        data = self._data(note="Café — “thanks” €5 …")
        inv, pages, path, sha, count = self._render(data)
        text = PdfReader(path).pages[0].extract_text()
        self.assertIn("Café — “thanks” €5 …", text)
        self.assertEqual(inv._pdf_replaced_chars(pages), [])

    def test_rupee_sign_named_not_question_mark(self):
        from pypdf import PdfReader
        data = self._data(note="Paid ₹500 in full")
        inv, pages, path, sha, count = self._render(data)
        text = PdfReader(path).pages[0].extract_text()
        self.assertIn("Rs.500", text)
        self.assertNotIn("?500", text)

    def test_unrepresentable_chars_named(self):
        from core import invoice as inv
        data = self._data()
        data["customer"] = {"name": "अरुण 🎉"}
        pages = inv._layout_invoice(data, "classic", None)
        bad = inv._pdf_replaced_chars(pages)
        self.assertIn("अ", bad)
        self.assertIn("🎉", bad)

    def test_long_description_wraps_not_truncates(self):
        from pypdf import PdfReader
        desc = " ".join("word%02d" % i for i in range(40))
        data = self._data(lines=[{"description": desc, "quantity": 1,
                                  "unit_cents": 100,
                                  "line_total": 100}],
                          total_cents=100)
        inv, pages, path, sha, count = self._render(data)
        text = PdfReader(path).pages[0].extract_text()
        self.assertIn("word00", text)
        self.assertIn("word39", text)

    def test_long_note_wraps_not_truncates(self):
        from pypdf import PdfReader
        note = " ".join("note%02d" % i for i in range(40))
        data = self._data(note=note)
        inv, pages, path, sha, count = self._render(data)
        text = PdfReader(path).pages[0].extract_text()
        self.assertIn("note39", text)

    def test_many_lines_paginate_and_verify(self):
        from pypdf import PdfReader
        lines = [{"description": "Item %d" % i, "quantity": 1,
                  "unit_cents": 100, "line_total": 100}
                 for i in range(300)]
        data = self._data(lines=lines, total_cents=30000)
        inv, pages, path, sha, count = self._render(data)
        self.assertGreater(count, 1)
        reader = PdfReader(path)
        self.assertEqual(len(reader.pages), count)
        last = reader.pages[-1].extract_text()
        self.assertIn("300.00", last)

    def test_failed_write_keeps_existing_file(self):
        from core import invoice as inv
        path = os.path.join(self.tmp, "keep.pdf")
        Path(path).write_bytes(b"original")
        pages = inv._layout_invoice(self._data(), "classic", None)
        with mock.patch("os.replace",
                        side_effect=OSError("locked")):
            with self.assertRaises(inv._Refusal):
                inv._write_pdf(path, pages)
        self.assertEqual(Path(path).read_bytes(), b"original")
        self.assertEqual(os.listdir(self.tmp), ["keep.pdf"])


class PdfOpsValidityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def _make_pdf(self, name, pages=3, password=None):
        from pypdf import PdfWriter
        path = os.path.join(self.tmp, name)
        writer = PdfWriter()
        for _ in range(pages):
            writer.add_blank_page(612, 792)
        if password:
            writer.encrypt(password)
        with open(path, "wb") as handle:
            writer.write(handle)
        return path

    def test_merge_encrypted_refused_before_write(self):
        from core.skills_files2_pdf_files import merge_pdfs
        good = self._make_pdf("good.pdf")
        locked = self._make_pdf("locked.pdf", password="secret")
        out = merge_pdfs([good, locked])
        self.assertIn("encrypted", out)
        self.assertFalse(os.path.exists(
            os.path.join(self.tmp, "merged.pdf")))

    def test_merge_output_suffix_enforced(self):
        from core.skills_files2_pdf_files import merge_pdfs
        a = self._make_pdf("a.pdf")
        b = self._make_pdf("b.pdf")
        out = merge_pdfs([a, b],
                         output=os.path.join(self.tmp, "out.txt"))
        self.assertIn(".pdf", out)
        self.assertFalse(os.path.exists(
            os.path.join(self.tmp, "out.txt")))

    def test_merge_missing_parent_created(self):
        from pypdf import PdfReader
        from core.skills_files2_pdf_files import merge_pdfs
        a = self._make_pdf("a.pdf", pages=2)
        b = self._make_pdf("b.pdf", pages=1)
        dest = os.path.join(self.tmp, "deep", "merged.pdf")
        out = merge_pdfs([a, b], output=dest)
        self.assertIn("Merged", out)
        self.assertEqual(len(PdfReader(dest).pages), 3)

    def test_bookmarks_merge_suffix_enforced(self):
        from core.skills_files5_pdf import pdf_merge_bookmarks
        a = self._make_pdf("a.pdf")
        b = self._make_pdf("b.pdf")
        out = pdf_merge_bookmarks(
            a + ";" + b,
            output_path=os.path.join(self.tmp, "out.docx"))
        self.assertIn(".pdf", out)
        self.assertFalse(os.path.exists(
            os.path.join(self.tmp, "out.docx")))

    def test_rotate_suffix_and_parent(self):
        from pypdf import PdfReader
        from core.skills_files3_inspect import rotate_pdf
        src = self._make_pdf("src.pdf", pages=2)
        bad = rotate_pdf(src, 90, "all",
                         output=os.path.join(self.tmp, "out.txt"))
        self.assertIn(".pdf", bad)
        dest = os.path.join(self.tmp, "deep", "rot.pdf")
        out = rotate_pdf(src, 90, "1", output=dest)
        self.assertIn("Rotated", out)
        reader = PdfReader(dest)
        self.assertEqual(int(reader.pages[0].rotation) % 360, 90)
        self.assertEqual(int(reader.pages[1].rotation) % 360, 0)

    def test_huge_range_refused_without_allocating(self):
        from core.skills_media_convert import _parse_page_spec
        from core.skills_files3_inspect import _parse_page_selection
        start = time.time()
        out = _parse_page_spec("1-5000000", 3)
        self.assertIn("doesn't exist", out)
        out = _parse_page_selection("1-5000000", 3)
        self.assertIn("doesn't exist", out)
        self.assertLess(time.time() - start, 2.0)

    def test_split_each_cap(self):
        from core.skills_media_convert import _parse_page_spec
        out = _parse_page_spec("each", 5000)
        self.assertIn("cap is 200", out)

    def test_split_encrypted_refused(self):
        from core.skills_media_convert import split_pdf
        locked = self._make_pdf("locked.pdf", password="secret")
        out = split_pdf(locked, "1")
        self.assertIn("encrypted", out)


class ApkgValidityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def _deck(self):
        from core.st_deck import StudyDeck, StudyNote, \
            question_answer_model
        deck = StudyDeck(123456, "Deck")
        model = question_answer_model(654321)
        deck.add_note(StudyNote(model, ["Q 🎉", "A — café", "src"],
                                tags=["tag"]))
        return deck, model

    def test_round_trip_unicode_and_csum(self):
        from core.st_deck import read_apkg_summary, write_apkg
        deck, model = self._deck()
        path = os.path.join(self.tmp, "deck.apkg")
        write_apkg(deck, path)
        summary = read_apkg_summary(path)
        self.assertEqual(summary["notes"][0]["fields"],
                         ["Q 🎉", "A — café", "src"])
        with zipfile.ZipFile(path) as zf:
            blob = zf.read("collection.anki2")
        db = os.path.join(self.tmp, "c.anki2")
        Path(db).write_bytes(blob)
        conn = sqlite3.connect(db)
        csum = conn.execute("SELECT csum FROM notes").fetchone()[0]
        conn.close()
        want = int(hashlib.sha1("Q 🎉".encode("utf-8"))
                   .hexdigest()[:8], 16)
        self.assertEqual(csum, want)
        self.assertNotEqual(csum, 0)

    def test_separator_in_field_refused(self):
        from core.st_deck import DeckError, StudyNote, \
            question_answer_model
        model = question_answer_model(654321)
        with self.assertRaises(DeckError):
            StudyNote(model, ["Q\x1fINJECT", "A", "src"])

    def test_bad_tags_and_fields_refused(self):
        from core.st_deck import DeckError, StudyNote, \
            question_answer_model
        model = question_answer_model(654321)
        for tags in (["two words"], ["tab\ttag"], [""], [123]):
            with self.assertRaises(DeckError):
                StudyNote(model, ["Q", "A", "src"], tags=tags)
        with self.assertRaises(DeckError):
            StudyNote(model, ["Q", 42, "src"])

    def test_missing_media_no_partial_file(self):
        from core.st_deck import DeckError, write_apkg
        deck, model = self._deck()
        path = os.path.join(self.tmp, "deck.apkg")
        with self.assertRaises(DeckError):
            write_apkg(deck, path,
                       media_files=[os.path.join(self.tmp, "no.png")])
        self.assertFalse(os.path.exists(path))

    def test_duplicate_media_basename_refused(self):
        from core.st_deck import DeckError, write_apkg
        deck, model = self._deck()
        one = Path(self.tmp) / "a" / "img.png"
        two = Path(self.tmp) / "b" / "img.png"
        one.parent.mkdir()
        two.parent.mkdir()
        one.write_bytes(b"one")
        two.write_bytes(b"two")
        path = os.path.join(self.tmp, "deck.apkg")
        with self.assertRaises(DeckError):
            write_apkg(deck, path,
                       media_files=[str(one), str(two)])
        self.assertFalse(os.path.exists(path))

    def test_media_embedded_exact(self):
        from core.st_deck import read_apkg_summary, write_apkg
        deck, model = self._deck()
        img = Path(self.tmp) / "img.png"
        img.write_bytes(b"\x89PNG exact bytes")
        path = os.path.join(self.tmp, "deck.apkg")
        write_apkg(deck, path, media_files=[str(img)])
        with zipfile.ZipFile(path) as zf:
            self.assertEqual(zf.read("0"), b"\x89PNG exact bytes")
        self.assertEqual(read_apkg_summary(path)["media"],
                         {"0": "img.png"})

    def test_model_collision_and_bad_ids_refused(self):
        from core.st_deck import DeckError, StudyDeck, StudyNote, \
            question_answer_model, write_apkg
        deck = StudyDeck(123456, "Deck")
        first = question_answer_model(654321, "One")
        second = question_answer_model(654321, "Two")
        deck.add_note(StudyNote(first, ["Q", "A", "src"]))
        deck.add_note(StudyNote(second, ["Q2", "A2", "src"]))
        with self.assertRaises(DeckError):
            write_apkg(deck, os.path.join(self.tmp, "deck.apkg"))
        with self.assertRaises(DeckError):
            StudyDeck(1, "Default clone")
        with self.assertRaises(DeckError):
            StudyDeck(True, "Bool")
        with self.assertRaises(DeckError):
            question_answer_model(0)

    def test_large_deck(self):
        from core.st_deck import StudyDeck, StudyNote, \
            question_answer_model, read_apkg_summary, write_apkg
        deck = StudyDeck(123456, "Big")
        model = question_answer_model(654321)
        for i in range(10000):
            deck.add_note(StudyNote(
                model, ["Q%d" % i, "A%d" % i, "src"]))
        path = os.path.join(self.tmp, "big.apkg")
        write_apkg(deck, path)
        summary = read_apkg_summary(path)
        self.assertEqual(len(summary["notes"]), 10000)
        self.assertEqual(len(summary["cards"]), 10000)


if __name__ == "__main__":
    unittest.main()
