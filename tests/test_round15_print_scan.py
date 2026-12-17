import json
import pathlib
import tempfile
import unittest

from core import phase21_tools as p21
from core.funnel.tools_gate_paths import (
    _protected_destination_hit,
    _protected_path_hit,
)
from core.permission_grants import FILES_TOOL_NAMES
from core.skills_system2_devices import (
    _parse_printer_status_rows,
    printer_bad_status,
)
from core.tool_outcome import print_job_error_state, print_job_matches


class TestProtectedPrintScan(unittest.TestCase):
    def test_protected_files_not_printable(self):
        self.assertIsNotNone(_protected_path_hit(
            "print_file", {"path": "/home/u/.ssh/id_rsa"}))
        self.assertIsNotNone(_protected_path_hit(
            "print_this", {"path": "/home/u/credentials.json"}))
        self.assertIsNone(_protected_path_hit(
            "print_this", {"path": "/home/u/Documents/report.pdf"}))
        self.assertIsNone(_protected_path_hit(
            "print_this", {"path": ""}))

    def test_scan_folder_destination_judged(self):
        self.assertIsNotNone(_protected_destination_hit(
            "scan_page", {"output_folder": "/home/u/.ssh"}))
        self.assertIsNone(_protected_destination_hit(
            "scan_page", {"output_folder": "/home/u/Pictures/Scans"}))

    def test_files_bound(self):
        self.assertIn("print_this", FILES_TOOL_NAMES)
        self.assertIn("scan_page", FILES_TOOL_NAMES)


class TestPrinterStatusParse(unittest.TestCase):
    def test_empty_status_and_negative_jobs(self):
        parsed = _parse_printer_status_rows([["HP", "1", "", "-3"]])
        self.assertEqual(parsed[0]["status"], "Unknown")
        self.assertEqual(parsed[0]["jobs"], 0)

    def test_bad_status_case_insensitive_and_wider(self):
        for status in ("Paused", "offline", "OFFLINE",
                       "UserIntervention", "OutputBinFull",
                       "PaperProblem", "ManualFeed"):
            self.assertIsNotNone(printer_bad_status(status), status)
        self.assertIsNone(printer_bad_status("Normal"))
        self.assertIsNone(printer_bad_status(""))
        self.assertIsNone(printer_bad_status(None))


class TestQueueMatching(unittest.TestCase):
    def test_boundary_matching(self):
        self.assertTrue(print_job_matches("report.pdf", "report.pdf"))
        self.assertTrue(print_job_matches("report (1)", "report.pdf"))
        self.assertFalse(print_job_matches("agenda", "a.pdf"))
        self.assertFalse(print_job_matches("report.pdf.bak", "report.pdf"))
        self.assertFalse(print_job_matches("annual-report", "report.pdf"))
        self.assertFalse(print_job_matches("", "report.pdf"))
        self.assertFalse(print_job_matches("report.pdf", ""))

    def test_error_state_bits(self):
        self.assertEqual(print_job_error_state(0x2), "error")
        self.assertEqual(print_job_error_state(0x40), "paper out")
        self.assertIsNone(print_job_error_state(0x10))
        self.assertIsNone(print_job_error_state("junk"))
        self.assertIsNone(print_job_error_state(None))


class _Injected(unittest.TestCase):
    def setUp(self):
        self._saved = dict(p21._PHASE21_INJECT)
        self._saved_data_dir = p21._DATA_DIR
        self.calls = []
        self.printed = []
        p21._PHASE21_INJECT["sleep"] = lambda s: None
        p21._PHASE21_INJECT["print_file"] = lambda p: (
            self.printed.append(p) or "Sent to the printer.")

    def tearDown(self):
        p21._PHASE21_INJECT.clear()
        p21._PHASE21_INJECT.update(self._saved)
        p21._DATA_DIR = self._saved_data_dir

    def _printers(self, rows):
        p21._PHASE21_INJECT["printers"] = lambda: rows


