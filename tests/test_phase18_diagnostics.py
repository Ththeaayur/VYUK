"""Phase 18 §6b — user-controlled diagnostics (D-DIST-3) and
the Help entry (I3).

The diagnostics report carries version + Doctor summary +
ledger excerpt, NOTHING else: the builders validate that shape
(single-line sentences only — a multi-line value is where
content hides), the writer refuses an unsafe report, and the
file is the transport (no support endpoint exists, the
core/feedback_report.py no-upload precedent). The Doctor page
button previews exactly that report and saves it under
data/diagnostics/ with a ledger entry naming the file; the
Help card in Settings Advanced is the I3 surface (version
already filled in, copy-details, links to Doctor + Report a
problem) until the owner creates the support page.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# The `voice_assistant` package is synthesised, not on disk (the
# test_ui_p2 shape): the Doctor page's diagnostics save reaches
# core through voice_assistant.core.gui_facade, so alias the
# packages here — otherwise that save path's facade import fails
# whenever no co-run suite has installed the aliases, the save
# aborts as "unavailable", and the button test finds no file.
# Guarded: a co-run suite may already have its own aliases.
import types as _types

for _name, _path in (
        ("voice_assistant", str(Path(__file__).resolve().parents[1])),
        ("voice_assistant.core",
         str(Path(__file__).resolve().parents[1] / "core")),
        ("voice_assistant.gui",
         str(Path(__file__).resolve().parents[1] / "gui"))):
    if _name not in sys.modules:
        _pkg = _types.ModuleType(_name)
        _pkg.__path__ = [_path]
        sys.modules[_name] = _pkg

from core import feedback_report as fr  # noqa: E402
from core import record_family as rf  # noqa: E402

DOCTOR = ["38 of 39 checks passed", "Whisper: ready"]
LEDGER = ["Sent a voice command to your Gemini key's provider"]


class DiagnosticsReportTests(unittest.TestCase):
    def test_build_shape_and_keys(self):
        report = fr.build_diagnostics_report(
            doctor_lines=DOCTOR, ledger_sentences=LEDGER)
        self.assertEqual(report["kind"], "diagnostics")
        self.assertEqual(report["app"], "VYUK")
        self.assertEqual(report["doctor"], DOCTOR)
        self.assertEqual(report["ledger"], LEDGER)
        self.assertEqual(set(report), set(fr.DIAGNOSTICS_REPORT_KEYS))
        self.assertTrue(fr.diagnostics_report_is_safe(report))

    def test_multiline_line_is_refused(self):
        with self.assertRaises(ValueError):
            fr.build_diagnostics_report(
                doctor_lines=["line one\nline two"],
                ledger_sentences=[])
        with self.assertRaises(ValueError):
            fr.build_diagnostics_report(
                doctor_lines=[], ledger_sentences=["a\nb"])

    def test_unsafe_report_fails_the_validator(self):
        good = fr.build_diagnostics_report(
            doctor_lines=DOCTOR, ledger_sentences=LEDGER)
        bad = dict(good, transcript="hello")
        self.assertFalse(fr.diagnostics_report_is_safe(bad))
        bad = dict(good, kind="feedback")
        self.assertFalse(fr.diagnostics_report_is_safe(bad))
        bad = dict(good, doctor="not a list")
        self.assertFalse(fr.diagnostics_report_is_safe(bad))
        bad = dict(good, ledger=["ok", "multi\nline"])
        self.assertFalse(fr.diagnostics_report_is_safe(bad))
        self.assertFalse(fr.diagnostics_report_is_safe("nope"))

    def test_write_and_refuse(self):
        report = fr.build_diagnostics_report(
            doctor_lines=DOCTOR, ledger_sentences=LEDGER)
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "diag.json"
            written = fr.write_diagnostics_report(report, path=target)
            self.assertEqual(written, target)
            stored = json.loads(target.read_text(encoding="utf-8"))
            self.assertEqual(stored, report)
            self.assertTrue(fr.diagnostics_report_is_safe(stored))
            bad_target = Path(tmp) / "bad.json"
            self.assertIsNone(fr.write_diagnostics_report(
                dict(report, kind="feedback"), path=bad_target))
            self.assertFalse(bad_target.exists())

    def test_default_path_is_under_data_diagnostics(self):
        path = fr.diagnostics_report_path(stamp="20261205-000000")
        self.assertEqual(path.parent.name, "diagnostics")
        self.assertEqual(path.name,
                         "vyuk-diagnostics-20261205-000000.json")


class DiagnosticsLedgerTests(unittest.TestCase):
    def test_record_names_the_file(self):
        # The chain is the real one (data/records.jsonl); the
        # entry is a kind-"diagnostics" chain record, NOT an
        # egress — writing a local file sends nothing, so it
        # must not appear in the egress ledger view. Counted as
        # a delta, not an absolute 1: the worktree's chain is
        # shared across runs, and an earlier run already
        # recorded this same fixed filename — asserting exactly
        # one matching entry would fail on every run after the
        # first. (read_events is newest-first, so found[0] is
        # the entry just recorded.)
        _name = "vyuk-diagnostics-20261205-000000.json"
        before = [e for e in rf.read_events("diagnostics", limit=50)
                  if (e.get("data") or {}).get("file") == _name]
        entry_id = rf.record_diagnostics_report(_name)
        self.assertTrue(entry_id)
        found = [e for e in rf.read_events("diagnostics", limit=50)
                 if (e.get("data") or {}).get("file")
                 == "vyuk-diagnostics-20261205-000000.json"]
        self.assertEqual(len(found), len(before) + 1)
        self.assertIn("vyuk-diagnostics-20261205-000000.json",
                      str((found[0].get("data") or {}).get("why")))
        egress = [e for e in rf.read_ledger(limit=50)
                  if (e.get("data") or {}).get("file")
                  == "vyuk-diagnostics-20261205-000000.json"]
        self.assertEqual(egress, [])
        self.assertEqual(rf.record_diagnostics_report(""), "")


class HelpDetailsTests(unittest.TestCase):
    def test_lines_carry_version_doctor_and_ledger(self):
        from gui.window_settings_advcards import _help_details_lines

        lines = _help_details_lines(
            "6.3.0", "38 of 39 checks passed\nWhisper: ready",
            {"total": 4, "newest": ["Sent a voice command"]})
        self.assertEqual(lines[0], "VYUK 6.3.0")
        self.assertIn("Doctor summary:", lines)
        self.assertIn("38 of 39 checks passed", lines)
        self.assertIn("Ledger: 4 entries recorded", lines)
        self.assertIn("- Sent a voice command", lines)

    def test_no_doctor_run_says_so(self):
        from gui.window_settings_advcards import _help_details_lines

        lines = _help_details_lines("6.3.0", "", {"total": 0,
                                                  "newest": []})
        self.assertIn("Doctor: not run yet — open the Doctor "
                      "page and run the checks.", lines)
        self.assertIn("Ledger: 0 entries recorded", lines)


# -- Qt: the Doctor page button ------------------------------------
try:
    from PySide6.QtWidgets import QApplication as _QA
    _QT = True
except Exception:  # noqa: BLE001 — headless / no Qt
    _QA = None
    _QT = False

if _QT and "voice_assistant" not in sys.modules:
    import types as _types_mod

    _ROOT = str(Path(__file__).resolve().parents[1])
    _pkg = _types_mod.ModuleType("voice_assistant")
    _pkg.__path__ = [_ROOT]
    _core = _types_mod.ModuleType("voice_assistant.core")
    _core.__path__ = [os.path.join(_ROOT, "core")]
    sys.modules["voice_assistant"] = _pkg
    sys.modules["voice_assistant.core"] = _core


@unittest.skipUnless(_QT, "Qt unavailable")
class DoctorDiagnosticsButtonTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = _QA.instance() or _QA([])

    def _page(self):
        from gui.doctor_page import DoctorPage

        class _StubWindow:
            def __init__(self):
                self.settings = None

            def _show_page(self, *args):
                pass

            def show_settings_card(self, *args):
                pass

            def _setup_local_brain(self):
                pass

        page = DoctorPage(_StubWindow())
        self.addCleanup(page.deleteLater)
        return page

    def test_button_exists_beside_export(self):
        page = self._page()
        self.assertEqual(page.btn_diagnostics.text(),
                         "Send diagnostics")

    def test_no_report_yet_asks_for_a_run(self):
        page = self._page()
        page._last_report_text = ""
        page.btn_diagnostics.click()
        self.assertIn("Run the checks first",
                      page.export_result.text())

    def test_approve_saves_the_file_and_records_the_ledger(self):
        from PySide6.QtWidgets import QDialog as _QDialog

        page = self._page()
        page._last_report_text = "\n".join(DOCTOR)
        recorded = []
        fake_dialog = mock.Mock()
        fake_dialog.exec.return_value = _QDialog.Accepted
        fake_dialog.content_layout.return_value = mock.Mock()
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            from core import config as _cfg
            # The save goes through the aliased
            # voice_assistant.core.feedback_report, whose lazy
            # `from .config import DATA_DIR` reads the ALIASED
            # core.config — patch DATA_DIR on BOTH copies (the
            # §5d Doctor-test pattern from the export seam:
            # top-level core.config alone leaves the write in
            # the real data/ dir and the temp dir empty).
            import voice_assistant.core.config as _va_cfg
            # Same dual copy for the ledger call: _on_send_diagnostics
            # reaches record_family through the facade (the aliased
            # module), so the mock must land on that copy too —
            # patching only top-level core.record_family leaves the
            # aliased call unmocked and `recorded` empty.
            import voice_assistant.core.record_family as _va_rf
            with mock.patch.object(_cfg, "DATA_DIR", data_dir), \
                    mock.patch.object(_va_cfg, "DATA_DIR", data_dir), \
                    mock.patch("gui.doctor_page.HudDialog",
                               return_value=fake_dialog), \
                    mock.patch.object(
                        rf, "record_diagnostics_report",
                        side_effect=recorded.append), \
                    mock.patch.object(
                        _va_rf, "record_diagnostics_report",
                        side_effect=recorded.append):
                page.btn_diagnostics.click()
            saved = list((data_dir / "diagnostics").glob(
                "vyuk-diagnostics-*.json"))
            self.assertEqual(len(saved), 1)
            stored = json.loads(saved[0].read_text(
                encoding="utf-8"))
            self.assertTrue(fr.diagnostics_report_is_safe(stored))
            self.assertEqual(stored["doctor"], DOCTOR)
            self.assertEqual(recorded, [saved[0].name])
            self.assertIn(str(saved[0]), page.export_result.text())

    def test_cancel_writes_nothing(self):
        from PySide6.QtWidgets import QDialog as _QDialog

        page = self._page()
        page._last_report_text = "\n".join(DOCTOR)
        fake_dialog = mock.Mock()
        fake_dialog.exec.return_value = _QDialog.Rejected
        fake_dialog.content_layout.return_value = mock.Mock()
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            from core import config as _cfg
            with mock.patch.object(_cfg, "DATA_DIR", data_dir), \
                    mock.patch("gui.doctor_page.HudDialog",
                               return_value=fake_dialog):
                page.btn_diagnostics.click()
            self.assertFalse((data_dir / "diagnostics").exists())
            self.assertEqual(page.export_result.text(), "")


if __name__ == "__main__":
    unittest.main()
