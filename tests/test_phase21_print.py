"""Phase 21 §1 — Printing and scanning.

print_file + queue evidence already existed; this phase adds the
"print this" referent (foreground window -> file, or browser tab
-> print dialog), the printer-status check that says "offline" /
"out of paper" BEFORE a job is sent, the printer-choice gate
(ambiguous -> ask, never a silent wrong-printer print), and the
scan chain (Windows Scan app -> file on disk -> optional OCR
read-back). Queue-verified is never "printed" (plan L-21-2).
"""

import json
import pathlib
import tempfile
import unittest

from core import phase21_tools as p21
from core.skills_system2_devices import (
    _parse_printer_status_rows,
    get_printers,
    printer_status,
)


class TestPrinterStatusRows(unittest.TestCase):
    def test_parse_rows(self):
        rows = [
            ["HP LaserJet", "1", "Normal", "0"],
            ["OfficeJet", "0", "PaperOut", "3"],
            ["Old One", "0", "Offline", ""],
            ["", "0", "Normal", "0"],
            ["Weird", "0", "Normal", "not-a-number"],
        ]
        parsed = _parse_printer_status_rows(rows)
        self.assertEqual(len(parsed), 4)
        self.assertEqual(parsed[0], {
            "name": "HP LaserJet", "default": True,
            "status": "Normal", "jobs": 0})
        self.assertEqual(parsed[1]["status"], "PaperOut")
        self.assertEqual(parsed[1]["jobs"], 3)
        self.assertEqual(parsed[2]["jobs"], 0)
        self.assertEqual(parsed[3]["jobs"], 0)

    def test_linux_has_no_printer_readback(self):
        # This box is not Windows: the read is an honest refusal,
        # not a crash and not an empty list pretending to be a fact.
        self.assertIsNone(get_printers())
        self.assertIn("not Windows", printer_status())


