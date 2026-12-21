import io
import json
import os
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT.parent) not in sys.path:
    sys.path.insert(0, str(ROOT.parent))

import doctor


def run_check(fn, *args, **kwargs):
    doctor._counts.update(PASS=0, WARN=0, FAIL=0)
    doctor._check_outcomes.clear()
    doctor._CURRENT_CHECK_NAME = fn.__name__
    buf = io.StringIO()
    with redirect_stdout(buf):
        fn(*args, **kwargs)
    return dict(doctor._counts), buf.getvalue()


class SecretsEgressTests(unittest.TestCase):
    def _secrets(self, root, backend="machine-key", envelope=None):
        store = types.SimpleNamespace(
            active_backend_name=lambda: backend,
            envelope_backend=envelope or (lambda text: None))
        token = types.SimpleNamespace(
            token_store_location=lambda name: "none")

        def fake_import(name):
            return token if "google_services_token" in name else store
        with mock.patch.object(doctor, "ROOT", root), \
                mock.patch.object(doctor.importlib, "import_module",
                                  side_effect=fake_import):
            return run_check(doctor.check_secrets_storage)

    def test_unknown_stored_envelope_backend_warns(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "data").mkdir()
            (root / "data" / "google_token.json").write_text(
                "VYUKENC1:banana:xyz", encoding="utf-8")
            counts, out = self._secrets(
                root, envelope=lambda text: "banana"
                if "banana" in text else None)
        self.assertEqual(counts["WARN"], 1)
        self.assertEqual(counts["PASS"], 0)
        self.assertIn("unrecognised backend", out)

    def test_private_key_and_webhook_env_plaintext_warn(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "data").mkdir()
            (root / ".env").write_text(
                "PRIVATE_KEY=plain-one\nWEBHOOK_URL=https://x/y\n"
                "TOKEN_BUDGET=50\n", encoding="utf-8")
            counts, out = self._secrets(root)
        self.assertEqual(counts["WARN"], 1)
        self.assertIn("PRIVATE_KEY", out)
        self.assertNotIn("TOKEN_BUDGET", out)
        self.assertNotIn("plain-one", out)

    def test_env_symlink_warns(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "data").mkdir()
            target = root / "elsewhere.env"
            target.write_text("GEMINI_API_KEY=x\n", encoding="utf-8")
            try:
                (root / ".env").symlink_to(target)
            except OSError:
                self.skipTest("symlinks unavailable")
            counts, out = self._secrets(root)
        self.assertEqual(counts["WARN"], 1)
        self.assertIn(".env (a link)", out)

    def test_egress_unknown_mode_named(self):
        cfg = types.SimpleNamespace(
            config=types.SimpleNamespace(
                brain_engine="banana", cloud_provider="gemini",
                local_backend="builtin"))
        with mock.patch.object(doctor.importlib, "import_module",
                               return_value=cfg):
            counts, out = run_check(doctor.check_data_egress)
        self.assertEqual(counts["WARN"], 1)
        self.assertIn("cannot be verified", out)
        self.assertNotIn("[currently selected]", out)


