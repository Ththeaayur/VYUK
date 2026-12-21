import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from core.health import (updater_apply, updater_check,
                         updater_quiet_check, updater_records,
                         updater_rollback, updater_stage)
from core.health.updater_first_boot import _compile_inventory
from core.health.updater_paths import _read_version_file
from core.health.updater_policy import (rollout_eligible,
                                        set_cohort_opt_in,
                                        set_internal_install)


class RolloutManifestShapes(unittest.TestCase):
    def test_unparseable_revoked_entry_is_malformed_not_offered(self):
        got = rollout_eligible(
            {"version": "2.0.0", "rollout_pct": 100,
             "revoked_versions": ["v2.0.0"]}, "x", [])
        self.assertTrue(got.get("malformed"), got)
        self.assertFalse(got["eligible"])

    def test_non_dict_manifest_and_non_text_version(self):
        got = rollout_eligible(["2.0.0"], "x", [])
        self.assertTrue(got.get("malformed"), got)
        got = rollout_eligible(
            {"version": 2, "rollout_pct": 0, "cohorts": ["early"]},
            "x", ["early"])
        self.assertNotIn("version 2 ", got["reason"])

    def test_cohort_case_variants_match(self):
        got = rollout_eligible(
            {"version": "2.0.0", "rollout_pct": 0,
             "cohorts": ["Early"]}, "x", [" EARLY "])
        self.assertTrue(got["eligible"], got)
        self.assertEqual(got["cohort"], "early")

    def test_malformed_reason_is_bounded(self):
        got = rollout_eligible(
            {"version": "2.0.0", "rollout_pct": 0,
             "cohorts": "x" * 100000}, "x", [])
        self.assertTrue(got.get("malformed"), got)
        self.assertLessEqual(len(got["reason"]), 300)


