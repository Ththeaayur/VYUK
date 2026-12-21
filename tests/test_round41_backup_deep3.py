import io
import json
import os
import pathlib
import sqlite3
import sys
import tempfile
import unittest
import zipfile
from datetime import datetime, timezone
from unittest import mock

_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from core import backup as B
from core import w10_wiring

PASS = "round41-passphrase"


def craft_bundle(path, entries, manifest_extra=None, drop=()):
    manifest = {"format": "vyuk-backup-v2",
                "created_at": "2026-01-01T00:00:00Z",
                "hashes": {k: B._sha256(v) for k, v in entries.items()},
                "settings_keys": ["theme"], "milestone_lines": 0}
    if manifest_extra:
        manifest.update(manifest_extra)
    for key in drop:
        manifest.pop(key, None)
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w") as zf:
        zf.writestr("manifest.json", json.dumps(manifest))
        for key, value in entries.items():
            zf.writestr(key, value)
    with open(path, "wb") as fh:
        fh.write(B.encrypt_backup_blob(inner.getvalue(), PASS))
    return path


def base_entries(extra=None):
    entries = {"settings.json": b'{"theme": "dark"}',
               "milestones.jsonl": b""}
    if extra:
        entries.update(extra)
    return entries


class Round41BackupDeep3Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        w10_wiring._BACKUP_FAILED_ATTEMPTS.clear()

    def data_dir(self, name="data"):
        path = os.path.join(self.root, name)
        os.makedirs(os.path.join(path, "memories"), exist_ok=True)
        return path

    def test_empty_database_sections_refuse_and_keep_live(self):
        bundle = craft_bundle(
            os.path.join(self.root, "b.vyukbak"),
            base_entries({"assistant.db": b"",
                          "disk_index.sqlite3": b""}))
        check = B.verify_bundle(bundle, passphrase=PASS)
        self.assertFalse(check["ok"])
        self.assertTrue(any("not a readable database" in item
                            for item in check["failed"]))
        tgt = self.data_dir("tgt")
        conn = sqlite3.connect(os.path.join(tgt, "assistant.db"))
        conn.execute("create table t (x)")
        conn.execute("insert into t values ('live')")
        conn.commit()
        conn.close()
        report = B.restore_bundle(bundle, tgt, passphrase=PASS)
        self.assertTrue(report["failed"])
        conn = sqlite3.connect(os.path.join(tgt, "assistant.db"))
        self.assertEqual(
            conn.execute("select x from t").fetchone()[0], "live")
        conn.close()

    def test_garbage_coverage_database_is_unreadable_not_emptied(self):
        data = self.data_dir()
        with open(os.path.join(data, "disk_index.sqlite3"), "wb") as fh:
            fh.write(b"garbage-not-sqlite")
        out = os.path.join(self.root, "b.vyukbak")
        report = B.create_backup(data, {}, out, passphrase=PASS)
        self.assertIn("disk_index.sqlite3",
                      report["coverage_unreadable"])
        self.assertNotIn("disk_index.sqlite3",
                         report["coverage_files"])
        self.assertTrue(B.verify_bundle(out, passphrase=PASS)["ok"])

    def test_invalid_jsonl_sections_refuse_before_restore(self):
        bundle = craft_bundle(
            os.path.join(self.root, "b.vyukbak"),
            {"settings.json": b'{"theme": "dark"}',
             "milestones.jsonl": b"\xffbad\n",
             "timeline.jsonl": b"not json\n",
             "always_allow_events.jsonl": b"[1, 2]\n"},
            {"milestone_lines": 1})
        check = B.verify_bundle(bundle, passphrase=PASS)
        self.assertFalse(check["ok"])
        self.assertTrue(any("milestones.jsonl" in item
                            for item in check["failed"]))
        self.assertTrue(any("timeline.jsonl" in item
                            for item in check["failed"]))
        tgt = self.data_dir("tgt")
        report = B.restore_bundle(bundle, tgt, passphrase=PASS)
        self.assertTrue(report["failed"])
        self.assertFalse(os.path.exists(
            os.path.join(tgt, "timeline.jsonl")))

    def test_undated_and_forged_manifest_fields_refuse(self):
        bundle = craft_bundle(
            os.path.join(self.root, "b.vyukbak"), base_entries(),
            {"backup_kind": "x\nforged", "app_version": ["9"]},
            drop=("created_at",))
        check = B.verify_bundle(bundle, passphrase=PASS)
        self.assertFalse(check["ok"])
        joined = " ".join(check["failed"])
        self.assertIn("manifest-undated", joined)
        self.assertIn("manifest-backup_kind-unreadable", joined)
        self.assertIn("manifest-app_version-unreadable", joined)

    def test_create_from_missing_or_file_data_refuses(self):
        out = os.path.join(self.root, "b.vyukbak")
        with self.assertRaises(ValueError):
            B.create_backup(os.path.join(self.root, "nope"), {}, out,
                            passphrase=PASS)
        plain = os.path.join(self.root, "plain")
        with open(plain, "w") as fh:
            fh.write("x")
        with self.assertRaises(ValueError):
            B.create_backup(plain, {}, out, passphrase=PASS)
        data = self.data_dir()
        with self.assertRaises(ValueError):
            B.create_backup(data, {}, os.path.join(plain, "b.vyukbak"),
                            passphrase=PASS)
        self.assertFalse(os.path.exists(out))

    def test_scheduled_incomplete_backup_fails_and_keeps_older(self):
        src = self.data_dir("src")
        with open(os.path.join(src, "memories", "a.md"), "w") as fh:
            fh.write("fact")
        data = self.data_dir()
        os.rmdir(os.path.join(data, "memories"))
        os.symlink(self.root, os.path.join(data, "memories"))
        backups = os.path.join(data, "backups")
        os.makedirs(backups)
        older = os.path.join(backups, "vyuk-backup-old.vyukbak")
        B.create_backup(src, {}, older, passphrase=PASS)
        B.set_backup_passphrase(data, PASS)
        result = w10_wiring.backup_tick(
            datetime.now(timezone.utc), data, {"theme": "dark"})
        self.assertTrue(result["ran"])
        self.assertFalse(result["ok"])
        self.assertIn("incomplete",
                      result["record"]["last_failure"]["error"])
        self.assertEqual(os.listdir(backups),
                         ["vyuk-backup-old.vyukbak"])

    def test_passphrase_change_retries_despite_throttle(self):
        data = self.data_dir()
        B.set_backup_passphrase(data, "first-passphrase")
        with open(os.path.join(data, "routines.json"), "w") as fh:
            fh.write('{"v": 1')
        now = datetime.now(timezone.utc)
        first = w10_wiring.backup_tick(now, data, {})
        self.assertFalse(first["ok"])
        with open(os.path.join(data, "routines.json"), "w") as fh:
            fh.write("{}")
        B.set_backup_passphrase(data, "second-passphrase")
        second = w10_wiring.backup_tick(now, data, {})
        self.assertTrue(second["ran"])
        self.assertTrue(second["ok"])

    def test_snapshot_keep_shapes_refuse_before_copying(self):
        parent = os.path.join(self.root, "snap")
        data = os.path.join(parent, "data")
        os.makedirs(data)
        with open(os.path.join(data, "x"), "w") as fh:
            fh.write("x")
        for bad in ("2", 2.5, True, float("inf")):
            with self.assertRaises(ValueError):
                B.snapshot_data_dir(data, keep=bad)
        self.assertEqual(os.listdir(parent), ["data"])

    def test_snapshot_prune_never_deletes_fresh_for_future_name(self):
        parent = os.path.join(self.root, "snap")
        data = os.path.join(parent, "data")
        os.makedirs(data)
        with open(os.path.join(data, "x"), "w") as fh:
            fh.write("x")
        outside = os.path.join(self.root, "outside")
        os.makedirs(outside)
        with open(os.path.join(outside, "keep"), "w") as fh:
            fh.write("keep")
        os.symlink(outside, os.path.join(
            parent, "data.pre-restore-20200101T000000Z"))
        future = os.path.join(parent, "data.pre-restore-29990101T000000Z")
        os.makedirs(future)
        snap = B.snapshot_data_dir(data, keep=1)
        self.assertTrue(os.path.isdir(snap))
        self.assertTrue(os.path.isfile(os.path.join(outside, "keep")))

    def test_restore_target_shapes_refuse_in_report(self):
        bundle = craft_bundle(
            os.path.join(self.root, "b.vyukbak"),
            base_entries({"memories/a.md": b"hi"}))
        plain = os.path.join(self.root, "plain")
        with open(plain, "w") as fh:
            fh.write("x")
        report = B.restore_bundle(bundle, plain, passphrase=PASS)
        self.assertTrue(report["failed"])
        tgt = os.path.join(self.root, "tgt")
        os.makedirs(tgt)
        with open(os.path.join(tgt, "memories"), "w") as fh:
            fh.write("x")
        store = {"theme": "light"}
        report = B.restore_bundle(bundle, tgt, settings_store=store,
                                  passphrase=PASS)
        self.assertTrue(report["failed"])
        self.assertEqual(store, {"theme": "light"})

    def test_restore_refuses_to_overwrite_the_bundle_itself(self):
        tgt = self.data_dir("tgt")
        bundle = craft_bundle(
            os.path.join(tgt, "routines.json"),
            base_entries({"routines.json": b'{"v": 2}'}))
        with open(bundle, "rb") as fh:
            before = fh.read()
        report = B.restore_bundle(bundle, tgt, passphrase=PASS)
        self.assertTrue(report["failed"])
        with open(bundle, "rb") as fh:
            self.assertEqual(fh.read(), before)

    def test_settings_revert_removes_absent_keys(self):
        class Store:
            def __init__(self):
                self.values = {"theme": "light"}

            def value(self, key):
                return self.values.get(key)

            def setValue(self, key, value):
                self.values[key] = value

            def remove(self, key):
                self.values.pop(key, None)

            def sync(self):
                pass

        bundle = craft_bundle(
            os.path.join(self.root, "b.vyukbak"),
            {"settings.json": b'{"newkey": "v", "theme": "dark"}',
             "milestones.jsonl": b"",
             "memories/x.md": b"new"},
            {"settings_keys": ["newkey", "theme"]})
        tgt = self.data_dir("tgt")
        store = Store()
        original = B.store_base.atomic_write

        def boom(path, blob):
            if str(path).endswith("x.md"):
                raise OSError("disk full")
            return original(path, blob)

        with mock.patch.object(B.store_base, "atomic_write", boom):
            report = B.restore_bundle(bundle, tgt,
                                      settings_store=store,
                                      passphrase=PASS)
        self.assertTrue(report["rolled_back"])
        self.assertEqual(store.values, {"theme": "light"})

    def test_memory_kept_count_includes_uppercase(self):
        bundle = craft_bundle(os.path.join(self.root, "b.vyukbak"),
                              base_entries())
        tgt = self.data_dir("tgt")
        with open(os.path.join(tgt, "memories", "NEW.MD"), "w") as fh:
            fh.write("x")
        report = B.restore_bundle(bundle, tgt, passphrase=PASS)
        self.assertEqual(report["memory_files_kept"], 1)

    def test_loss_check_torn_stores_and_bundle_coverage(self):
        data = self.data_dir()
        with open(os.path.join(data, "memories", "a.md"), "w") as fh:
            fh.write("x")
        for name in ("milestones.jsonl", "playbooks.json",
                     "routines.json", "timeline.jsonl", "watches.json",
                     "senses_timeline.jsonl", "permission_grants.json",
                     "confirm_allowlist.json",
                     "scheduler_reminders.json", "people_graph.json",
                     "profiles.json", "snippets.json"):
            with open(os.path.join(data, name), "w") as fh:
                fh.write("TORN{{{")
        with open(os.path.join(data, "assistant.db"), "wb") as fh:
            fh.write(b"garbage")
        with open(os.path.join(data, "disk_index.sqlite3"), "wb") as fh:
            fh.write(b"garbage")
        backups = os.path.join(data, "backups")
        os.makedirs(backups)
        src = self.data_dir("src")
        B.create_backup(src, {}, os.path.join(backups, "b.vyukbak"),
                        passphrase=PASS)
        B.set_backup_passphrase(data, PASS)
        report = B.loss_check(data)
        self.assertIn("taught routines", report["unreadable"])
        self.assertIn("assistant database", report["unreadable"])
        self.assertIn("taught routines",
                      report["bundle_missing_sections"])
        self.assertNotIn("Nothing is lost", report["sentence"])

    def test_empty_stored_passphrase_reads_unset(self):
        from core.secrets_store import protect_bytes

        data = self.data_dir()
        path = os.path.join(data, B.PASSPHRASE_FILENAME)
        with open(path, "wb") as fh:
            fh.write(protect_bytes(
                b"", key_id="backup-passphrase:"
                + os.path.abspath(data)))
        self.assertIsNone(B.get_backup_passphrase(data))
        self.assertFalse(B.has_backup_passphrase(data))
        self.assertTrue(B.backup_passphrase_unreadable(data))

    def test_schedule_shapes_and_status_wording(self):
        self.assertTrue(B.is_due(None, datetime.now(timezone.utc)))
        with self.assertRaises(ValueError):
            B.is_due(B.default_schedule_record(), "tomorrow")
        data = self.data_dir()
        record = B.default_schedule_record()
        record.update(
            last_run="2026-01-01T00:00:00Z", last_status="failed",
            last_failure={"at": "2026-01-02T00:00:00Z",
                          "error": "disk full"})
        B.save_schedule_record(data, record)
        sentence = B.backup_status_sentence(data)
        self.assertIn("last successful backup ran", sentence)
        self.assertIn("disk full", sentence)

    def test_list_backups_skips_symlinks(self):
        backups = os.path.join(self.root, "backups")
        os.makedirs(backups)
        real = os.path.join(self.root, "real.vyukbak")
        with open(real, "wb") as fh:
            fh.write(b"x" * 5)
        os.symlink(real, os.path.join(backups, "link.vyukbak"))
        self.assertEqual(B.list_backups(backups), [])


if __name__ == "__main__":
    unittest.main()
