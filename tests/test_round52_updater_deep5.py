import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from core import update_voice_tools as voice
from core.health import (updater_apply, updater_check, updater_pending,
                         updater_policy, updater_quiet_check,
                         updater_records, updater_rollback,
                         updater_transport)
from core.health.updater_paths import _flatten_text


class DuplicateStateKeys(unittest.TestCase):
    def test_duplicate_keys_grant_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "update_internal.json").write_text(
                '{"internal": false, "internal": true}',
                encoding="utf-8")
            self.assertFalse(updater_policy.is_internal_install(root))
            (root / "update_cohorts.json").write_text(
                '{"cohorts": [], "cohorts": ["early"]}',
                encoding="utf-8")
            self.assertEqual(updater_policy.opted_in_cohorts(root), [])
            (root / "update_offer.json").write_text(
                '{"version": "0.9.0", "version": "2.0.0"}',
                encoding="utf-8")
            self.assertIsNone(updater_quiet_check.read_offer(root))
            staging = root / "update_staging"
            staging.mkdir()
            (staging / "staged.json").write_text(
                '{"version": "2.0.0", "version": "2.0.0",'
                ' "files": {}}', encoding="utf-8")
            with mock.patch.object(
                    updater_pending, "_marker_path",
                    return_value=staging / "staged.json"):
                self.assertIsNone(updater_pending._read_marker())
            journal = root / "update_apply.json"
            journal.write_text(
                '{"phase": "swapping", "phase": "done",'
                ' "version": "2.0.0"}', encoding="utf-8")
            with mock.patch.object(
                    updater_apply, "_journal_path",
                    return_value=journal):
                self.assertIsNone(updater_apply._read_journal())


class BadVersionRecordIntegrity(unittest.TestCase):
    def test_corrupt_record_fails_closed_and_junk_sha_marks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with mock.patch.object(
                    updater_records, "_data_dir", return_value=root):
                (root / "update_bad_versions.json").write_text(
                    '{"versions": [{"version": "2.0.0"}],'
                    ' "versions": []}', encoding="utf-8")
                self.assertTrue(
                    updater_records.is_version_bad("2.0.0", "a" * 64))
                entry = updater_records.mark_version_bad(
                    "2.0.0", "junk" * 100)
                self.assertIsNone(entry["sha256"])
                self.assertTrue(
                    updater_records.is_version_bad("2.0.0", "a" * 64))
                with mock.patch.object(
                        updater_records, "_write_json",
                        return_value=False):
                    self.assertFalse(
                        updater_records.clear_bad_version("2.0.0"))
                self.assertTrue(
                    updater_records.clear_bad_version("2.0.0"))
                self.assertFalse(
                    updater_records.is_version_bad("2.0.0"))

    def test_last_rollback_versions_canonical(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with mock.patch.object(
                    updater_records, "_data_dir", return_value=root):
                updater_records.record_rollback(
                    "revoked", from_version="2.0.0\u202e" + "x" * 500,
                    to_version="01.0.0")
                got = updater_records.last_rollback()
                self.assertIsNone(got["from_version"])
                self.assertEqual(got["to_version"], "1.0.0")
                self.assertNotIn("\u202e", got["sentence"])


class RollbackBackupConfinement(unittest.TestCase):
    def _run(self, root, journal):
        live = root / "live"
        data = root / "data"
        with mock.patch.object(
                updater_apply, "_package_root", return_value=live), \
                mock.patch.object(
                    updater_apply, "_data_dir", return_value=data), \
                mock.patch.object(updater_apply, "_clear_staging"), \
                mock.patch.object(updater_apply, "_remove_journal"), \
                mock.patch.object(
                    updater_apply, "write_startup_notice"), \
                mock.patch.object(updater_apply, "record_rollback"):
            return updater_apply._perform_rollback(journal)

    def test_symlink_and_whole_root_backup_refused_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "live" / "core").mkdir(parents=True)
            (root / "live" / "core" / "version.py").write_text(
                'VERSION = "1.0.0"\n', encoding="utf-8")
            victim = root / "data" / "victim"
            (victim / "core").mkdir(parents=True)
            (victim / "core" / "version.py").write_text(
                'VERSION = "0.9.0"\n', encoding="utf-8")
            (victim / "keep.txt").write_text("keep", encoding="utf-8")
            (root / "data" / "update_backup").mkdir()
            os.symlink(victim, root / "data" / "update_backup" / "0.9.0")
            got = self._run(root, {
                "version": "0.9.0", "from_version": "1.0.0",
                "backup_dir": "update_backup/0.9.0", "inventory": []})
            self.assertEqual(got["state"], "error", got)
            self.assertTrue((victim / "keep.txt").exists())
            got = self._run(root, {
                "version": "0.9.0", "from_version": "1.0.0",
                "backup_dir": "update_backup", "inventory": []})
            self.assertEqual(got["state"], "error", got)
            self.assertTrue((root / "data" / "update_backup").exists())

    def test_rollback_to_newer_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "live" / "core").mkdir(parents=True)
            (root / "live" / "core" / "version.py").write_text(
                'VERSION = "1.0.0"\n', encoding="utf-8")
            backup = root / "data" / "update_backup" / "3.0.0" / "core"
            backup.mkdir(parents=True)
            (backup / "version.py").write_text(
                'VERSION = "3.0.0"\n', encoding="utf-8")
            got = self._run(root, {
                "version": "3.0.0", "from_version": "1.0.0",
                "backup_dir": "update_backup/3.0.0", "inventory": []})
            self.assertEqual(got["state"], "error", got)
            self.assertIn(
                'VERSION = "1.0.0"',
                (root / "live" / "core" / "version.py").read_text(
                    encoding="utf-8"))
            self.assertTrue(backup.parent.exists())