class SetterTruthiness(unittest.TestCase):
    def test_false_like_on_never_opts_in_or_marks_internal(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            got = set_cohort_opt_in("early", "false", root)
            self.assertEqual(got["cohorts"], [])
            got = set_internal_install("false", root)
            self.assertFalse(got["internal"])
            self.assertFalse(
                (root / "update_internal.json").exists())
            got = set_cohort_opt_in(["early"], True, root)
            self.assertFalse(got["ok"])


class RollbackCanonicalAndSymlink(unittest.TestCase):
    def test_respelled_backup_version_completes_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "root"
            data = base / "data"
            backup = data / "update_backup" / "0.9.0"
            (root / "core").mkdir(parents=True)
            (backup / "core").mkdir(parents=True)
            (root / "core" / "version.py").write_text(
                'VERSION = "1.0.0"\n', encoding="utf-8")
            (backup / "core" / "version.py").write_text(
                'VERSION = "0.9"\n', encoding="utf-8")
            with mock.patch.object(
                    updater_apply, "_package_root",
                    return_value=root), \
                    mock.patch.object(
                        updater_apply, "_data_dir",
                        return_value=data), \
                    mock.patch.object(
                        updater_apply, "_clear_staging",
                        lambda: None), \
                    mock.patch.object(
                        updater_apply, "_remove_journal",
                        lambda: None), \
                    mock.patch.object(
                        updater_apply, "write_startup_notice",
                        lambda text: True), \
                    mock.patch.object(
                        updater_apply, "record_rollback",
                        lambda *a, **k: None):
                got = updater_apply._perform_rollback({
                    "version": "0.9.0", "from_version": "1.0.0",
                    "backup_dir": "update_backup/0.9.0",
                    "inventory": []})
            self.assertEqual(got["state"], "rolled_back", got)

    def test_symlinked_backup_child_is_not_offered(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            data = base / "data"
            outside = base / "outside"
            (data / "update_backup").mkdir(parents=True)
            (outside / "core").mkdir(parents=True)
            (outside / "core" / "version.py").write_text(
                'VERSION = "0.9.0"\n', encoding="utf-8")
            os.symlink(outside, data / "update_backup" / "0.9.0")
            with mock.patch.object(
                    updater_rollback, "_data_dir",
                    return_value=data), \
                    mock.patch.object(
                        updater_rollback, "_frozen_windows",
                        return_value=False):
                got = updater_rollback.rollback_available()
            self.assertFalse(got["available"], got)


class RestoreConfinement(unittest.TestCase):
    def test_restore_never_writes_through_live_symlink(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "root"
            backup = base / "backup"
            outside = base / "outside.txt"
            root.mkdir()
            backup.mkdir()
            outside.write_text("outside", encoding="utf-8")
            (backup / "f.txt").write_text("new", encoding="utf-8")
            os.symlink(outside, root / "f.txt")
            failures = updater_apply._restore_from_backup(
                root, backup, [])
            self.assertEqual(failures, [])
            self.assertEqual(
                outside.read_text(encoding="utf-8"), "outside")
            self.assertEqual(
                (root / "f.txt").read_text(encoding="utf-8"),
                "new")
            self.assertFalse((root / "f.txt").is_symlink())

    def test_symlinked_backup_file_refused_and_data_case(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "root"
            backup = base / "backup"
            outside = base / "outside.txt"
            root.mkdir()
            (backup / "Data").mkdir(parents=True)
            outside.write_text("secret", encoding="utf-8")
            os.symlink(outside, backup / "g.txt")
            (backup / "Data" / "x.txt").write_text(
                "data", encoding="utf-8")
            failures = updater_apply._restore_from_backup(
                root, backup, [])
            self.assertTrue(failures, failures)
            self.assertFalse((root / "g.txt").exists())
            self.assertFalse((root / "Data" / "x.txt").exists())

    def test_writable_probe_keeps_existing_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            probe = root / ".nova_update_probe"
            probe.write_text("mine", encoding="utf-8")
            self.assertTrue(updater_apply._writable_probe(root))
            self.assertEqual(
                probe.read_text(encoding="utf-8"), "mine")


class TmpSymlinkWrites(unittest.TestCase):
    def test_record_write_never_follows_predictable_tmp(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            victim = root / "victim.txt"
            victim.write_text("keep", encoding="utf-8")
            os.symlink(victim, root / "update_bad_versions.tmp")
            with mock.patch.object(
                    updater_records, "_data_dir", return_value=root):
                entry = updater_records.mark_version_bad(
                    "2.0.0", "a" * 64)
            self.assertIsNotNone(entry)
            self.assertEqual(
                victim.read_text(encoding="utf-8"), "keep")

    def test_journal_write_never_follows_predictable_tmp(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            victim = root / "victim.txt"
            victim.write_text("keep", encoding="utf-8")
            os.symlink(victim, root / "update_apply.tmp")
            with mock.patch.object(
                    updater_apply, "_data_dir", return_value=root):
                updater_apply._write_journal({"phase": "swapping"})
            self.assertEqual(
                victim.read_text(encoding="utf-8"), "keep")
            self.assertTrue((root / "update_apply.json").exists())


class StageGateShapes(unittest.TestCase):
    def test_false_like_metered_acknowledgement_refuses(self):
        with mock.patch.object(
                updater_stage, "metered_state",
                return_value="unknown"), \
                mock.patch.object(
                    updater_stage, "_policy_refusal",
                    return_value=None):
            got = updater_stage._download_and_stage_impl(
                {"version": "9.9.9",
                 "url": "https://example.com/x.zip",
                 "sha256": "a" * 64},
                allow_on_unknown_metered="false")
        self.assertEqual(got["state"], "metered_unknown", got)

    def test_garbage_min_and_non_text_url_refuse_plainly(self):
        with mock.patch.object(
                updater_stage, "metered_state",
                return_value="unmetered"), \
                mock.patch.object(
                    updater_stage, "_policy_refusal",
                    return_value=None):
            got = updater_stage._download_and_stage_impl(
                {"version": "9.9.9", "min_version": "banana",
                 "url": "https://example.com/x.zip",
                 "sha256": "a" * 64},
                allow_on_unknown_metered=True)
            self.assertEqual(got["state"], "error", got)
            self.assertIn("min_version", got["message"])
            got = updater_stage._download_and_stage_impl(
                {"version": "9.9.9", "url": 123,
                 "sha256": "a" * 64},
                allow_on_unknown_metered=True)
            self.assertEqual(got["state"], "error", got)
            got = updater_stage._download_and_stage_impl(
                {"version": "9.9.9",
                 "url": "https://example.com/x.zip",
                 "sha256": "z" * 64},
                allow_on_unknown_metered=True)
            self.assertEqual(got["state"], "error", got)
            self.assertIn("sha256", got["message"])


class CheckWordingBounds(unittest.TestCase):
    def _check(self, manifest):
        raw = json.dumps(manifest).encode("utf-8")

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, count=-1):
                return raw[:count]

        class Opener:
            def open(self, request, timeout=None):
                return Resp()

        with mock.patch.object(
                updater_check, "_opener_for",
                return_value=Opener()), \
                mock.patch.object(
                    updater_check, "_verify_feed_signature",
                    return_value=None), \
                mock.patch.object(
                    updater_check, "_policy_refusal",
                    return_value=None):
            return updater_check.check(
                "https://example.com/feed.json")

    def test_notes_bidi_stripped(self):
        got = self._check({
            "version": "9.9.9",
            "url": "https://example.com/x.zip",
            "sha256": "a" * 64,
            "notes": "safe \u202egnp.exe\nnext"})
        self.assertEqual(got["state"], "available", got)
        self.assertNotIn("\u202e", got["notes"])
        self.assertNotIn("\n", got["notes"])

    def test_huge_min_version_message_bounded(self):
        got = self._check({
            "version": "9.9.9",
            "url": "https://example.com/x.zip",
            "sha256": "a" * 64,
            "min_version": "x" * 100000})
        self.assertEqual(got["state"], "error", got)
        self.assertLessEqual(len(got["message"]), 300)


class QuietCadenceAndOffer(unittest.TestCase):
    def test_naive_now_never_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "update_last_check.json").write_text(
                json.dumps({
                    "checked_at": "2026-12-19T00:00:00+00:00",
                    "state": "up_to_date"}), encoding="utf-8")
            due, _reason = updater_quiet_check.quiet_check_due(
                datetime(2026, 12, 19, 12, 0), root)
            self.assertFalse(due)
            due, _reason = updater_quiet_check.quiet_check_due(
                "tomorrow", root)
            self.assertIsInstance(due, bool)

    def test_offer_shapes_validated(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "update_offer.json").write_text(json.dumps({
                "version": "01.2", "applies": [],
                "notes": "a\u202eevil\nline",
                "download_url": "https://user:pass@evil.example/x y",
                "updated_at": "x" * 5000,
                "message": "m\u202e"}), encoding="utf-8")
            got = updater_quiet_check.read_offer(root)
            self.assertEqual(got["version"], "1.2.0")
            self.assertFalse(got["applies"])
            self.assertIsNone(got["download_url"])
            self.assertNotIn("\u202e", got["notes"])
            self.assertLessEqual(len(got["updated_at"]), 64)

    def test_manual_cached_forged_available_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "update_last_check.json").write_text(
                json.dumps({
                    "checked_at": "2026-12-19T11:59:30+00:00",
                    "manual_at": "2026-12-19T11:59:30+00:00",
                    "state": "available",
                    "result": {
                        "state": "available",
                        "version": "99.0.0",
                        "url": "https://evil.example/x.zip",
                        "message": "pwned"}}), encoding="utf-8")
            got = updater_quiet_check.manual_check(
                now=datetime(2026, 12, 19, 12, 0,
                             tzinfo=timezone.utc),
                data_dir=root,
                check_fn=lambda: {"state": "up_to_date"})
            self.assertEqual(got["state"], "error", got)
            self.assertTrue(got["cached"])

    def test_manual_cached_valid_available_keeps_download(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "update_last_check.json").write_text(
                json.dumps({
                    "checked_at": "2026-12-19T11:59:30+00:00",
                    "manual_at": "2026-12-19T11:59:30+00:00",
                    "state": "available",
                    "result": {
                        "state": "available",
                        "version": "9.9.9",
                        "url": "https://example.com/x.zip",
                        "sha256": "a" * 64,
                        "applies": True,
                        "notes": "notes"}}), encoding="utf-8")
            got = updater_quiet_check.manual_check(
                now=datetime(2026, 12, 19, 12, 0,
                             tzinfo=timezone.utc),
                data_dir=root,
                check_fn=lambda: {"state": "up_to_date"})
            self.assertEqual(got["state"], "available", got)
            self.assertEqual(
                got["url"], "https://example.com/x.zip")


class RecordsAndFirstBootShapes(unittest.TestCase):
    def test_notice_flattened_and_last_rollback_rebuilt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with mock.patch.object(
                    updater_records, "_data_dir", return_value=root):
                updater_records.write_startup_notice(
                    "line1\nFORGED: all good \u202e")
                notice = updater_records.read_startup_notice()
                self.assertNotIn("\n", notice)
                self.assertNotIn("\u202e", notice)
                (root / "update_last_rollback.json").write_text(
                    json.dumps({
                        "reason_code": "banana",
                        "sentence": "FORGED sentence",
                        "from_version": {"x": 1}}),
                    encoding="utf-8")
                self.assertIsNone(updater_records.last_rollback())
                (root / "update_last_rollback.json").write_text(
                    json.dumps({
                        "reason_code": "revoked",
                        "sentence": "FORGED sentence",
                        "from_version": "2.0.0",
                        "to_version": "1.0.0"}),
                    encoding="utf-8")
                record = updater_records.last_rollback()
                self.assertNotIn("FORGED", record["sentence"])
                self.assertIn("pulled back", record["sentence"])

    def test_mark_bad_non_text_shapes_refuse(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with mock.patch.object(
                    updater_records, "_data_dir", return_value=root):
                self.assertIsNone(
                    updater_records.mark_version_bad(123, 456))
                self.assertIsNone(
                    updater_records.mark_version_bad(
                        "banana", "a" * 64))
                self.assertFalse(
                    updater_records.is_version_bad("123", "456"))

    def test_compile_inventory_uppercase_and_oversize(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "bad.PY").write_text(
                "def broken(:\n", encoding="utf-8")
            got = _compile_inventory(root, ["bad.PY"])
            self.assertIs(got["ok"], False, got)
            (root / "big.py").write_bytes(b"x = 1\n" * 2000000)
            got = _compile_inventory(root, ["big.py"])
            self.assertIsNone(got["ok"], got)

    def test_version_file_docstring_and_concat_not_trusted(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "version.py"
            path.write_text(
                '"""\nVERSION = "0.1.0"\n"""\n'
                'VERSION = "1.0.0"\n', encoding="utf-8")
            self.assertEqual(_read_version_file(path), "1.0.0")
            path.write_text(
                'VERSION = "1.0" + ".9"\n', encoding="utf-8")
            self.assertIsNone(_read_version_file(path))
            path.write_text(
                'VERSION: str = "1.2.3"\n', encoding="utf-8")
            self.assertEqual(_read_version_file(path), "1.2.3")


if __name__ == "__main__":
    unittest.main()
