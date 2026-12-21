import io
import json
import os
import pathlib
import sqlite3
import sys
import tempfile
import time
import unittest
import zipfile
from datetime import datetime, timezone
from unittest import mock

_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from core import backup as B

PASS = "round48-passphrase"


def craft_bundle(path, entries, manifest_raw=None):
    manifest = {"format": "vyuk-backup-v2",
                "created_at": "2026-01-01T00:00:00Z",
                "hashes": {k: B._sha256(v) for k, v in entries.items()},
                "settings_keys": ["theme"], "milestone_lines": 0}
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w") as zf:
        zf.writestr("manifest.json",
                    manifest_raw if manifest_raw is not None
                    else json.dumps(manifest))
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


class Round48BackupDeep4Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name

    def data_dir(self, name="data"):
        path = os.path.join(self.root, name)
        os.makedirs(os.path.join(path, "memories"), exist_ok=True)
        return path

    def test_duplicate_json_keys_refuse_everywhere(self):
        entries = base_entries()
        manifest = {"format": "vyuk-backup-v2",
                    "created_at": "2026-01-01T00:00:00Z",
                    "hashes": {k: B._sha256(v)
                               for k, v in entries.items()},
                    "settings_keys": ["theme"], "milestone_lines": 0}
        raw = ('{"created_at": "2999-01-01T00:00:00Z",'
               + json.dumps(manifest)[1:])
        bundle = craft_bundle(os.path.join(self.root, "a.vyukbak"),
                              entries, manifest_raw=raw)
        self.assertFalse(B.verify_bundle(bundle, passphrase=PASS)["ok"])
        for name, blob in (
                ("settings.json", b'{"theme": "a", "theme": "b"}'),
                ("routines.json", b'{"a": 1, "a": 2}'),
                ("timeline.jsonl", b'{"a": 1, "a": 2}\n')):
            entries = base_entries({name: blob})
            if name == "settings.json":
                entries[name] = blob
            bundle = craft_bundle(
                os.path.join(self.root, "b.vyukbak"), entries)
            self.assertFalse(
                B.verify_bundle(bundle, passphrase=PASS)["ok"], name)

    def test_empty_and_schemaless_assistant_db_never_wipes_live(self):
        data = self.data_dir()
        open(os.path.join(data, "assistant.db"), "wb").close()
        out = os.path.join(self.root, "b.vyukbak")
        report = B.create_backup(data, {}, out, passphrase=PASS)
        self.assertIsNone(report["assistant_db"])
        self.assertIn("empty", report["assistant_db_error"])
        empty_db = os.path.join(self.root, "empty.sqlite3")
        conn = sqlite3.connect(empty_db)
        conn.execute("create table dummy (x)")
        conn.execute("drop table dummy")
        conn.commit()
        conn.close()
        with open(empty_db, "rb") as fh:
            blob = fh.read()
        bundle = craft_bundle(
            os.path.join(self.root, "c.vyukbak"),
            base_entries({"assistant.db": blob}))
        self.assertFalse(B.verify_bundle(bundle, passphrase=PASS)["ok"])
        tgt = self.data_dir("tgt")
        conn = sqlite3.connect(os.path.join(tgt, "assistant.db"))
        conn.execute("create table t (x)")
        conn.execute("insert into t values ('live')")
        conn.commit()
        conn.close()
        self.assertTrue(
            B.restore_bundle(bundle, tgt, passphrase=PASS)["failed"])
        conn = sqlite3.connect(os.path.join(tgt, "assistant.db"))
        self.assertEqual(
            conn.execute("select x from t").fetchone()[0], "live")
        conn.close()

    def test_torn_coverage_omitted_and_named_not_bundled(self):
        data = self.data_dir()
        with open(os.path.join(data, "routines.json"), "w") as fh:
            fh.write('{"v": 1')
        open(os.path.join(data, "disk_index.sqlite3"), "wb").close()
        out = os.path.join(self.root, "b.vyukbak")
        report = B.create_backup(data, {}, out, passphrase=PASS)
        self.assertIn("routines.json", report["coverage_unreadable"])
        self.assertIn("disk_index.sqlite3",
                      report["coverage_unreadable"])
        self.assertNotIn("routines.json", report["coverage_files"])
        self.assertTrue(B.verify_bundle(out, passphrase=PASS)["ok"])

    def test_create_refuses_bundle_a_restore_would_reject(self):
        data = self.data_dir()
        for index in range(4):
            with open(os.path.join(
                    data, "memories", "m%d.md" % index), "w") as fh:
                fh.write("x" * 50)
        out = os.path.join(self.root, "b.vyukbak")
        with mock.patch.object(B, "_MAX_BUNDLE_ENTRIES", 3):
            with self.assertRaises(ValueError):
                B.create_backup(data, {}, out, passphrase=PASS)
        self.assertFalse(os.path.exists(out))
        with mock.patch.object(B, "_MAX_BUNDLE_UNCOMPRESSED_BYTES", 10):
            with self.assertRaises(ValueError):
                B.create_backup(data, {}, out, passphrase=PASS)
        self.assertFalse(os.path.exists(out))

    def test_future_mtime_bundle_is_newest_and_survives_prune(self):
        backups = os.path.join(self.root, "backups")
        os.makedirs(backups)
        for name, age in (("old.vyukbak", 100), ("mid.vyukbak", 50),
                          ("future.vyukbak", -10 * 86400)):
            path = os.path.join(backups, name)
            with open(path, "wb") as fh:
                fh.write(b"x" * 10)
            stamp = time.time() - age
            os.utime(path, (stamp, stamp))
        self.assertEqual(B.list_backups(backups)[0]["name"],
                         "mid.vyukbak")
        self.assertEqual(B.list_backups(backups)[-1]["name"],
                         "future.vyukbak")
        result = B.prune_backups(backups, 2, 10 ** 9)
        self.assertEqual(
            [os.path.basename(p) for p in result["pruned"]],
            ["old.vyukbak"])
        self.assertTrue(os.path.isfile(
            os.path.join(backups, "future.vyukbak")))

    def test_export_verify_failure_keeps_existing_destination(self):
        data = self.data_dir()
        B.set_backup_passphrase(data, PASS)
        dest = os.path.join(self.root, "existing.vyukbak")
        with open(dest, "wb") as fh:
            fh.write(b"PREVIOUS-GOOD")
        failed = {"ok": False, "failed": ["x"], "missing": [],
                  "extra": [], "manifest": None}
        with mock.patch.object(B, "verify_bundle",
                               return_value=failed):
            with self.assertRaises(ValueError) as ctx:
                B.export_my_data(dest, data_dir=data)
        self.assertIn("already there was kept", str(ctx.exception))
        with open(dest, "rb") as fh:
            self.assertEqual(fh.read(), b"PREVIOUS-GOOD")

    def test_failed_import_keeps_older_snapshots(self):
        data = self.data_dir()
        B.set_backup_passphrase(data, PASS)
        with open(os.path.join(data, "x"), "w") as fh:
            fh.write("live")
        for index in range(3):
            snap = os.path.join(
                self.root,
                "data.pre-restore-2020010%dT000000Z" % index)
            os.makedirs(snap)
            stamp = time.time() - 1000 + index
            os.utime(snap, (stamp, stamp))
        src = self.data_dir("src")
        with open(os.path.join(src, "memories", "a.md"), "w") as fh:
            fh.write("hi")
        bundle = os.path.join(self.root, "b.vyukbak")
        B.create_backup(src, {}, bundle, passphrase=PASS)
        os.rmdir(os.path.join(data, "memories"))
        with open(os.path.join(data, "memories"), "w") as fh:
            fh.write("file")
        report = B.import_my_data(bundle, data_dir=data)
        self.assertTrue(report["failed"])
        self.assertIsNone(report["snapshot"])
        snaps = sorted(
            name for name in os.listdir(self.root)
            if name.startswith("data.pre-restore-"))
        self.assertEqual(len(snaps), 3)
        self.assertIn("left as it was", report["sentence"])

    def test_junk_shapes_refuse_plainly_not_crash(self):
        self.assertFalse(B.verify_bundle(None)["ok"])
        self.assertEqual(B.list_backups(None), [])
        with self.assertRaises(ValueError):
            B.prune_backups(None, 1, 1)
        report = B.restore_bundle(None, self.root)
        self.assertTrue(report["failed"])
        report = B.restore_bundle(
            os.path.join(self.root, "nope.vyukbak"), None)
        self.assertTrue(report["failed"])
        data = self.data_dir()
        for out in (None, 123, b"/tmp/x.vyukbak"):
            with self.assertRaises(ValueError):
                B.create_backup(data, {}, out, passphrase=PASS)
        with self.assertRaises(ValueError):
            B.get_status(None)
        plain = os.path.join(self.root, "plain")
        with open(plain, "w") as fh:
            fh.write("x")
        with self.assertRaises(ValueError):
            B.set_backup_passphrase(plain, PASS)
        result = B.schedule_tick(
            None, datetime.now(timezone.utc),
            lambda: {"bundle": "x.vyukbak"})
        self.assertTrue(result["ok"])

    def test_unsupported_compression_manifest_refuses(self):
        manifest = {"format": "vyuk-backup-v2",
                    "created_at": "2026-01-01T00:00:00Z",
                    "hashes": {}, "settings_keys": [],
                    "milestone_lines": 0}
        inner = io.BytesIO()
        with zipfile.ZipFile(inner, "w") as zf:
            zf.writestr("manifest.json", json.dumps(manifest))
        raw = bytearray(inner.getvalue())
        raw[8] = 99
        raw[9] = 0
        index = raw.find(b"PK\x01\x02")
        raw[index + 10] = 99
        raw[index + 11] = 0
        path = os.path.join(self.root, "method.vyukbak")
        with open(path, "wb") as fh:
            fh.write(B.encrypt_backup_blob(bytes(raw), PASS))
        check = B.verify_bundle(path, passphrase=PASS)
        self.assertFalse(check["ok"])
        self.assertIn("manifest-unreadable", check["failed"][0])

    def test_loss_check_and_collect_name_links_unreadable(self):
        data = self.data_dir()
        os.rmdir(os.path.join(data, "memories"))
        outside = os.path.join(self.root, "outside")
        os.makedirs(outside)
        with open(os.path.join(outside, "a.md"), "w") as fh:
            fh.write("x")
        os.symlink(outside, os.path.join(data, "memories"))
        outside_json = os.path.join(self.root, "outside.json")
        with open(outside_json, "w") as fh:
            fh.write("{}")
        os.symlink(outside_json, os.path.join(data, "routines.json"))
        report = B.loss_check(data)
        self.assertNotIn("memories", report["present"])
        self.assertIn("memories", report["unreadable"])
        self.assertIn("taught routines", report["unreadable"])
        data2 = self.data_dir("data2")
        with open(os.path.join(data2, "memories", "top.md"), "w") as fh:
            fh.write("top")
        real_walk = os.walk

        def broken_walk(top, onerror=None):
            if onerror is not None:
                onerror(PermissionError(13, "denied",
                                        os.path.join(top, "sub")))
            yield from real_walk(top)

        with mock.patch.object(B.os, "walk", broken_walk):
            out = os.path.join(self.root, "b.vyukbak")
            created = B.create_backup(data2, {}, out, passphrase=PASS)
        self.assertTrue(any(
            "sub" in item for item in created["memories_unreadable"]))

    def test_schedule_record_sanitised_on_load_and_save(self):
        data = self.data_dir()
        record = B.default_schedule_record()
        record.update(
            last_run="2026-01-01T00:00:00Z", last_status="failed",
            last_bundle="bad\u202ename.vyukbak",
            last_failure={"at": "junk",
                          "error": "bad\u202eforged\nline " + "x" * 900})
        B.save_schedule_record(data, record)
        loaded = B.load_schedule_record(data)
        self.assertNotIn("\u202e", loaded["last_failure"]["error"])
        self.assertNotIn("\n", loaded["last_failure"]["error"])
        self.assertLessEqual(len(loaded["last_failure"]["error"]), 500)
        self.assertIsNone(loaded["last_failure"]["at"])
        self.assertNotIn("\u202e", loaded["last_bundle"])
        sentence = B.backup_status_sentence(data)
        self.assertNotIn("\u202e", sentence)
        with self.assertRaises(ValueError):
            B.save_schedule_record(data, "junk")
        with open(os.path.join(data, B.SCHEDULE_FILENAME), "w") as fh:
            fh.write('{"last_status": "ok", "last_status": "failed"}')
        self.assertEqual(
            B.load_schedule_record(data)["last_status"], "never")

    def test_restore_preflight_special_and_linked_destinations(self):
        bundle = craft_bundle(
            os.path.join(self.root, "b.vyukbak"),
            base_entries({"routines.json": b'{"v": 2}',
                          "memories/sub/a.md": b"hi"}))
        tgt = self.data_dir("tgt")
        os.mkfifo(os.path.join(tgt, "routines.json"))
        report = B.restore_bundle(bundle, tgt, passphrase=PASS)
        self.assertTrue(any("special file" in item
                            for item in report["failed"]))
        self.assertTrue(os.path.exists(os.path.join(tgt,
                                                    "routines.json")))
        tgt2 = self.data_dir("tgt2")
        with open(os.path.join(tgt2, "memories", "sub"), "w") as fh:
            fh.write("file")
        store = {"theme": "light"}
        report = B.restore_bundle(bundle, tgt2, settings_store=store,
                                  passphrase=PASS)
        self.assertTrue(report["failed"])
        self.assertEqual(store, {"theme": "light"})
        tgt3 = self.data_dir("tgt3")
        os.rmdir(os.path.join(tgt3, "memories"))
        outside = os.path.join(self.root, "outside3")
        os.makedirs(outside)
        os.symlink(outside, os.path.join(tgt3, "memories"))
        report = B.restore_bundle(bundle, tgt3, passphrase=PASS)
        self.assertTrue(any("memories folder is a link" in item
                            for item in report["failed"]))
        self.assertEqual(os.listdir(outside), [])

    def test_snapshot_excludes_secrets_and_prunes_own_prefix(self):
        parent = os.path.join(self.root, "profiles")
        os.makedirs(parent)
        alice = os.path.join(parent, "alice")
        os.makedirs(alice)
        with open(os.path.join(alice, "x"), "w") as fh:
            fh.write("alice")
        for name in ("google_token.json", "gemini_token.json",
                     B.PASSPHRASE_FILENAME, ".env"):
            with open(os.path.join(alice, name), "w") as fh:
                fh.write("secret")
        for index in range(3):
            snap = os.path.join(
                parent, "data.pre-restore-2020010%dT000000Z" % index)
            os.makedirs(snap)
            stamp = time.time() - 1000 + index
            os.utime(snap, (stamp, stamp))
        snap = B.snapshot_data_dir(alice, keep=1)
        self.assertEqual(sorted(os.listdir(snap)), ["x"])
        self.assertTrue(os.path.basename(snap).startswith(
            "alice.pre-restore-"))
        self.assertEqual(
            len([name for name in os.listdir(parent)
                 if name.startswith("data.pre-restore-")]), 3)

    def test_milestone_event_must_be_plain_text(self):
        data = self.data_dir()
        with open(os.path.join(data, "milestones.jsonl"), "w") as fh:
            fh.write('{"event": "false"}\n{"event": 0}\n'
                     '{"event": true}\n{"event": "real"}\n'
                     '{"event": "a", "event": "b"}\n')
        out = os.path.join(self.root, "b.vyukbak")
        report = B.create_backup(data, {}, out, passphrase=PASS)
        self.assertEqual(report["milestone_lines"], 2)
        self.assertEqual(report["milestones_skipped_malformed"], 3)


if __name__ == "__main__":
    unittest.main()