class RecoverTruth(unittest.TestCase):
    def _recover(self, root, journal):
        with mock.patch.object(
                updater_apply, "_package_root",
                return_value=root / "live"), \
                mock.patch.object(
                    updater_apply, "_data_dir",
                    return_value=root / "data"), \
                mock.patch.object(updater_apply, "_clear_staging"), \
                mock.patch.object(updater_apply, "_remove_journal"), \
                mock.patch.object(
                    updater_apply, "write_startup_notice"), \
                mock.patch.object(updater_apply, "record_rollback"):
            return updater_apply._recover_interrupted(journal)

    def test_empty_backup_never_claims_rolled_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "live" / "core").mkdir(parents=True)
            (root / "live" / "core" / "version.py").write_text(
                'VERSION = "2.0.0"\n', encoding="utf-8")
            (root / "live" / "keep.py").write_text(
                "new", encoding="utf-8")
            (root / "data" / "update_backup" / "1.0.0").mkdir(
                parents=True)
            got = self._recover(root, {
                "phase": "swapping", "version": "2.0.0",
                "from_version": "1.0.0",
                "backup_dir": "update_backup/1.0.0",
                "inventory": ["core/version.py", "keep.py"]})
            self.assertEqual(got["state"], "error", got)
            self.assertTrue((root / "live" / "keep.py").exists())
            self.assertTrue(
                (root / "live" / "core" / "version.py").exists())

    def test_done_journal_must_match_live_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "live" / "core").mkdir(parents=True)
            (root / "live" / "core" / "version.py").write_text(
                'VERSION = "1.0.0"\n', encoding="utf-8")
            got = self._recover(root, {
                "phase": "done", "version": "2.0.0",
                "from_version": "1.0.0"})
            self.assertEqual(got["state"], "error", got)


