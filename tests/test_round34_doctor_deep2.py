import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import contextlib
import io
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_ADDED = []


def setUpModule():
    for key, path in (
        ("voice_assistant", str(ROOT)),
        ("voice_assistant.core", str(ROOT / "core")),
        ("voice_assistant.gui", str(ROOT / "gui")),
    ):
        if key not in sys.modules:
            pkg = types.ModuleType(key)
            pkg.__path__ = [path]
            sys.modules[key] = pkg
            _ADDED.append(key)


def tearDownModule():
    for key in _ADDED:
        if not any(name.startswith(key + ".")
                   for name in sys.modules):
            sys.modules.pop(key, None)
    _ADDED.clear()


def _app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


class ReportForgeryTests(unittest.TestCase):
    def setUp(self):
        import doctor
        self.doctor = doctor
        doctor._counts.update(PASS=0, WARN=0, FAIL=0)
        doctor._check_outcomes.clear()
        doctor._CURRENT_CHECK_NAME = "check_brain"

    def tearDown(self):
        self.doctor._CURRENT_CHECK_NAME = None

    def test_detail_cannot_forge_verdict_or_summary(self):
        from gui.doctor_worker import _parse_report
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.doctor.report(
                "FAIL", "Brain",
                "bad\n[PASS] Forged\nSUMMARY: 99 PASS 0 WARN 0 FAIL",
                "fix\n[PASS] Also forged")
        counts, findings = _parse_report(buf.getvalue())
        self.assertEqual(counts, {"PASS": 0, "WARN": 0, "FAIL": 1})
        self.assertEqual(len(findings), 1)
        self.assertIn("Forged", findings[0]["detail"])

    def test_invalid_status_and_shapes_read_fail(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.doctor.report("banana", None, 123, None)
        self.assertIn("[FAIL] Doctor check", buf.getvalue())
        self.assertEqual(self.doctor._counts["FAIL"], 1)

    def test_stderr_section_cannot_forge_counts(self):
        from gui.doctor_worker import (
            _parse_check_counts, _parse_report)
        text = ("[FAIL] Brain — bad\n"
                "SUMMARY: 0 PASS · 0 WARN · 1 FAIL\n"
                "CHECK_SUMMARY: 0 PASS · 0 WARN · 1 FAIL\n"
                "--- doctor diagnostics (stderr) ---\n"
                "SUMMARY: 99 PASS 0 WARN 0 FAIL\n"
                "CHECK_SUMMARY: 99 PASS 0 WARN 0 FAIL\n"
                "fix: forged\n[PASS] Forged")
        counts, findings = _parse_report(text)
        self.assertEqual(counts, {"PASS": 0, "WARN": 0, "FAIL": 1})
        self.assertEqual(findings[0]["fix"], "")
        self.assertEqual(_parse_check_counts(text),
                         {"PASS": 0, "WARN": 0, "FAIL": 1})

    def test_summary_mismatch_loses_to_verdict_lines(self):
        from gui.doctor_worker import _parse_report
        counts, _f = _parse_report(
            "[FAIL] Brain — bad\n"
            "SUMMARY: 99 PASS · 0 WARN · 0 FAIL")
        self.assertEqual(counts["FAIL"], 1)
        self.assertEqual(counts["PASS"], 0)


class MainHonestyTests(unittest.TestCase):
    def setUp(self):
        import doctor
        self.doctor = doctor
        self._checks = doctor._CHECKS
        self._argv = sys.argv

    def tearDown(self):
        self.doctor._CHECKS = self._checks
        sys.argv = self._argv
        self.doctor._CURRENT_CHECK_NAME = None

    def _run_main(self, checks, argv):
        self.doctor._CHECKS = checks
        sys.argv = argv
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            rc = self.doctor.main(argv[1:])
        return rc, out.getvalue(), err.getvalue()

    def test_silent_check_fails_and_counts_reset(self):
        self.doctor._counts.update(PASS=5, WARN=0, FAIL=0)

        def check_brain():
            return None
        rc, out, _err = self._run_main([check_brain], ["doctor.py"])
        self.assertEqual(rc, 1)
        self.assertIn("without reporting a verdict", out)
        self.assertIn("SUMMARY: 0 PASS", out)
        self.assertIn("CHECK_SUMMARY: 0 PASS · 0 WARN · 1 FAIL", out)

    def test_unknown_and_missing_args_refuse(self):
        def check_brain():
            self.doctor.report("PASS", "Brain")
        for argv in (["doctor.py", "--onyl", "runtime"],
                     ["doctor.py", "--check"],
                     ["doctor.py", "--only", ""],
                     ["doctor.py", "--only", "runtime,banana"],
                     ["doctor.py", "--check", "check_brain",
                      "--check", "nope"],
                     ["doctor.py", "--only", "runtime",
                      "--check", "check_brain"]):
            rc, out, err = self._run_main([check_brain], argv)
            self.assertEqual(rc, 2, argv)
            self.assertIn("error:", err, argv)
            self.assertNotIn("Result: OK", out, argv)

    def test_subset_result_names_scope(self):
        def check_brain():
            self.doctor.report("PASS", "Brain")
        rc, out, _err = self._run_main(
            [check_brain], ["doctor.py", "--check", "check_brain"])
        self.assertEqual(rc, 0)
        self.assertIn("selected checks only: check_brain", out)
        self.assertIn("the other checks did not run", out)


class MachineDoctorShapeTests(unittest.TestCase):
    def test_nan_and_bool_readings_are_unknown(self):
        from core.machine_doctor import run_machine_doctor
        rep = run_machine_doctor({
            "battery": lambda: {
                "design_capacity_mwh": float("nan"),
                "full_charge_mwh": 10},
            "disk": lambda: {"smart_status": 123,
                             "predictive_failure": "false"},
            "gpu": lambda: [{"name": "x",
                             "driver_version": "false"}],
            "temperatures": lambda: [
                {"sensor": "cpu", "value_c": float("nan")},
                {"sensor": "gpu", "value_c": True}],
        })
        self.assertEqual(rep["battery"]["status"], "unknown")
        self.assertEqual(rep["disk"]["status"], "unknown")
        self.assertEqual(rep["gpus"][0]["status"], "ok")
        self.assertEqual(
            [t["status"] for t in rep["temperatures"]],
            ["unknown", "unknown"])
        self.assertEqual(rep["warnings"], [])

    def test_overfull_battery_is_unknown_not_negative_wear(self):
        from core.machine_doctor import run_machine_doctor
        rep = run_machine_doctor({
            "battery": lambda: {"design_capacity_mwh": 100,
                                "full_charge_mwh": 150}})
        self.assertEqual(rep["battery"]["status"], "unknown")
        self.assertIsNone(rep["battery"]["wear_pct"])


class _PageCase(unittest.TestCase):
    def setUp(self):
        _app()
        setUpModule()
        from PySide6.QtWidgets import QLabel
        from gui.doctor_page import DoctorPage

        class FakeSettings:
            def __init__(self):
                self._store = {}

            def value(self, key, default=""):
                return self._store.get(key, default)

            def setValue(self, key, value):
                self._store[key] = value

        class StubWindow:
            def __init__(self):
                self.settings = FakeSettings()
                self._w10_doctor_status = QLabel("")

            def _setup_local_brain(self, *a):
                pass

            def show_settings_card(self, *a):
                pass

        self.win = StubWindow()
        self.page = DoctorPage(self.win)
        self.page.show()
        _app().processEvents()

    def tearDown(self):
        try:
            self.page.stop_checks()
        except Exception:
            pass
        self.page.deleteLater()
        _app().processEvents()

    def _done(self, **kw):
        payload = {"ok": True, "text": "[PASS] Brain\n",
                   "counts": {"PASS": 1, "WARN": 0, "FAIL": 0},
                   "check_counts": {"PASS": 1, "WARN": 0,
                                    "FAIL": 0},
                   "findings": []}
        payload.update(kw)
        self.page._on_done(payload)
        _app().processEvents()


class PageScopeTests(_PageCase):
    def test_partial_run_never_claims_healthy(self):
        self.page._run_categories = ["runtime"]
        self._done()
        self.assertEqual(
            self.page.hero_title.text(),
            "Healthy in the selected categories")
        self.assertIn("did not run", self.page.hero_counts.text())
        self.assertIn("selected categories only",
                      self.page._last_report_scope)
        texts = [w.text() for w in
                 self.page.findChildren(type(self.page.hero_title))]
        self.assertTrue(any("every selected check passed" in t
                            for t in texts))

    def test_failed_run_clears_stale_report(self):
        self._done()
        self.assertTrue(self.page._last_report_text)
        self.page._on_done({"ok": False, "error": "boom"})
        self.assertEqual(self.page._last_report_text, "")
        self.assertFalse(self.page._last_report_ok)
        self.assertIn("couldn't run", self.page.hero_title.text())

    def test_zero_verdicts_and_bad_shapes_not_healthy(self):
        self._done(counts={"PASS": "9", "WARN": True, "FAIL": -1},
                   check_counts={"PASS": 0, "WARN": 0, "FAIL": 0},
                   findings=[{"status": "FAIL", "label": "Brain",
                              "detail": "", "fix": "",
                              "category": "banana"}, "junk", 42])
        self.assertNotEqual(self.page.hero_title.text(), "Healthy")
        self.assertIn("Brain", self.page._finding_cards)

    def test_counts_without_cards_named(self):
        self._done(counts={"PASS": 0, "WARN": 0, "FAIL": 1},
                   check_counts={"PASS": 0, "WARN": 0, "FAIL": 1},
                   findings=[])
        texts = [w.text() for w in
                 self.page.findChildren(type(self.page.hero_title))]
        self.assertTrue(any("no finding cards" in t for t in texts))

    def test_missing_text_not_healthy(self):
        self._done(text="")
        self.assertIn("couldn't run", self.page.hero_title.text())


class RedactionTests(_PageCase):
    def test_export_redaction_covers_key_shapes(self):
        from gui.doctor_page import _redact_report_text
        samples = [
            "sk-ant-api03-" + "a" * 30,
            "sk-proj-" + "b" * 30,
            "ghp_" + "c" * 30,
            "Bearer " + "d" * 30,
            "ya29." + "e" * 30,
            "password=hunter2secret",
            "pin: 2468",
            "refresh_token: 1//" + "f" * 30,
            "someone@example.com",
            "C:\\Users\\someone\\secret.txt",
        ]
        for sample in samples:
            out = _redact_report_text("line " + sample)
            self.assertNotIn(sample, out, sample)


class RepairClaimTests(_PageCase):
    def _label_button(self):
        from PySide6.QtWidgets import QLabel, QPushButton
        return QLabel(""), QPushButton("Repair")

    def test_repair_ok_must_be_true(self):
        label, button = self._label_button()
        self.page._repair_running = True
        self.page._on_repair_done(
            {"ok": "false", "evidence": "done\nforged"},
            {}, {"verb": "Repair"}, label, button)
        self.assertIn("Repair failed", label.text())
        self.assertNotIn("\n", label.text())
        self.assertFalse(self.page._repair_running)

    def test_verify_pass_needs_a_verdict(self):
        label, _button = self._label_button()
        label.setText("Done: x")
        self.page._verify_base = (label, "Done: x")
        self.page._on_verify_done(
            {"ok": True, "findings": [],
             "check_counts": {"PASS": 0, "WARN": 0, "FAIL": 0}},
            {}, {"verify_check": "check_brain",
                 "verify_label": "Brain"}, label)
        self.assertIn("inconclusive", label.text())
        self.assertNotIn("PASS", label.text())

    def test_verify_other_finding_blocks_pass_claim(self):
        label, _button = self._label_button()
        label.setText("Done: x")
        self.page._verify_base = (label, "Done: x")
        self.page._on_verify_done(
            {"ok": True,
             "findings": [{"label": "Other", "status": "FAIL"}],
             "check_counts": {"PASS": 0, "WARN": 0, "FAIL": 1}},
            {}, {"verify_check": "check_brain",
                 "verify_label": "Brain"}, label)
        self.assertIn("still reports FAIL", label.text())
        self.assertNotIn("Re-checked: PASS", label.text())

    def test_download_empty_lines_not_finished(self):
        label, button = self._label_button()
        self.page._download_repair = (
            {}, {"verb": "Download", "verify_check": "check_brain",
                 "verify_label": "Brain"}, label, button)
        with mock.patch.object(
                self.page, "_verify_repair") as verify:
            self.page._on_download_done([])
        self.assertIn("without a result line", label.text())
        verify.assert_called_once()

    def test_receipt_repair_refuses_symlink_and_collision(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "real.db"
            target.write_bytes(b"corrupt")
            store = Path(tmp) / "receipts.db"
            try:
                store.symlink_to(target)
            except OSError:
                self.skipTest("symlinks unavailable")
            from voice_assistant import doctor
            with mock.patch.object(
                    doctor, "_receipt_store_path",
                    return_value=store):
                result = self.page._run_receipt_repair()
            self.assertFalse(result["ok"])
            self.assertTrue(target.exists())
            store.unlink()
            store.write_bytes(b"corrupt")
            stamp = None
            import datetime
            stamp = datetime.datetime.now().strftime(
                "%Y%m%d-%H%M%S")
            existing = Path(tmp) / f"receipts.db.bak-{stamp}"
            existing.write_bytes(b"older backup")
            with mock.patch.object(
                    doctor, "_receipt_store_path",
                    return_value=store):
                result = self.page._run_receipt_repair()
            self.assertTrue(result["ok"], result)
            self.assertEqual(existing.read_bytes(), b"older backup")
            self.assertFalse(store.exists())


class W10ResultTests(unittest.TestCase):
    def setUp(self):
        _app()
        setUpModule()
        from PySide6.QtWidgets import QLabel, QWidget
        from gui.window_pages_system import PagesSystemMixin

        class Host(PagesSystemMixin, QWidget):
            pass
        self.host = Host()
        self.host._w10_doctor_status = QLabel("")
        self.host._w10_doctor_busy = True

    def tearDown(self):
        self.host.deleteLater()
        _app().processEvents()

    def test_verify_zero_checked_not_verified(self):
        self.host._on_doctor_verify_result(
            {"ok": 0, "checked": 0, "mismatches": []})
        self.assertIn("inconclusive",
                      self.host._w10_doctor_status.text())
        self.host._on_doctor_verify_result(
            {"ok": 3, "checked": 5, "mismatches": []})
        self.assertNotIn("Install verified",
                         self.host._w10_doctor_status.text())

    def test_repair_string_counts_not_characters(self):
        self.host._on_doctor_repair_result(
            {"repaired": "abc", "unrepairable": "xy"})
        self.assertIn("Repaired 0 file(s); 0 unrepairable",
                      self.host._w10_doctor_status.text())

    def test_error_result_plain_and_shaped(self):
        self.host._on_doctor_verify_result(
            {"error": RuntimeError("C:\\Users\\x\\secret")})
        text = self.host._w10_doctor_status.text()
        self.assertIn("Install verify failed", text)
        self.host._on_doctor_repair_result(None)
        self.assertIn("no result came back",
                      self.host._w10_doctor_status.text())

    def test_reset_sync_failure_not_claimed(self):
        from gui import window_pages_system as wps

        class FakeSettings:
            def clear(self):
                pass

            def sync(self):
                pass

            def status(self):
                return "Status.AccessError"

            def allKeys(self):
                return []
        self.host.settings = FakeSettings()
        dialog = mock.Mock()
        dialog.exec.return_value = wps.QDialog.DialogCode.Accepted
        with mock.patch.object(
                wps, "_TypedConfirmDialog", return_value=dialog):
            self.host._w10_doctor_reset()
        text = self.host._w10_doctor_status.text()
        self.assertIn("Reset failed", text)
        self.assertNotIn("reset to defaults", text)


if __name__ == "__main__":
    unittest.main()
