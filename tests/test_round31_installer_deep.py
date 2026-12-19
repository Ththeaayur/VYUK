import hashlib
import json
import os
import sys
import tempfile
import types
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from core import install_polish as ip
from core.health import asset_repair as ar


class ProgressShapeTests(unittest.TestCase):
    def test_bad_numbers_never_crash_or_overclaim(self):
        for pct in (float("nan"), float("inf"), "x", True, None):
            line = ip._stage_line({
                "stage": "brain", "state": "downloading",
                "done_bytes": 5, "total_bytes": 10, "pct": pct})
            self.assertIn("(50%)", line, pct)
        for pct, shown in ((500, "(100%)"), (-3, "(0%)")):
            line = ip._stage_line({
                "stage": "brain", "state": "downloading",
                "done_bytes": 5, "total_bytes": 10, "pct": pct})
            self.assertIn(shown, line, pct)
        line = ip._stage_line({
            "stage": "brain", "state": "downloading",
            "done_bytes": 50, "total_bytes": 10, "pct": 500})
        self.assertIn("10 B of 10 B (100%)", line)
        line = ip._stage_line({
            "stage": "brain", "state": "partial",
            "done_bytes": -5, "total_bytes": 10})
        self.assertIn("0 B of 10 B", line)
        line = ip._stage_line({
            "stage": "brain", "state": "partial",
            "done_bytes": "abc", "total_bytes": 10})
        self.assertIn("0 B of 10 B", line)

    def test_error_and_state_cannot_forge_lines(self):
        line = ip._stage_line({
            "stage": "brain", "state": "failed",
            "error": "boom\nBrain: Done"})
        self.assertNotIn("\n", line)
        line = ip._stage_line({"stage": "brain", "state": "x\nBrain: Done"})
        self.assertNotIn("\n", line)

    def test_format_bytes_invalid_reads_zero(self):
        for value in (-5, float("inf"), float("nan"), "x", None, True):
            self.assertEqual(ip.format_bytes(value), "0 B", value)

    def test_complete_flag_cannot_override_failed_stage(self):
        desc = ip.describe_pack_progress({
            "complete": True, "state": "complete", "ready": {},
            "stages": [{"stage": "brain", "state": "failed",
                        "error": "no net"}]})
        self.assertNotIn("fully set up", desc["headline"])
        self.assertNotIn("Everything is ready", desc["works_now"])

    def test_overall_clamped(self):
        desc = ip.describe_pack_progress({
            "stages": [], "overall_done_bytes": 50,
            "overall_total_bytes": 10, "overall_pct": 500})
        self.assertIn("10 B of 10 B (100%)", desc["overall_line"])


class RepairContainmentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.tree = root / "tree"
        self.outside = root / "outside"
        self.src = root / "src"
        for d in (self.tree, self.outside, self.src):
            d.mkdir()
        self.data = b"hello"
        self.digest = hashlib.sha256(self.data).hexdigest()

    def tearDown(self):
        self.tmp.cleanup()

    def test_repair_refuses_parent_symlink_escape(self):
        (self.src / "sub").mkdir()
        (self.src / "sub" / "f.txt").write_bytes(self.data)
        os.symlink(self.outside, self.tree / "sub")
        report = ar.repair_tree(
            self.tree, {"files": {"sub/f.txt": self.digest}}, self.src)
        self.assertEqual(report.repaired, [])
        self.assertEqual(report.unrepairable[0].reason,
                         "symlink-parent-refused")
        self.assertFalse((self.outside / "f.txt").exists())

    def test_verify_symlink_is_never_ok(self):
        (self.src / "f.txt").write_bytes(self.data)
        os.symlink(self.src / "f.txt", self.tree / "g.txt")
        report = ar.verify_tree(
            self.tree, {"files": {"g.txt": self.digest}})
        self.assertFalse(report.all_ok)
        self.assertEqual(report.mismatches[0].actual, "symlink")

    def test_manifest_shapes_refuse(self):
        with self.assertRaises(ValueError):
            ar.load_manifest({"files": {}})
        with self.assertRaises(ValueError):
            ar.load_manifest({"files": {
                "a/b.txt": self.digest, "a\\b.txt": "0" * 64}})
        with self.assertRaises(ValueError):
            ar.load_manifest({"files": {
                "A.txt": self.digest, "a.txt": "0" * 64}})
        with self.assertRaises(ValueError):
            ar.load_manifest({"files": {"C:/evil.txt": self.digest}})
        with self.assertRaises(ValueError):
            ar.load_manifest({"files": {"f.txt:ads": self.digest}})

    def test_repair_write_is_atomic_and_verified(self):
        (self.src / "f.txt").write_bytes(self.data)
        (self.tree / "f.txt").write_bytes(b"torn")
        report = ar.repair_tree(
            self.tree, {"files": {"f.txt": self.digest}}, self.src)
        self.assertEqual(report.repaired, ["f.txt"])
        self.assertEqual((self.tree / "f.txt").read_bytes(), self.data)
        self.assertEqual(list(self.tree.glob(".vyuk-repair-*")), [])

    def test_oversize_zip_member_refused(self):
        archive_path = Path(self.tmp.name) / "pristine.zip"
        big = b"x" * 1000
        with zipfile.ZipFile(archive_path, "w") as archive:
            archive.writestr("f.txt", big)
        digest = hashlib.sha256(big).hexdigest()
        with mock.patch.object(ar, "_pristine_bytes",
                               wraps=ar._pristine_bytes):
            with mock.patch("zipfile.ZipInfo.file_size",
                            new_callable=mock.PropertyMock,
                            return_value=100_000_000):
                report = ar.repair_tree(
                    self.tree, {"files": {"f.txt": digest}},
                    archive_path)
        self.assertEqual(report.repaired, [])
        self.assertIn("pristine-file-too-large",
                      report.unrepairable[0].reason)