class RollbackInventoryIdentity(unittest.TestCase):
    def test_mismatched_applied_record_degrades(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            backup = root / "update_backup" / "0.9.0" / "core"
            backup.mkdir(parents=True)
            (backup / "version.py").write_text(
                'VERSION = "0.9.0"\n', encoding="utf-8")
            (root / "update_applied.json").write_text(json.dumps({
                "from": "0.5.0", "to": "0.6.0",
                "inventory": ["userfile.py", "../evil.py"]}),
                encoding="utf-8")
            captured = {}
            with mock.patch.object(
                    updater_rollback, "_data_dir", return_value=root), \
                    mock.patch.object(
                        updater_rollback, "_frozen_windows",
                        return_value=False), \
                    mock.patch.object(
                        updater_rollback, "_journal_path",
                        return_value=root / "update_apply.json"), \
                    mock.patch.object(
                        updater_rollback, "_read_marker",
                        return_value=None), \
                    mock.patch.object(
                        updater_rollback, "_write_journal",
                        lambda journal: captured.update(journal)):
                got = updater_rollback._rollback_to_previous_impl()
            self.assertEqual(got["state"], "rollback_pending", got)
            self.assertEqual(captured["inventory"], [])
            self.assertIn("file list is unavailable", got["detail"])


class OfferAndCacheTruth(unittest.TestCase):
    def test_offer_min_and_bad_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "update_offer.json").write_text(json.dumps({
                "version": "2.0.0", "applies": True,
                "min_version": "2.0.0", "sha256": "a" * 64}),
                encoding="utf-8")
            self.assertIsNone(updater_quiet_check.read_offer(root))
            (root / "update_offer.json").write_text(json.dumps({
                "version": "2.0.0", "applies": True,
                "min_version": "1.5.0", "sha256": "a" * 64}),
                encoding="utf-8")
            offer = updater_quiet_check.read_offer(root)
            self.assertFalse(offer["applies"], offer)
            (root / "update_bad_versions.json").write_text(json.dumps({
                "versions": [{"version": "2.0.0",
                              "sha256": "a" * 64}]}),
                encoding="utf-8")
            self.assertIsNone(updater_quiet_check.read_offer(root))
            (root / "update_offer.json").write_text(json.dumps({
                "version": "2.0.0", "applies": True,
                "sha256": "b" * 64}), encoding="utf-8")
            self.assertIsNotNone(updater_quiet_check.read_offer(root))

    def test_cached_downgrade_available_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "update_last_check.json").write_text(json.dumps({
                "checked_at": "2026-12-21T00:00:00+00:00",
                "manual_at": "2026-12-21T00:00:30+00:00",
                "state": "available",
                "result": {
                    "state": "available", "version": "0.9.0",
                    "current_version": "1.0.0",
                    "url": "https://example.com/u.zip",
                    "sha256": "a" * 64, "applies": True}}),
                encoding="utf-8")
            got = updater_quiet_check.manual_check(
                now=datetime(2026, 12, 21, 0, 0, 40,
                             tzinfo=timezone.utc),
                data_dir=root,
                check_fn=lambda: {"state": "up_to_date"})
            self.assertEqual(got["state"], "error", got)
            self.assertTrue(got["cached"], got)

    def test_ensure_job_engine_failure_is_result(self):
        class Engine:
            def register_handler(self, *args):
                pass

            def list_jobs(self):
                raise RuntimeError("boom\u202e" + "x" * 500)

        got = updater_quiet_check.ensure_quiet_check_job(
            job_scheduler=Engine())
        self.assertFalse(got["ok"], got)
        self.assertNotIn("\u202e", got["reason"])
        self.assertLessEqual(len(got["reason"]), 340)


class PendingInventoryTruth(unittest.TestCase):
    def test_junk_inventory_and_symlink_tree_are_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            staging = root / "update_staging"
            (staging / "2.0.0").mkdir(parents=True)
            marker = staging / "staged.json"
            for files in ({"../evil.py": "a" * 64},
                          {".env": "a" * 64},
                          {"core/version.py": "junk"},
                          {"core/version.py": "a" * 64,
                           "Core/Version.py": "b" * 64}):
                marker.write_text(json.dumps({
                    "version": "2.0.0", "files": files}),
                    encoding="utf-8")
                with mock.patch.object(
                        updater_pending, "_marker_path",
                        return_value=marker), \
                        mock.patch.object(
                            updater_pending, "_staging_dir",
                            return_value=staging), \
                        mock.patch.object(
                            updater_pending, "_frozen_windows",
                            return_value=False):
                    self.assertIsNone(
                        updater_pending.pending_update(), files)
            marker.write_text(json.dumps({
                "version": "02.0.0",
                "files": {"core/version.py": "a" * 64}}),
                encoding="utf-8")
            (staging / "02.0.0").mkdir()
            with mock.patch.object(
                    updater_pending, "_marker_path",
                    return_value=marker), \
                    mock.patch.object(
                        updater_pending, "_staging_dir",
                        return_value=staging), \
                    mock.patch.object(
                        updater_pending, "_frozen_windows",
                        return_value=False):
                got = updater_pending.pending_update()
            self.assertEqual(got["version"], "2.0.0", got)