class TestResolveForegroundDocument(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root_a = pathlib.Path(self._tmp.name) / "a"
        self.root_b = pathlib.Path(self._tmp.name) / "b"
        self.root_a.mkdir()
        self.root_b.mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    def test_browser_title(self):
        out = p21.resolve_foreground_document(
            "Quarterly report - Google Chrome")
        self.assertEqual(out, {"kind": "browser",
                               "page": "Quarterly report"})
        out = p21.resolve_foreground_document("Inbox - Microsoft Edge")
        self.assertEqual(out["kind"], "browser")

    def test_document_title_resolves_to_file(self):
        (self.root_a / "report.docx").write_text("x")
        out = p21.resolve_foreground_document(
            "report.docx - Word", [self.root_a])
        self.assertEqual(out["kind"], "file")
        self.assertTrue(out["path"].endswith("report.docx"))

    def test_ambiguous_when_name_in_two_places(self):
        (self.root_a / "notes.txt").write_text("a")
        (self.root_b / "notes.txt").write_text("b")
        out = p21.resolve_foreground_document(
            "notes.txt - Notepad", [self.root_a, self.root_b])
        self.assertEqual(out["kind"], "ambiguous")
        self.assertEqual(len(out["candidates"]), 2)

    def test_none_when_filename_not_found(self):
        out = p21.resolve_foreground_document(
            "missing.pdf - Acrobat", [self.root_a])
        self.assertEqual(out, {"kind": "none", "filename": "missing.pdf"})

    def test_unknown_when_no_filename_in_title(self):
        out = p21.resolve_foreground_document("Calculator", [self.root_a])
        self.assertEqual(out["kind"], "unknown")
        out = p21.resolve_foreground_document(
            "No foreground window found.", [self.root_a])
        self.assertEqual(out["kind"], "unknown")

    def test_nested_file_found_by_rglob(self):
        sub = self.root_a / "sub"
        sub.mkdir()
        (sub / "deep.xlsx").write_text("x")
        out = p21.resolve_foreground_document(
            "deep.xlsx - Excel", [self.root_a])
        self.assertEqual(out["kind"], "file")


class _Injected(unittest.TestCase):
    """Base: the Phase 21 inject seam, restored after each test."""

    def setUp(self):
        self._saved = dict(p21._PHASE21_INJECT)
        self._saved_data_dir = p21._DATA_DIR
        self.calls = []
        p21._PHASE21_INJECT["sleep"] = lambda s: None

    def tearDown(self):
        p21._PHASE21_INJECT.clear()
        p21._PHASE21_INJECT.update(self._saved)
        p21._DATA_DIR = self._saved_data_dir

    def _one_printer(self, status="Normal"):
        p21._PHASE21_INJECT["printers"] = lambda: [
            {"name": "HP LaserJet", "default": True,
             "status": status, "jobs": 0}]


class TestPrintThis(_Injected):
    def test_explicit_path_prints(self):
        self._one_printer()
        p21._PHASE21_INJECT["print_file"] = lambda p: (
            f"Sent '{pathlib.Path(p).name}' to the default printer — "
            "job 42 in the queue.")
        out = p21.print_this_handler(path="/tmp/report.pdf")
        self.assertIn("job 42 in the queue", out)
        self.assertNotIn("printed", out.lower())

    def test_browser_tab_prints_via_dialog(self):
        self._one_printer()
        p21._PHASE21_INJECT["window"] = lambda: (
            "Quarterly report - Google Chrome")
        p21._PHASE21_INJECT["hotkey"] = lambda k: (
            self.calls.append(k) or f"Pressed hotkey {k}")
        p21._PHASE21_INJECT["queue_check"] = lambda name: (
            True, "job 7 in the queue")
        out = p21.print_this_handler()
        self.assertEqual(self.calls, ["ctrl+p", "enter"])
        self.assertIn("in the queue", out)
        self.assertNotIn("printed", out.lower())

    def test_browser_queue_failure_names_the_check(self):
        self._one_printer()
        p21._PHASE21_INJECT["window"] = lambda: "Inbox - Google Chrome"
        p21._PHASE21_INJECT["hotkey"] = lambda k: f"Pressed hotkey {k}"
        p21._PHASE21_INJECT["queue_check"] = lambda name: (
            False, "no job appeared in the queue")
        out = p21.print_this_handler()
        self.assertIn("check the printer is on", out)
        self.assertNotIn("printed", out.lower())

    def test_document_window_resolves_and_prints(self):
        self._one_printer()
        with tempfile.TemporaryDirectory() as tmp:
            doc = pathlib.Path(tmp) / "report.docx"
            doc.write_text("x")
            p21._PHASE21_INJECT["window"] = lambda: "report.docx - Word"
            p21._PHASE21_INJECT["print_file"] = lambda p: (
                "Sent 'report.docx' — job 3 in the queue.")
            orig = p21._default_search_roots
            p21._default_search_roots = lambda: [pathlib.Path(tmp)]
            try:
                out = p21.print_this_handler()
            finally:
                p21._default_search_roots = orig
        self.assertIn("job 3 in the queue", out)

    def test_ambiguous_document_is_a_question(self):
        self._one_printer()
        with tempfile.TemporaryDirectory() as tmp:
            a = pathlib.Path(tmp) / "a"
            b = pathlib.Path(tmp) / "b"
            a.mkdir()
            b.mkdir()
            (a / "notes.txt").write_text("a")
            (b / "notes.txt").write_text("b")
            p21._PHASE21_INJECT["window"] = lambda: "notes.txt - Notepad"
            orig = p21._default_search_roots
            p21._default_search_roots = lambda: [a, b]
            try:
                out = p21.print_this_handler()
            finally:
                p21._default_search_roots = orig
        self.assertIn("more than one place", out)

    def test_no_default_and_two_printers_asks(self):
        p21._PHASE21_INJECT["printers"] = lambda: [
            {"name": "HP", "default": False, "status": "Normal", "jobs": 0},
            {"name": "Epson", "default": False, "status": "Normal",
             "jobs": 0}]
        p21._PHASE21_INJECT["print_file"] = lambda p: "Sent."
        out = p21.print_this_handler(path="/tmp/x.pdf")
        self.assertIn("which printer", out)

    def test_offline_printer_refused_with_the_check_named(self):
        self._one_printer(status="Offline")
        p21._PHASE21_INJECT["print_file"] = lambda p: "Sent."
        out = p21.print_this_handler(path="/tmp/x.pdf")
        self.assertIn("offline", out.lower())
        self.assertNotIn("Sent.", out)

    def test_named_printer_sets_default_first(self):
        p21._PHASE21_INJECT["printers"] = lambda: [
            {"name": "HP", "default": False, "status": "Normal", "jobs": 0},
            {"name": "Epson", "default": True, "status": "Normal",
             "jobs": 0}]
        p21._PHASE21_INJECT["set_default_printer"] = lambda n: (
            self.calls.append(n) or "ok")
        p21._PHASE21_INJECT["print_file"] = lambda p: "Sent."
        out = p21.print_this_handler(path="/tmp/x.pdf", printer="HP")
        self.assertEqual(self.calls, ["HP"])
        self.assertIn("Sent.", out)

    def test_unknown_window_asks_for_the_file(self):
        self._one_printer()
        p21._PHASE21_INJECT["window"] = lambda: "Calculator"
        out = p21.print_this_handler()
        self.assertIn("Give me the file to print", out)


class TestScanPage(_Injected):
    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.folder = pathlib.Path(self._tmp.name) / "scans"
        self.folder.mkdir()
        self._data = tempfile.TemporaryDirectory()
        p21._DATA_DIR = pathlib.Path(self._data.name)
        p21._PHASE21_INJECT["launch"] = lambda n: "Launched."
        p21._PHASE21_INJECT["click_text"] = lambda t: "Clicked."

    def tearDown(self):
        super().tearDown()
        self._tmp.cleanup()
        self._data.cleanup()

    def test_first_scan_asks_for_profile_once(self):
        out = p21.scan_page_handler(output_folder=str(self.folder))
        self.assertIn("First scan", out)
        self.assertIn("colour or greyscale", out)

    def test_scan_names_file_and_reads_it_back(self):
        created = []

        def _sleep_then_create(seconds):
            name = f"scan{len(created) + 1:03d}.jpg"
            (self.folder / name).write_text("fake image")
            created.append(name)

        p21._PHASE21_INJECT["sleep"] = _sleep_then_create
        p21._PHASE21_INJECT["ocr"] = lambda p: "hello from the page"
        out = p21.scan_page_handler(
            output_folder=str(self.folder), read_back=True,
            colour="colour", dpi=300, format="jpg")
        data = json.loads(out)
        self.assertTrue(data["ok"])
        self.assertIn("scan001.jpg", data["message"])
        self.assertIn("hello from the page", data["message"])
        # The profile is recorded: a second scan does not ask again.
        out2 = p21.scan_page_handler(output_folder=str(self.folder))
        data2 = json.loads(out2)
        self.assertTrue(data2["ok"])
        self.assertIn("scan003.jpg", data2["message"])

    def test_scanned_pdf_readback_refuses_honestly(self):
        def _sleep_then_create(seconds):
            (self.folder / "scan001.pdf").write_bytes(b"%PDF-fake")

        p21._PHASE21_INJECT["sleep"] = _sleep_then_create
        out = p21.scan_page_handler(
            output_folder=str(self.folder), read_back=True,
            colour="greyscale", dpi=200, format="pdf")
        data = json.loads(out)
        self.assertTrue(data["ok"])
        self.assertIn("can't be read back yet", data["message"])

    def test_no_file_after_wait_is_an_honest_failure(self):
        out = p21.scan_page_handler(
            output_folder=str(self.folder),
            colour="colour", dpi=300, format="jpg", wait_s=0.5)
        data = json.loads(out)
        self.assertFalse(data["ok"])
        self.assertIn("No scan file appeared", data["message"])

    def test_launch_failure_is_reported(self):
        p21._PHASE21_INJECT["launch"] = lambda n: (
            "Could not launch Windows Scan: nope")
        out = p21.scan_page_handler(
            output_folder=str(self.folder),
            colour="colour", dpi=300, format="jpg")
        self.assertIn("Could not launch", json.loads(out)["message"])


if __name__ == "__main__":
    unittest.main()
