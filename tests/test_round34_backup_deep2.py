import io
import json
import os
import pathlib
import sqlite3
import sys
import tempfile
import time
import unicodedata
import unittest
import zipfile
from datetime import datetime, timezone
from unittest import mock

_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from core import backup as B
from core import w10_wiring

PASS = "round34-passphrase"


def craft_bundle(path, entries):
    manifest = {"format": "vyuk-backup-v2",
                "created_at": "2026-01-01T00:00:00Z",
                "hashes": {k: B._sha256(v) for k, v in entries.items()},
                "settings_keys": ["theme"], "milestone_lines": 0}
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


class Round34BackupDeep2Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        w10_wiring._BACKUP_FAILED_ATTEMPTS.clear()

    def data_dir(self, name="data"):
        path = os.path.join(self.root, name)
        os.makedirs(os.path.join(path, "memories"), exist_ok=True)
        return path

    def test_case_colliding_memories_refuse_before_writing(self):
        data = self.data_dir()
        for name in ("Note.md", "note.md"):
            with open(os.path.join(data, "memories", name), "w") as fh:
                fh.write("x")
        out = os.path.join(self.root, "b.vyukbak")
        report = B.create_backup(data, {"theme": "dark"}, out,
                                 passphrase=PASS)
        self.assertEqual(report["memory_files"], 0)
        self.assertEqual(len(report["memories_unreadable"]), 2)
        self.assertTrue(all(
            "collides" in item
            for item in report["memories_unreadable"]))
        self.assertTrue(B.verify_bundle(out, passphrase=PASS)["ok"])

    def test_create_shapes_refuse_plainly(self):
        data = self.data_dir()
        out = os.path.join(self.root, "b.vyukbak")
        with self.assertRaises(ValueError):
            B.create_backup(data, {"theme": "dark"}, out,
                            passphrase=PASS, backup_kind=123)
        with self.assertRaises(ValueError):
            B.create_backup(data, {"theme": "dark"}, out,
                            passphrase=PASS,
                            backup_kind="manual\nforged")
        with self.assertRaises(ValueError) as caught:
            B.create_backup(data, {"theme": "dark"}, self.root,
                            passphrase=PASS)
        self.assertIn("is a folder", str(caught.exception))
        self.assertFalse(os.path.exists(out))

    def test_unknown_hashed_entries_are_extra_not_restored(self):
        bundle = craft_bundle(
            os.path.join(self.root, "b.vyukbak"),
            base_entries({"evil.exe": b"MZ",
                          "memories/evil.exe": b"MZ",
                          "Memories/x.md": b"x",
                          "memories/ok.md": b"hi"}))
        check = B.verify_bundle(bundle, passphrase=PASS)
        self.assertTrue(check["ok"], check)
        self.assertEqual(
            sorted(check["extra"]),
            ["Memories/x.md", "evil.exe", "memories/evil.exe"])
        tgt = self.data_dir("tgt")
        report = B.restore_bundle(bundle, tgt, passphrase=PASS)
        self.assertEqual(report["failed"], [])
        self.assertEqual(sorted(report["extra"]),
                         sorted(check["extra"]))
        self.assertFalse(os.path.exists(
            os.path.join(tgt, "memories", "evil.exe")))
        self.assertFalse(os.path.exists(os.path.join(tgt, "evil.exe")))
        with open(os.path.join(tgt, "memories", "ok.md")) as fh:
            self.assertEqual(fh.read(), "hi")

    def test_passphrase_shapes_and_unicode_normalization(self):
        data = self.data_dir()
        for bad in (12345, b"pw", ["pw"]):
            with self.assertRaises(ValueError):
                B.set_backup_passphrase(data, bad)
        nfc = unicodedata.normalize("NFC", "caf\u00e9-passphrase")
        nfd = unicodedata.normalize("NFD", "caf\u00e9-passphrase")
        blob = B.encrypt_backup_blob(b"hello", nfc)
        self.assertEqual(B.decrypt_backup_blob(blob, nfd), b"hello")
        legacy = B.encrypt_backup_blob(b"hello", nfd)
        self.assertEqual(B.decrypt_backup_blob(legacy, nfc), b"hello")
        B.set_backup_passphrase(data, nfd)
        self.assertEqual(B.get_backup_passphrase(data), nfc)

    def test_passphrase_clear_failure_and_permissions(self):
        data = self.data_dir()
        os.makedirs(os.path.join(data, B.PASSPHRASE_FILENAME))
        with self.assertRaises(ValueError):
            B.set_backup_passphrase(data, "")
        data2 = self.data_dir("data2")
        path = B.set_backup_passphrase(data2, PASS)
        os.chmod(path, 0o644)
        B.set_backup_passphrase(data2, PASS + "-2")
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        B.set_backup_passphrase(data2, "")
        self.assertFalse(os.path.exists(path))
        self.assertIsNone(B.get_backup_passphrase(data2))

    def test_restore_rollback_restores_sidecars_and_symlink(self):
        src_db = os.path.join(self.root, "src.db")
        conn = sqlite3.connect(src_db)
        conn.execute("create table t (x)")
        conn.execute("insert into t values ('new')")
        conn.commit()
        conn.close()
        with open(src_db, "rb") as fh:
            db_blob = fh.read()
        bundle = craft_bundle(
            os.path.join(self.root, "b.vyukbak"),
            base_entries({"assistant.db": db_blob,
                          "memories/x.md": b"new",
                          "routines.json": b"{}"}))
        tgt = self.data_dir("tgt")
        conn = sqlite3.connect(os.path.join(tgt, "assistant.db"))
        conn.execute("create table t (x)")
        conn.execute("insert into t values ('old')")
        conn.commit()
        conn.close()
        with open(os.path.join(tgt, "assistant.db-wal"), "wb") as fh:
            fh.write(b"WALDATA")
        real = os.path.join(self.root, "real.md")
        with open(real, "w") as fh:
            fh.write("real")
        os.symlink(real, os.path.join(tgt, "memories", "x.md"))
        original = B.store_base.atomic_write

        def boom(path, blob):
            if str(path).endswith("routines.json"):
                raise OSError("disk full")
            return original(path, blob)

        with mock.patch.object(B.store_base, "atomic_write", boom):
            report = B.restore_bundle(bundle, tgt, passphrase=PASS)
        self.assertTrue(report["rolled_back"], report)
        with open(os.path.join(tgt, "assistant.db-wal"), "rb") as fh:
            self.assertEqual(fh.read(), b"WALDATA")
        link = os.path.join(tgt, "memories", "x.md")
        self.assertTrue(os.path.islink(link))
        self.assertEqual(os.readlink(link), real)
        self.assertEqual(report["symlinks_replaced"], [])

    def test_restore_success_names_replaced_symlink(self):
        bundle = craft_bundle(
            os.path.join(self.root, "b.vyukbak"),
            base_entries({"memories/x.md": b"new"}))
        tgt = self.data_dir("tgt")
        os.symlink(os.path.join(self.root, "gone.md"),
                   os.path.join(tgt, "memories", "x.md"))
        report = B.restore_bundle(bundle, tgt, passphrase=PASS)
        self.assertEqual(report["failed"], [])
        self.assertEqual(report["symlinks_replaced"],
                         ["memories/x.md"])
        self.assertFalse(os.path.islink(
            os.path.join(tgt, "memories", "x.md")))

    def test_settings_revert_syncs_qsettings_like_store(self):
        class Store:
            def __init__(self):
                self.values = {"theme": "light"}
                self.synced = 0

            def value(self, key):
                return self.values.get(key)

            def setValue(self, key, value):
                self.values[key] = value

            def remove(self, key):
                self.values.pop(key, None)

            def sync(self):
                self.synced += 1

        bundle = craft_bundle(
            os.path.join(self.root, "b.vyukbak"),
            base_entries({"memories/x.md": b"new"}))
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
        self.assertTrue(report["rolled_back"], report)
        self.assertEqual(store.values, {"theme": "light"})
        self.assertGreaterEqual(store.synced, 2)

    def test_retention_shapes_uppercase_and_legacy_first(self):
        backups = os.path.join(self.root, "backups")
        os.makedirs(backups)
        names = [("good-old.vyukbak", 1000),
                 ("good-new.VYUKBAK", 2000),
                 ("legacy.zip", 3000)]
        for name, stamp in names:
            path = os.path.join(backups, name)
            with open(path, "wb") as fh:
                fh.write(b"x" * 10)
            os.utime(path, (stamp, stamp))
        listed = [item["name"] for item in B.list_backups(backups)]
        self.assertIn("good-new.VYUKBAK", listed)
        for bad in (float("inf"), float("nan"), "2", True, 2.5):
            with self.assertRaises(ValueError):
                B.prune_backups(backups, bad, 100)
            with self.assertRaises(ValueError):
                B.prune_backups(backups, 2, bad)
        result = B.prune_backups(backups, 2, 1000)
        self.assertEqual(
            [os.path.basename(p) for p in result["pruned"]],
            ["legacy.zip"])
        self.assertTrue(os.path.exists(
            os.path.join(backups, "good-new.VYUKBAK")))
        self.assertTrue(os.path.exists(
            os.path.join(backups, "good-old.vyukbak")))

    def test_future_mtime_does_not_win_newest(self):
        data = self.data_dir()
        backups = os.path.join(data, "backups")
        os.makedirs(backups)
        good = os.path.join(backups, "good.vyukbak")
        with open(good, "wb") as fh:
            fh.write(b"good")
        future = os.path.join(backups, "future.vyukbak")
        with open(future, "wb") as fh:
            fh.write(b"junk")
        now = time.time()
        os.utime(good, (now - 60, now - 60))
        os.utime(future, (now + 10 * 365 * 86400,
                          now + 10 * 365 * 86400))
        self.assertEqual(B._newest_bundle(data), good)
        listed = B.list_backups(backups)
        self.assertEqual(listed[0]["name"], "good.vyukbak")

    def test_schedule_junk_report_recorded_failed(self):
        record = B.default_schedule_record()
        result = B.schedule_tick(
            record, datetime.now(timezone.utc), lambda: "junk")
        self.assertTrue(result["ran"])
        self.assertFalse(result["ok"])
        self.assertEqual(record["last_status"], "failed")
        self.assertIn("no bundle", record["last_failure"]["error"])

    def test_status_sentence_flattens_forged_lines(self):
        data = self.data_dir()
        record = B.default_schedule_record()
        record.update(
            last_run="2026-01-01T00:00:00Z", last_status="failed",
            last_failure={"at": "2026-01-01T00:00:00Z",
                          "error": "boom\nYour last backup ran fine"},
            last_bundle="/x/b.vyukbak\nfake")
        B.save_schedule_record(data, record)
        sentence = B.backup_status_sentence(data)
        self.assertNotIn("\n", sentence)
        self.assertIn("boom Your last backup ran fine", sentence)

    def test_loss_check_never_raises_and_empty_db_missing(self):
        data = self.data_dir()
        with open(os.path.join(data, "assistant.db"), "wb"):
            pass
        real_listdir = os.listdir

        def bad_listdir(path="."):
            if str(path).rstrip("/").endswith("memories"):
                raise PermissionError("denied")
            return real_listdir(path)

        with mock.patch.object(B.os, "listdir", bad_listdir):
            report = B.loss_check(data)
        self.assertIn("assistant database", report["missing"])
        self.assertIn("memories", report["missing"])
        self.assertTrue(report["sentence"])

    def test_backup_tick_prune_and_record_save_honesty(self):
        data = self.data_dir()
        B.set_backup_passphrase(data, PASS)
        now = datetime.now(timezone.utc)
        with mock.patch.object(
                B, "prune_backups",
                side_effect=OSError("prune denied")):
            result = w10_wiring.backup_tick(
                now, data, {"theme": "dark"})
        self.assertTrue(result["ok"], result)
        self.assertIn("Prune denied",
                      result["report"]["prune_error"])
        record = B.load_schedule_record(data)
        record["next_due"] = None
        B.save_schedule_record(data, record)
        with mock.patch.object(
                B, "save_schedule_record",
                side_effect=OSError("record denied")):
            result = w10_wiring.backup_tick(
                now, data, {"theme": "dark"})
        self.assertTrue(result["ok"], result)
        self.assertIn("Record denied", result["record_save_error"])


if __name__ == "__main__":
    unittest.main()
