import hashlib
import json
import os
import sys
import tempfile
import types
import unittest
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from core import install_polish as ip
from core import lifecycle
from core import setup_pieces as sp
from core.health import asset_repair as ar


class ConsentTruthinessTests(unittest.TestCase):
    def test_autostart_consent_string_false_never_grants(self):
        with tempfile.TemporaryDirectory() as td:
            for value in ("false", "yes", 1, None):
                record = lifecycle.record_autostart_consent(value, td)
                self.assertFalse(record["autostart_consent"], value)
                self.assertFalse(lifecycle.get_autostart_consent(td))
            lifecycle.record_autostart_consent(True, td)
            self.assertTrue(lifecycle.get_autostart_consent(td))
            lifecycle.record_autostart_consent("false", td)
            self.assertTrue(lifecycle.get_autostart_consent(td))

    def test_brain_consent_string_false_never_accepts(self):
        from core.voice import local_assets_progress as prog
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "brain_download_consent.json"
            with mock.patch.object(prog, "_brain_consent_path",
                                   return_value=path):
                prog.record_brain_consent("false")
                self.assertFalse(path.exists())
                self.assertEqual(prog.brain_consent_status(), "needed")
                prog.record_brain_consent(True)
                self.assertEqual(prog.brain_consent_status(), "accepted")
                prog.record_brain_consent("no")
                self.assertEqual(prog.brain_consent_status(), "accepted")


class AutostartVerificationTests(unittest.TestCase):
    def test_applied_false_when_state_does_not_change(self):
        class Stuck:
            def set_autostart(self, enabled):
                return "Could not change auto-start: denied"

            def autostart_enabled(self):
                return False

        with tempfile.TemporaryDirectory() as td:
            lifecycle.record_autostart_consent(True, td)
            result = lifecycle.set_autostart(True, td, Stuck())
        self.assertFalse(result.applied)
        self.assertFalse(result.enabled)

    def test_foreign_or_malformed_command_reads_off(self):
        from core import presence
        for value in ('"', "evil.exe", '"C:\\Windows\\notepad.exe"',
                      '"C:\\Python\\python.exe" other.py'):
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


class FirstRunProgressTests(unittest.TestCase):
    def test_ready_string_false_is_not_working(self):
        desc = ip.describe_pack_progress({
            "complete": "false", "state": "idle",
            "ready": {"ears": "false", "voice": True, "brain": False},
            "stages": []})
        self.assertIn("Working now: Voice.", desc["works_now"])
        self.assertNotIn("Listening", desc["works_now"])
        self.assertNotIn("fully set up", desc["headline"])

    def test_duplicate_stage_and_bad_state_shapes(self):
        desc = ip.describe_pack_progress({
            "state": "banana\nForged", "ready": {},
            "stages": [
                {"stage": "brain", "state": "done"},
                {"stage": "brain", "state": "failed",
                 "error": "no net"},
                {"stage": "voice", "state": 123},
            ]})
        self.assertEqual(len(desc["stage_lines"]), 2)
        self.assertIn("Waiting", desc["stage_lines"][1])
        self.assertNotIn("\n", desc["headline"])