class AutostartShapeTests(unittest.TestCase):
    def test_wave4f_string_false_does_not_turn_on(self):
        from core import wave4f_voice_tools as w
        calls = []
        with mock.patch.dict(w._WAVE4F_INJECT,
                             {"set_autostart": calls.append}):
            result = w.set_autostart("false")
        self.assertEqual(calls, [])
        self.assertIn("plain yes or no", result)

    def test_lifecycle_string_false_refused(self):
        from core import lifecycle
        result = lifecycle.set_autostart("false")
        self.assertFalse(result.applied)
        self.assertIn("plain yes or no", result.message)

    def test_presence_string_false_refused(self):
        from core import presence
        self.assertIn("plain yes or no", presence.set_autostart("false"))
        self.assertIn("plain yes or no", presence.set_autostart(1))

    def test_enabled_stale_or_empty_value_reads_off(self):
        from core import presence
        for value in ("", "   ", '"C:\\\\gone\\\\vyuk.exe" --minimized',
                      123, None):
            fake = types.ModuleType("winreg")
            fake.HKEY_CURRENT_USER = object()
            fake.KEY_READ = 1

            class Key:
                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

            fake.OpenKey = lambda *a, **k: Key()
            fake.QueryValueEx = lambda key, name, v=value: (v, 1)
            with mock.patch.object(sys, "platform", "win32"), \
                    mock.patch.dict(sys.modules, {"winreg": fake}):
                self.assertFalse(presence.autostart_enabled(), value)


class DownloadStateShapeTests(unittest.TestCase):
    def test_corrupt_state_fields_drop(self):
        from core.voice import local_assets_progress as prog
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "download_state.json"
            path.write_text(json.dumps({
                "last_error": "boom\nForged: Done",
                "last_failed_at": "tomorrow",
                "last_served_by": {"host": "x"},
            }), encoding="utf-8")
            with mock.patch.object(prog, "_download_state_path",
                                   return_value=path), \
                    mock.patch.object(prog, "_dl_state", None):
                state = prog._download_state()
        self.assertNotIn("\n", state["last_error"])
        self.assertIsNone(state["last_failed_at"])
        self.assertIsNone(state["last_served_by"])

    def test_future_failure_stamp_does_not_block_retry(self):
        from core.voice import local_assets_diagnose_pack as diag
        with mock.patch.object(
                diag, "_download_state",
                return_value={"last_failed_at": 2_000_000_000.0}):
            self.assertTrue(diag.auto_start_allowed(now=1_000_000_000.0))
        with mock.patch.object(
                diag, "_download_state",
                return_value={"last_failed_at": 999_999_900.0}):
            self.assertFalse(diag.auto_start_allowed(now=1_000_000_000.0))


class RemovePackHonestyTests(unittest.TestCase):
    def test_partial_failure_named(self):
        from core.voice import local_assets_diagnose_pack as diag
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            models = root / "models"
            models.mkdir()
            (models / "a.gguf").write_bytes(b"x" * 10)
            (models / "b.gguf").write_bytes(b"y" * 10)
            real_unlink = Path.unlink

            def flaky(self, missing_ok=False):
                if self.name == "b.gguf":
                    raise OSError("locked")
                return real_unlink(self, missing_ok=missing_ok)

            with mock.patch.object(diag, "MODELS_DIR", models), \
                    mock.patch.object(diag, "KOKORO_DIR", root / "no1"), \
                    mock.patch.object(diag, "WAKE_DIR", root / "no2"), \
                    mock.patch.object(diag, "bundled_assets_dir",
                                      return_value=None), \
                    mock.patch.object(Path, "unlink", flaky):
                message = diag.remove_offline_pack()
            self.assertIn("part of the offline pack", message)
            self.assertIn("could not be deleted", message)
            self.assertTrue((models / "b.gguf").exists())

    def test_symlinked_root_refused(self):
        from core.voice import local_assets_diagnose_pack as diag
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            outside = root / "outside"
            outside.mkdir()
            (outside / "keep.gguf").write_bytes(b"x" * 10)
            link = root / "models"
            os.symlink(outside, link)
            with mock.patch.object(diag, "MODELS_DIR", link), \
                    mock.patch.object(diag, "KOKORO_DIR", root / "no1"), \
                    mock.patch.object(diag, "WAKE_DIR", root / "no2"), \
                    mock.patch.object(diag, "bundled_assets_dir",
                                      return_value=None):
                message = diag.remove_offline_pack()
            self.assertIn("Couldn't remove", message)
            self.assertTrue((outside / "keep.gguf").exists())


class InstallerScriptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.iss = Path("installer/vyuk.iss").read_text(encoding="utf-8")

    def test_register_host_runs_in_silent_install(self):
        line = [ln for ln in self.iss.splitlines()
                if "--register-browser-host" in ln][0]
        self.assertNotIn("skipifsilent", line)

    def test_silent_disk_refusal_logged(self):
        self.assertIn("Log('VYUK setup stopped", self.iss)

    def test_data_delete_failure_named(self):
        self.assertIn("if not DelTree(", self.iss)
        self.assertIn("Some VYUK data could not be deleted", self.iss)

    def test_no_comments_in_installer(self):
        for line in self.iss.splitlines():
            stripped = line.strip()
            self.assertFalse(stripped.startswith(";"), line)
            self.assertFalse(stripped.startswith("//"), line)


if __name__ == "__main__":
    unittest.main()
