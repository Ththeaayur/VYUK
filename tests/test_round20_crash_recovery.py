import hashlib
import json
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import crash_dialog as cd
from core import feedback_report as fr
from core import safemode
from core import w10_wiring
from core.fleet_redaction import redact_log_text
from core.resilience.resilience_power import CrashCounter, engage_safe_mode
from core.triage3_identity_redact_select import diagnostics_preview


class CrashLoopTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.marker = os.path.join(self.tmp.name, "unclean_exit.marker")
        self.flag = os.path.join(self.tmp.name, "safe_mode.flag")

    def tearDown(self):
        self.tmp.cleanup()

    def test_three_consecutive_unclean_runs_engage_safe_mode(self):
        self.assertFalse(cd.mark_run_started(path=self.marker))
        self.assertFalse(os.path.exists(self.flag))
        self.assertTrue(cd.mark_run_started(path=self.marker))
        self.assertEqual(cd.unclean_streak(), 1)
        self.assertFalse(os.path.exists(self.flag))
        cd.mark_run_started(path=self.marker)
        self.assertEqual(cd.unclean_streak(), 2)
        self.assertFalse(os.path.exists(self.flag))
        cd.mark_run_started(path=self.marker)
        self.assertEqual(cd.unclean_streak(), 3)
        self.assertTrue(os.path.exists(self.flag))
        self.assertTrue(cd.safe_mode_engaged_by_crash_loop())
        self.assertTrue(safemode.is_safe_mode(data_dir=self.tmp.name, env={}))

    def test_clean_exit_resets_streak(self):
        cd.mark_run_started(path=self.marker)
        cd.mark_run_started(path=self.marker)
        cd.mark_run_started(path=self.marker)
        cd.mark_clean_exit(path=self.marker)
        self.assertFalse(cd.mark_run_started(path=self.marker))
        self.assertEqual(cd.unclean_streak(), 0)
        self.assertFalse(os.path.exists(self.flag))

    def test_clear_keeps_current_marker_so_later_crash_is_seen(self):
        cd.mark_run_started(path=self.marker)
        cd.mark_run_started(path=self.marker)
        cd.clear_unclean_marker(path=self.marker)
        self.assertFalse(cd.previous_run_was_unclean())
        self.assertTrue(os.path.exists(self.marker))
        self.assertTrue(cd.mark_run_started(path=self.marker))

    def test_corrupt_marker_counts_as_one_unclean(self):
        with open(self.marker, "w") as fh:
            fh.write("{torn")
        self.assertTrue(cd.mark_run_started(path=self.marker))
        self.assertEqual(cd.unclean_streak(), 1)


class ExitSafeModeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.flag = os.path.join(self.tmp.name, "safe_mode.flag")

    def tearDown(self):
        self.tmp.cleanup()

    def test_exit_removes_flag_and_names_next_restart(self):
        open(self.flag, "w").write("crash-loop: x\n")
        result = safemode.exit_safe_mode(data_dir=self.tmp.name, env={})
        self.assertTrue(result["ok"])
        self.assertTrue(result["flag_removed"])
        self.assertFalse(result["still_active"])
        self.assertIn("next restart", result["message"])
        self.assertFalse(os.path.exists(self.flag))

    def test_exit_with_env_set_stays_active_and_says_why(self):
        open(self.flag, "w").write("x")
        result = safemode.exit_safe_mode(
            data_dir=self.tmp.name, env={"VYUK_SAFE_MODE": "1"})
        self.assertTrue(result["flag_removed"])
        self.assertTrue(result["still_active"])
        self.assertIn("VYUK_SAFE_MODE", result["message"])

    def test_exit_when_not_engaged_is_honest(self):
        result = safemode.exit_safe_mode(data_dir=self.tmp.name, env={})
        self.assertFalse(result["flag_removed"])
        self.assertIn("not engaged", result["message"])

    def test_apply_reports_applied_and_not_applied(self):
        open(self.flag, "w").write("x")
        config = SimpleNamespace(brain_engine="gemini",
                                 local_backend="ollama",
                                 telemetry_enabled=True)
        with mock.patch.dict(os.environ, {}, clear=False):
            result = w10_wiring.apply_safe_mode(
                config, data_dir=self.tmp.name, env={})
        self.assertTrue(result["active"])
        self.assertEqual(config.brain_engine, "local")
        self.assertEqual(config.local_backend, "builtin")
        self.assertFalse(config.telemetry_enabled)
        self.assertIn("telemetry_enabled", result["applied"])
        self.assertIn("minimal_ui", result["not_applied"])


class CrashCounterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "cc.json")

    def tearDown(self):
        self.tmp.cleanup()

    def test_broken_now_refused_and_nothing_written(self):
        counter = CrashCounter(self.path)
        for now in (float("nan"), float("inf"), -5, "x", True):
            with self.assertRaises(ValueError):
                counter.record_crash(now=now)
        self.assertFalse(os.path.exists(self.path))

    def test_threshold_validated(self):
        counter = CrashCounter(self.path)
        for threshold in (0, -1, float("nan"), True, "3"):
            with self.assertRaises(ValueError):
                counter.should_enter_safe_mode(threshold=threshold)

    def test_bool_entry_is_corrupt_fail_closed(self):
        with open(self.path, "w") as fh:
            fh.write("[true]")
        counter = CrashCounter(self.path)
        self.assertTrue(counter.should_enter_safe_mode(now=1000.0))

    def test_stamps_capped(self):
        counter = CrashCounter(self.path)
        for i in range(1005):
            counter.record_crash(now=100000.0 + i)
        with open(self.path) as fh:
            self.assertLessEqual(len(json.load(fh)), 1000)

    def test_engage_reason_single_line_and_log_capped(self):
        log = os.path.join(self.tmp.name, "rl_crash_loop.log")
        with open(log, "wb") as fh:
            fh.write(b"x" * 300000)
        result = engage_safe_mode(self.tmp.name, "a\nFAKE LINE", "y" * 9000)
        self.assertNotIn("\n", result["reason"])
        with open(os.path.join(self.tmp.name, "safe_mode.flag")) as fh:
            self.assertEqual(len(fh.read().strip().splitlines()), 1)
        self.assertLess(os.path.getsize(log), 300000)


class DiagnosticsPrivacyTests(unittest.TestCase):
    def test_secret_shapes_redacted(self):
        secrets = [
            "AIza" + "SyD1234567890abcdefghijklmnopqrstuv",
            "ya29." + "AHES6ZRn1234567890abcdef",
            "sk-ant-" + "api03-1234567890abcdefghij",
            "sk-proj-" + "1234567890abcdefghij",
            "github_pat_" + "11ABCDEFG0aBcDeFgHiJkL",
            "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.signaturepart",
            "4111 1111 1111 1111",
            "+91 98110 12345",
            "fe80::1ff:fe23:4567",
            "\\\\NAS\\share\\file",
            "%USERPROFILE%\\secret.txt",
            "https://hooks.slack.com/services/T000/B000/XXXXYYYYZZZZ",
        ]
        for secret in secrets:
            out = redact_log_text("x " + secret + " y")
            self.assertNotIn(secret, out["redacted"], secret[:12])
        for text in ("password=hunter2secret", "pin: 123456",
                     "Authorization: Bearer abcdefghijklmnop"):
            out = redact_log_text(text)
            self.assertNotIn(text.split()[-1].split("=")[-1],
                             out["redacted"], text[:12])

    def test_section_name_redacted(self):
        preview = diagnostics_preview(json.dumps(
            [{"name": "log a@example.com", "content": "ok"}]))
        self.assertNotIn("a@example.com", preview["sections"][0]["name"])

    def test_diagnostics_report_redacts_and_validator_rejects_raw(self):
        report = fr.build_diagnostics_report(
            doctor_lines=["mail a@b.com path C:\\Users\\phoen"],
            ledger_sentences=["Sent to mum@example.com"])
        self.assertNotIn("a@b.com", report["doctor"][0])
        self.assertNotIn("mum@example.com", report["ledger"][0])
        self.assertTrue(fr.diagnostics_report_is_safe(report))
        raw = dict(report, doctor=["mail a@b.com"])
        self.assertFalse(fr.diagnostics_report_is_safe(raw))


class KillMidWriteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def test_crash_signatures_survive_failed_rewrite(self):
        path = os.path.join(self.tmp.name, "sigs.jsonl")
        self.assertTrue(fr.record_crash_signature(
            "TypeError", "core.x:f:1", path=path))
        with mock.patch("core.store_base.atomic_write",
                        side_effect=OSError("kill")):
            self.assertFalse(fr.record_crash_signature(
                "ValueError", "core.y:g:2", path=path))
        self.assertEqual(len(fr.crash_signatures(path=path)), 1)

    def test_limit_zero_does_not_unbound(self):
        path = os.path.join(self.tmp.name, "sigs.jsonl")
        for i in range(55):
            fr.record_crash_signature(
                "TypeError", "core.x:f:%d" % i, path=path, limit=0)
        self.assertLessEqual(len(fr.crash_signatures(path=path)), 50)

    def test_verify_install_refuses_symlink_escape(self):
        tree = os.path.join(self.tmp.name, "tree")
        os.makedirs(tree)
        outside = os.path.join(self.tmp.name, "outside.py")
        with open(outside, "w") as fh:
            fh.write("x = 1\n")
        os.symlink(outside, os.path.join(tree, "evil.py"))
        digest = hashlib.sha256(b"x = 1\n").hexdigest()
        manifest = os.path.join(self.tmp.name, "install_manifest.json")
        with open(manifest, "w") as fh:
            json.dump({"files": {"evil.py": digest}, "format": 1}, fh)
        result = safemode.verify_install(tree, manifest)
        self.assertFalse(result["ok"])
        self.assertIn("evil.py", result["unreadable"])


if __name__ == "__main__":
    unittest.main()