class TestPrintGate(_Injected):
    def test_set_default_refusal_sends_nothing(self):
        self._printers([
            {"name": "HP", "default": False, "status": "Normal",
             "jobs": 0},
            {"name": "Epson", "default": True, "status": "Normal",
             "jobs": 0}])
        p21._PHASE21_INJECT["set_default_printer"] = lambda n: (
            "Windows refused to set 'HP' as the default printer "
            "(error 1801).")
        out = p21.print_this_handler(path="/tmp/x.pdf", printer="HP")
        self.assertEqual(self.printed, [])
        self.assertIn("nothing was sent", out)

    def test_named_printer_discloses_default_change(self):
        self._printers([
            {"name": "HP", "default": False, "status": "Normal",
             "jobs": 0},
            {"name": "Epson", "default": True, "status": "Normal",
             "jobs": 0}])
        p21._PHASE21_INJECT["set_default_printer"] = lambda n: (
            "Default printer is now 'HP' (confirmed).")
        out = p21.print_this_handler(path="/tmp/x.pdf", printer="HP")
        self.assertEqual(len(self.printed), 1)
        self.assertIn("now the default printer", out)

    def test_duplicate_printer_name_asks(self):
        self._printers([
            {"name": "HP", "default": True, "status": "Normal",
             "jobs": 0},
            {"name": "HP", "default": False, "status": "Normal",
             "jobs": 0}])
        out = p21.print_this_handler(path="/tmp/x.pdf", printer="HP")
        self.assertEqual(self.printed, [])
        self.assertIn("More than one installed printer", out)

    def test_multiple_defaults_asks(self):
        self._printers([
            {"name": "HP", "default": True, "status": "Normal",
             "jobs": 0},
            {"name": "Epson", "default": True, "status": "Normal",
             "jobs": 0}])
        out = p21.print_this_handler(path="/tmp/x.pdf")
        self.assertEqual(self.printed, [])
        self.assertIn("which printer", out)

    def test_paused_and_lowercase_offline_refused(self):
        for status in ("Paused", "offline", "UserIntervention"):
            self._printers([
                {"name": "HP", "default": True, "status": status,
                 "jobs": 0}])
            self.printed.clear()
            out = p21.print_this_handler(path="/tmp/x.pdf")
            self.assertEqual(self.printed, [], status)
            self.assertIn("nothing was sent", out)

    def test_protected_foreground_path_refused_in_handler(self):
        self._printers([
            {"name": "HP", "default": True, "status": "Normal",
             "jobs": 0}])
        out = p21.print_this_handler(
            path="/home/u/.ssh/id_rsa")
        self.assertEqual(self.printed, [])
        self.assertIn("protected", out)

    def test_browser_hotkey_failure_no_enter(self):
        self._printers([
            {"name": "HP", "default": True, "status": "Normal",
             "jobs": 0}])
        p21._PHASE21_INJECT["window"] = lambda: "Inbox - Google Chrome"
        p21._PHASE21_INJECT["hotkey"] = lambda k: (
            self.calls.append(k) or "Could not press ctrl+p")
        out = p21.print_this_handler()
        self.assertEqual(self.calls, ["ctrl+p"])
        self.assertIn("could not open the print dialog", out)


class TestScanValidation(_Injected):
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

    def _scan(self, **kwargs):
        kwargs.setdefault("output_folder", str(self.folder))
        return json.loads(p21.scan_page_handler(**kwargs))

    def test_invalid_values_refused_plainly(self):
        self.assertFalse(self._scan(colour="purple")["ok"])
        self.assertFalse(self._scan(format="tiff")["ok"])
        self.assertFalse(self._scan(dpi="abc")["ok"])
        self.assertFalse(self._scan(dpi=999999)["ok"])
        self.assertFalse(self._scan(dpi=True)["ok"])
        self.assertFalse(self._scan(wait_s=float("nan"))["ok"])
        self.assertFalse(self._scan(wait_s=float("inf"))["ok"])
        self.assertFalse(self._scan(wait_s=0)["ok"])

    def test_partial_profile_asks_for_the_rest(self):
        out = self._scan(colour="colour")
        self.assertFalse(out["ok"])
        self.assertIn("DPI", out["message"])
        self.assertIn("jpg, png or pdf", out["message"])
        self.assertEqual(p21._scan_profile(), {"colour": "colour"})

    def test_click_failure_reported(self):
        p21._PHASE21_INJECT["click_text"] = lambda t: (
            "Could not find 'Scan' anywhere on screen.")
        out = self._scan(colour="colour", dpi=300, format="jpg")
        self.assertFalse(out["ok"])
        self.assertIn("could not start the scan", out["message"])

    def test_unrelated_and_empty_files_not_claimed(self):
        def make_junk(seconds):
            (self.folder / "desktop.ini").write_text("x")
            (self.folder / "empty.jpg").write_text("")

        p21._PHASE21_INJECT["sleep"] = make_junk
        out = self._scan(colour="colour", dpi=300, format="jpg",
                         wait_s=1)
        self.assertFalse(out["ok"])
        self.assertIn("No scan file appeared", out["message"])

    def test_growing_file_waits_for_stable_size(self):
        sizes = []

        def grow(seconds):
            target = self.folder / "scan001.jpg"
            with open(target, "ab") as handle:
                handle.write(b"x" * 10)
            sizes.append(target.stat().st_size)
            if len(sizes) >= 3:
                p21._PHASE21_INJECT["sleep"] = lambda s: None

        p21._PHASE21_INJECT["sleep"] = grow
        out = self._scan(colour="colour", dpi=300, format="jpg",
                         wait_s=5)
        self.assertTrue(out["ok"])
        self.assertIn("scan001.jpg", out["message"])
        self.assertGreaterEqual(len(sizes), 3)


if __name__ == "__main__":
    unittest.main()