class SetupPiecesTests(unittest.TestCase):
    def test_signal_and_onboarded_truthiness(self):
        states = sp.piece_states({"google": "false", "mic": True}, set())
        self.assertEqual(states["google"], "open")
        self.assertEqual(states["mic"], "done")
        self.assertFalse(sp.card_visible(
            onboarded="false", signals={}, declines=set(),
            snoozed_until=None))

    def test_snooze_aware_and_far_future(self):
        aware = (datetime.now(timezone.utc)
                 + timedelta(days=1)).isoformat()
        self.assertTrue(sp.is_snoozed(aware))
        self.assertFalse(sp.is_snoozed("9999-01-01T00:00:00"))
        store = {}
        sp.write_declines(store, "mic")
        self.assertEqual(store, {})
        sp.write_declines(store, {"mic"})
        self.assertEqual(store[sp.DECLINED_KEY], "mic")

    def test_token_symlink_and_oversize_do_not_count(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            real = root / "real.json"
            real.write_text('{"token": "x"}', encoding="utf-8")
            link = root / "gemini_token.json"
            os.symlink(real, link)
            self.assertFalse(sp._token_present(link))
            big = root / "google_token.json"
            big.write_text('{"token": "' + "x" * 1_000_001 + '"}',
                           encoding="utf-8")
            self.assertFalse(sp._token_present(big))


class RepairContainmentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.tree = root / "tree"
        self.src = root / "src"
        self.outside = root / "outside"
        for d in (self.tree, self.src, self.outside):
            d.mkdir()
        self.data = b"hello"
        self.digest = hashlib.sha256(self.data).hexdigest()

    def tearDown(self):
        self.tmp.cleanup()

    def test_manifest_itself_case_variant_refused(self):
        (self.src / "Install_Manifest.json").write_bytes(self.data)
        report = ar.repair_tree(
            self.tree,
            {"files": {"Install_Manifest.json": self.digest}},
            self.src)
        self.assertEqual(report.repaired, [])
        self.assertEqual(report.unrepairable[0].reason,
                         "manifest-itself")

    def test_pristine_parent_symlink_not_followed(self):
        (self.outside / "g.txt").write_bytes(self.data)
        os.symlink(self.outside, self.src / "sub")
        report = ar.repair_tree(
            self.tree, {"files": {"sub/g.txt": self.digest}}, self.src)
        self.assertEqual(report.repaired, [])
        self.assertFalse((self.tree / "sub" / "g.txt").exists())

    def test_directory_target_named_plainly(self):
        (self.tree / "f.txt").mkdir()
        (self.src / "f.txt").write_bytes(self.data)
        verify = ar.verify_tree(
            self.tree, {"files": {"f.txt": self.digest}})
        self.assertEqual(verify.mismatches[0].actual, "directory")
        report = ar.repair_tree(
            self.tree, {"files": {"f.txt": self.digest}}, self.src)
        self.assertEqual(report.unrepairable[0].reason,
                         "target-is-directory")

    def test_zip_duplicate_entry_refused(self):
        archive = Path(self.tmp.name) / "pristine.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("f.txt", self.data)
            zf.writestr("f.txt", self.data)
        report = ar.repair_tree(
            self.tree, {"files": {"f.txt": self.digest}}, archive)
        self.assertEqual(report.repaired, [])
        self.assertIn("duplicate", report.unrepairable[0].reason)


class LitePackGateTests(unittest.TestCase):
    def test_unknown_and_missing_value_args_fail(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "check_lite_pack",
            Path(__file__).parent.parent / "installer"
            / "check_lite_pack.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertEqual(module.main(["--requrie"]), 1)
        self.assertEqual(module.main(["--assets-dir"]), 1)
        self.assertEqual(
            module.main(["--kokoro-only", "--without-whisper"]), 1)
        self.assertEqual(
            module.main(["--require", "--require"]), 1)

    def test_symlinked_staged_file_does_not_count(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "check_lite_pack",
            Path(__file__).parent.parent / "installer"
            / "check_lite_pack.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            assets = root / "assets"
            kokoro = assets / "voices" / "kokoro"
            kokoro.mkdir(parents=True)
            real = root / "real.onnx"
            real.write_bytes(b"x" * 1_000_001)
            os.symlink(real, kokoro / "kokoro-v1.0.onnx")
            (kokoro / "voices-v1.0.bin").write_bytes(b"x" * 100_001)
            ok, lines, _total = module.check_lite_pack(
                assets, kokoro_only=True)
        self.assertFalse(ok)
        self.assertTrue(any("MISSING" in line for line in lines))


class DownloadTrackerTests(unittest.TestCase):
    def test_progress_shapes_never_crash_or_coerce(self):
        from core.voice import local_assets_progress as prog
        prog._progress_begin("brain", total=float("inf"), done="x")
        prog._progress_update("brain", done=float("nan"),
                              total=-5, state=123,
                              error="boom\nForged", via=123)
        rec = prog._progress_assets["brain"]
        self.assertIsNone(rec["total"])
        self.assertEqual(rec["done"], 0)
        self.assertEqual(rec["state"], "downloading")
        self.assertNotIn("\n", rec["error"])
        self.assertNotIn("via", rec)
        prog._progress_set_run_state("banana")
        self.assertNotEqual(prog._progress_run_state, "banana")

    def test_save_state_patch_validated(self):
        from core.voice import local_assets_progress as prog
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "download_state.json"
            with mock.patch.object(prog, "_download_state_path",
                                   return_value=path), \
                    mock.patch.object(prog, "_dl_state", None):
                prog._save_download_state({
                    "last_error": "boom\nForged: Done",
                    "last_failed_at": "tomorrow",
                    "last_served_by": {"host": "x"},
                    "extra": "kept-out",
                })
                state = prog._download_state()
        self.assertNotIn("\n", state["last_error"])
        self.assertIsNone(state["last_failed_at"])
        self.assertIsNone(state["last_served_by"])
        self.assertNotIn("extra", state)


class EnsureHonestyTests(unittest.TestCase):
    def test_download_manager_rejects_non_callable(self):
        from core.voice.local_assets_ensure import DownloadManager
        manager = DownloadManager()
        self.assertFalse(manager.start("not-callable"))
        self.assertFalse(manager.start(lambda line: None, done_cb=123))
        self.assertFalse(manager.is_running())

    def test_preflight_verdict_shapes(self):
        from core.voice import local_assets_proxy as proxy
        from core.resilience import resilience_power as rp
        dest = Path(tempfile.gettempdir()) / "model.gguf"
        with mock.patch.object(
                rp, "preflight_free_space",
                return_value={"ok": "false", "free": -5}):
            refusal = proxy._preflight_refusal(dest, 1000)
        self.assertIsNotNone(refusal)
        with mock.patch.object(
                rp, "preflight_free_space", return_value="junk"):
            self.assertIsNone(proxy._preflight_refusal(dest, 1000))


class InstallerScriptTests(unittest.TestCase):
    def test_silent_uninstall_never_prompts_and_env_named(self):
        text = (Path(__file__).parent.parent / "installer"
                / "vyuk.iss").read_text(encoding="utf-8")
        self.assertIn("UninstallSilent()", text)
        self.assertIn("could not delete", text)
        self.assertNotIn(";", "\n".join(
            line for line in text.splitlines()
            if line.strip().startswith(";")))


if __name__ == "__main__":
    unittest.main()