class ReceiptPriceTests(unittest.TestCase):
    def test_receipt_duplicate_key_and_bad_id_malformed(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "r.jsonl"
            path.write_text("\n".join([
                '{"type":"attempt","type":"outcome",'
                '"receipt_id":"b","status":"succeeded"}',
                json.dumps({"type": "attempt", "receipt_id": "",
                            "dispatched": True}),
                json.dumps({"type": "attempt", "receipt_id": 7,
                            "dispatched": True}),
            ]) + "\n", encoding="utf-8")
            scan = doctor.scan_receipt_store(path)
        self.assertEqual(scan["malformed"]["duplicate-key"], 1)
        self.assertEqual(scan["malformed"]["bad-id"], 2)
        self.assertEqual(scan["attempts"], 0)

    def test_receipt_outcome_cannot_clear_dispatched(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "r.jsonl"
            path.write_text("\n".join([
                json.dumps({"type": "attempt", "receipt_id": "a",
                            "dispatched": True}),
                json.dumps({"type": "outcome", "receipt_id": "a",
                            "status": "unknown",
                            "dispatched": False}),
            ]) + "\n", encoding="utf-8")
            scan = doctor.scan_receipt_store(path)
        self.assertEqual(scan["unknown_attempts"], 1)

    def test_price_table_empty_providers_and_dupes_warn(self):
        for payload in (
                json.dumps({"checked_date": "2026-12-20",
                            "providers": {}}),
                json.dumps({"checked_date": "2026-12-20",
                            "providers": {"x": {
                                "rate_in_per_m": -1,
                                "rate_out_per_m": 2}}}),
                '{"checked_date":"2020-01-01",'
                '"checked_date":"2026-12-20","providers":{"x":'
                '{"rate_in_per_m":1,"rate_out_per_m":2}}}'):
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / "core").mkdir()
                (root / "core" / "byok_price_table.json").write_text(
                    payload, encoding="utf-8")
                with mock.patch.object(doctor, "ROOT", root):
                    counts, _ = run_check(
                        doctor.check_price_table_freshness)
            self.assertEqual(counts["WARN"], 1, payload)
            self.assertEqual(counts["PASS"], 0, payload)


class CompletenessTests(unittest.TestCase):
    def test_assets_fake_media_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            assets = root / "gui" / "assets"
            assets.mkdir(parents=True)
            for name in ("vyuk_icon.png", "wake.wav", "sent.wav",
                         "done.wav", "error.wav"):
                (assets / name).write_text("not media",
                                           encoding="utf-8")
            with mock.patch.object(doctor, "ROOT", root):
                counts, out = run_check(doctor.check_assets)
        self.assertEqual(counts["FAIL"], 1)
        self.assertIn("not valid media", out)

    def test_mac_permissions_missing_grants_warn(self):
        mod = types.SimpleNamespace(
            permission_inventory=lambda platform=None: [
                {"label": "Microphone", "state": "granted",
                 "detail": "ok"}])
        with mock.patch.object(doctor.importlib, "import_module",
                               return_value=mod):
            counts, out = run_check(
                doctor.check_macos_permissions, platform="darwin")
        self.assertEqual(counts["WARN"], 2)
        self.assertIn("Accessibility", out)
        self.assertIn("not checked", out)

    def test_integrity_zero_checked_named(self):
        mod = types.SimpleNamespace(
            verify_install_tree=lambda root: {
                "ok": True, "problems": [], "checked": 0})
        with mock.patch.object(doctor.importlib, "import_module",
                               return_value=mod):
            counts, out = run_check(doctor.check_integrity)
        self.assertEqual(counts["WARN"], 1)
        self.assertIn("verified no program files", out)
        self.assertNotIn("0 problem(s)", out)


class WorkerParseTests(unittest.TestCase):
    def test_worker_categories_case_normalised(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from gui.doctor_worker import _DoctorWorker
        worker = _DoctorWorker(categories="Runtime")
        self.assertEqual(worker._categories, ["runtime"])


class RepairClaimTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])
        from gui.doctor_page import DoctorPage
        cls.page = DoctorPage.__new__(DoctorPage)
        cls.page._repair_running = True
        cls.page._verify_base = None
        cls.page._verify_worker = None

    def test_verify_counts_without_findings_inconclusive(self):
        from PySide6.QtWidgets import QLabel
        label = QLabel("Done: x")
        self.page._verify_base = (label, "Done: x")
        self.page._on_verify_done(
            {"ok": True, "findings": [],
             "check_counts": {"PASS": 0, "WARN": 0, "FAIL": 1}},
            {}, {"verify_check": "check_brain",
                 "verify_label": "Brain"}, label)
        self.assertIn("inconclusive", label.text())
        self.assertNotIn("Re-checked: PASS", label.text())

    def test_repair_not_offered_for_pass(self):
        self.assertIsNone(self.page._repair_for(
            {"label": "Dependency: numpy", "status": "PASS",
             "detail": "installed"}))
        self.assertIsNone(self.page._repair_for(
            {"label": "Tool receipt store", "status": "PASS",
             "detail": "fine"}))

    def test_no_repair_prefix_needs_boundary(self):
        reason = self.page._no_repair_reason(
            {"label": "Brainstorm notes", "detail": ""})
        self.assertIn("no safe automatic repair", reason)

    def test_pip_spec_revalidated(self):
        result = self.page._run_sync_repair(
            {"kind": "pip", "spec": "evil-package"})
        self.assertFalse(result["ok"])
        self.assertIn("outside", result["evidence"])

    def test_receipt_repair_backup_symlink_not_followed(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "receipts.db"
            store.write_bytes(b"corrupt")
            victim = Path(tmp) / "victim.txt"
            victim.write_text("keep", encoding="utf-8")
            import datetime
            stamp = datetime.datetime.now().strftime(
                "%Y%m%d-%H%M%S")
            try:
                (Path(tmp) / f"receipts.db.bak-{stamp}").symlink_to(
                    victim)
            except OSError:
                self.skipTest("symlinks unavailable")
            _mods = [doctor]
            _va = sys.modules.get("voice_assistant.doctor")
            if _va is not None and _va is not doctor:
                _mods.append(_va)
            with mock.patch.object(
                    _mods[0], "_receipt_store_path",
                    return_value=store), \
                    mock.patch.object(
                        _mods[-1], "_receipt_store_path",
                        return_value=store):
                result = self.page._run_receipt_repair()
            self.assertTrue(result["ok"], result)
            self.assertEqual(victim.read_text(encoding="utf-8"),
                             "keep")
            self.assertFalse(store.exists())


if __name__ == "__main__":
    unittest.main()