class RolloutBucketAndEcho(unittest.TestCase):
    def test_bucket_varies_by_version_monotonic_by_pct(self):
        ids = [f"install-{i}" for i in range(200)]
        sets = []
        for version in ("2.0.0", "3.0.0", "4.0.0"):
            sets.append({i for i in ids
                         if updater_policy.rollout_eligible(
                             {"version": version, "rollout_pct": 50},
                             i, [])["eligible"]})
        self.assertFalse(sets[0] == sets[1] == sets[2])
        for pct in (25, 50, 75):
            got = {i for i in ids
                   if updater_policy.rollout_eligible(
                       {"version": "2.0.0", "rollout_pct": pct},
                       i, [])["eligible"]}
            if pct == 25:
                low = got
            elif pct == 50:
                self.assertTrue(low <= got)
                mid = got
            else:
                self.assertTrue(mid <= got)

    def test_reason_echo_clean_and_install_id_case(self):
        got = updater_policy.rollout_eligible(
            {"version": "2.0.0\u202e" + "x" * 400, "revoked": True},
            "abc", [])
        self.assertNotIn("\u202e", got["reason"])
        self.assertLessEqual(len(got["reason"]), 120)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "update_install_id").write_text(
                "ABCDEF0123", encoding="utf-8")
            self.assertEqual(
                updater_policy.install_id(root), "abcdef0123")
            self.assertEqual(
                sorted(p.name for p in root.iterdir()),
                ["update_install_id"])


class VoiceAndTextTruth(unittest.TestCase):
    def test_voice_shapes_bounded(self):
        line = voice.check_for_updates({
            "state": "available",
            "version": "2.0.0\u202e" + "x" * 300,
            "manual_install": "false", "current_version": "1.0.0",
            "notes": "hi\x85there"})
        self.assertNotIn("\u202e", line)
        self.assertNotIn("\x85", line)
        self.assertNotIn("cannot update itself", line)
        self.assertLess(len(line), 200)
        self.assertEqual(voice._human_bytes(10 ** 400), "unknown")
        self.assertEqual(voice._human_bytes(float("inf")), "unknown")

    def test_progress_pct_capped(self):
        from core.health import updater
        with mock.patch.object(
                updater, "download_progress",
                return_value={"state": "downloading",
                              "version": "2.0.0", "downloaded": 500,
                              "total": 100}):
            line = voice.check_update_download_progress()
        self.assertIn("(100%)", line)
        self.assertNotIn("500%", line)

    def test_flatten_c1_and_transport_hidden(self):
        self.assertEqual(_flatten_text("a\x85\x9bb"), "a  b")
        self.assertIsNotNone(updater_transport._transport_error(
            "https://example.com/feed\u202e.json"))
        self.assertIsNotNone(updater_transport._transport_error(
            "https://example.com/feed\x85.json"))


class CheckMinVersion(unittest.TestCase):
    def test_min_equal_to_update_is_broken_feed(self):
        class Resp:
            status = 200
            headers = {}

            def __init__(self, body):
                self._body = io.BytesIO(body)

            def read(self, n=-1):
                return self._body.read(n)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        class Opener:
            def open(self, request, timeout=None):
                return Resp(json.dumps({
                    "version": "2.0.0", "rollout_pct": 100,
                    "url": "https://example.com/u.zip",
                    "sha256": "a" * 64,
                    "min_version": "2.0.0"}).encode())

        with mock.patch.object(
                updater_check, "_policy_refusal", return_value=None), \
                mock.patch.object(
                    updater_check, "_opener_for",
                    return_value=Opener()), \
                mock.patch.object(
                    updater_check, "_verify_feed_signature",
                    return_value=None), \
                mock.patch.object(
                    updater_policy, "install_id",
                    return_value="abc123"), \
                mock.patch.object(
                    updater_policy, "opted_in_cohorts",
                    return_value=[]), \
                mock.patch.object(
                    updater_policy, "is_internal_install",
                    return_value=False):
            got = updater_check.check("https://example.com/feed.json")
        self.assertEqual(got["state"], "error", got)
        self.assertIn("min_version", got["message"])


if __name__ == "__main__":
    unittest.main()
