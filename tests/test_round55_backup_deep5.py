import io
import json
import os
import pathlib
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from datetime import datetime, timezone
from unittest import mock

_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from core import backup as B

PASS = "round55-passphrase"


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


class Round55BackupDeep5Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name

    def data_dir(self, name="data"):
        path = os.path.join(self.root, name)
        os.makedirs(os.path.join(path, "memories"), exist_ok=True)
        return path

    def test_special_and_oversized_stores_refuse_not_hang(self):
        fifo = os.path.join(self.root, "b.vyukbak")
        os.mkfifo(fifo)
        check = B.verify_bundle(fifo, passphrase=PASS)
        self.assertFalse(check["ok"])
        self.assertIn("not a regular file", check["failed"][0])
        data = self.data_dir()
        os.mkfifo(os.path.join(data, B.PASSPHRASE_FILENAME))
        self.assertIsNone(B.get_backup_passphrase(data))
        self.assertTrue(B.backup_passphrase_unreadable(data))
        os.mkfifo(os.path.join(data, B.SCHEDULE_FILENAME))
        self.assertEqual(
            B.load_schedule_record(data)["last_status"], "never")
        data2 = self.data_dir("data2")
        with open(os.path.join(data2, B.SCHEDULE_FILENAME), "w") as fh:
            fh.write('{"last_status": "ok", "pad": "' + "y" * 2000000
                     + '"}')
        self.assertEqual(
            B.load_schedule_record(data2)["last_status"], "never")
        with open(os.path.join(data2, B.PASSPHRASE_FILENAME),
                  "wb") as fh:
            fh.write(b"x" * 2000000)
        self.assertIsNone(B.get_backup_passphrase(data2))
        self.assertTrue(B.backup_passphrase_unreadable(data2))

    def test_snapshot_excludes_nested_secrets_and_undo_dirs(self):
        data = self.data_dir()
        guest = os.path.join(data, "profiles", "guest")
        os.makedirs(os.path.join(guest, "backups"))
        os.makedirs(os.path.join(data, ".vyuk-restore-undo-abc"))
        for rel in ("profiles/guest/google_token.json",
                    "profiles/guest/.env",
                    "profiles/guest/backups/old.vyukbak",
                    ".vyuk-restore-undo-abc/assistant.db",
                    "memories/.env"):
            full = os.path.join(data, rel)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "w") as fh:
                fh.write("secret")
        with open(os.path.join(data, "x"), "w") as fh:
            fh.write("x")
        with open(os.path.join(data, "memories", "note.md"), "w") as fh:
            fh.write("note")
        snap = B.snapshot_data_dir(data)
        kept = sorted(
            os.path.relpath(os.path.join(root, name), snap)
            for root, _dirs, files in os.walk(snap) for name in files)
        self.assertEqual(
            kept, [os.path.join("memories", "note.md"), "x"])

    def test_pre_restore_copies_pruned_and_stale_undo_swept(self):
        src = self.data_dir("src")
        with open(os.path.join(src, "milestones.jsonl"), "w") as fh:
            fh.write('{"event": "a"}\n')
        bundle = os.path.join(self.root, "b.vyukbak")
        B.create_backup(src, {}, bundle, passphrase=PASS)
        tgt = self.data_dir("tgt")
        stale = os.path.join(tgt, ".vyuk-restore-undo-stale")
        fresh = os.path.join(tgt, ".vyuk-restore-undo-fresh")
        os.makedirs(stale)
        os.makedirs(fresh)
        old = time.time() - 7200
        os.utime(stale, (old, old))
        for index in range(6):
            with open(os.path.join(tgt, "milestones.jsonl"), "w") as fh:
                fh.write('{"event": "live%d"}\n' % index)
            report = B.restore_bundle(bundle, tgt, passphrase=PASS)
            self.assertFalse(report["failed"])
        copies = [name for name in os.listdir(tgt)
                  if name.startswith("milestones.jsonl.pre-restore-")]
        self.assertEqual(len(copies), 3)
        self.assertFalse(os.path.exists(stale))
        self.assertTrue(os.path.isdir(fresh))
        with open(os.path.join(tgt, "milestones.jsonl")) as fh:
            self.assertIn('"a"', fh.read())

    def test_junk_shapes_refuse_plainly_not_crash_or_write(self):
        self.assertIsNone(B.get_backup_passphrase(None))
        self.assertFalse(B.has_backup_passphrase(123))
        self.assertFalse(B.backup_passphrase_unreadable(None))
        self.assertEqual(
            B.load_schedule_record(None)["last_status"], "never")
        self.assertIn("Tell me", B.restore_deleted_file(123))
        self.assertIn("Tell me whether", B._tool_my_data(123))
        data = self.data_dir()
        B.set_backup_passphrase(data, PASS)
        cwd = os.getcwd()
        os.chdir(self.root)
        try:
            for bad in (123, {"a": 1}, ["x"], ""):
                with self.assertRaises(ValueError):
                    B.export_my_data(bad, data_dir=data)
            self.assertEqual(
                sorted(os.listdir(self.root)), ["data"])
            with self.assertRaises(ValueError):
                B.import_my_data(123, data_dir=data)
        finally:
            os.chdir(cwd)

    def test_schedule_tick_size_claim_and_overflow_clock(self):
        record = B.default_schedule_record()
        result = B.schedule_tick(
            record, datetime.now(timezone.utc),
            lambda: {"bundle": "/nonexistent/x.vyukbak",
                     "size_bytes": 123})
        self.assertFalse(result["ok"])
        self.assertEqual(record["last_status"], "failed")
        self.assertIn("claimed size", record["last_failure"]["error"])
        real = os.path.join(self.root, "real.vyukbak")
        with open(real, "wb") as fh:
            fh.write(b"x" * 10)
        record = B.default_schedule_record()
        result = B.schedule_tick(
            record, datetime.now(timezone.utc),
            lambda: {"bundle": real, "size_bytes": 999})
        self.assertFalse(result["ok"])
        record = B.default_schedule_record()
        result = B.schedule_tick(
            record, datetime.now(timezone.utc),
            lambda: {"bundle": real, "size_bytes": 10})
        self.assertTrue(result["ok"])
        ran = []
        record = B.default_schedule_record()
        result = B.schedule_tick(
            record,
            datetime(9999, 12, 31, 23, 59, 59, tzinfo=timezone.utc),
            lambda: ran.append(1) or {"bundle": real})
        self.assertFalse(result["ok"])
        self.assertEqual(ran, [])
        self.assertIn("out of range", record["last_failure"]["error"])

    def test_import_settings_apply_failure_named_not_raised(self):
        data = self.data_dir()
        B.set_backup_passphrase(data, PASS)
        src = self.data_dir("src")
        with open(os.path.join(src, "memories", "a.md"), "w") as fh:
            fh.write("hi")
        bundle = os.path.join(self.root, "b.vyukbak")
        B.create_backup(src, {"theme": "dark"}, bundle,
                        passphrase=PASS)
        with mock.patch(
                "core.w10_wiring.apply_portability_settings",
                side_effect=RuntimeError("env write boom")):
            report = B.import_my_data(bundle, data_dir=data)
        self.assertFalse(report["failed"])
        self.assertIn("nv write boom", report["settings_error"])
        self.assertIn("settings could not be applied",
                      report["sentence"])
        self.assertTrue(os.path.isfile(
            os.path.join(data, "memories", "a.md")))
        self.assertTrue(os.path.isdir(report["snapshot"]))

    def test_extra_hashed_entries_sentence_and_echo_cleaning(self):
        data = self.data_dir()
        B.set_backup_passphrase(data, PASS)
        bundle = craft_bundle(
            os.path.join(self.root, "evil\u202ebundle.vyukbak"),
            {"settings.json": b'{"theme": "dark"}',
             "milestones.jsonl": b"",
             "evil.txt": b"boo"})
        self.assertTrue(B.verify_bundle(bundle, passphrase=PASS)["ok"])
        report = B.import_my_data(bundle, data_dir=data)
        self.assertIn("not part of a VYUK backup", report["sentence"])
        self.assertNotIn("not in its manifest", report["sentence"])
        self.assertNotIn("\u202e", report["sentence"])
        src = self.data_dir("src")
        with self.assertRaises(ValueError):
            B.create_backup(src, {}, os.path.join(
                self.root, "c.vyukbak"), passphrase=PASS,
                backup_kind="bad\u202ekind")

    def test_settings_nested_non_text_keys_refused(self):
        data = self.data_dir()
        out = os.path.join(self.root, "b.vyukbak")
        for settings in ({"a": {1: "x", 2: "y"}},
                         {"a": [{"b": {True: "x"}}]},
                         {"a": {None: "x"}}):
            with self.assertRaises(ValueError) as ctx:
                B.create_backup(data, settings, out, passphrase=PASS)
            self.assertIn("non-text key", str(ctx.exception))
            self.assertFalse(os.path.exists(out))
        report = B.create_backup(
            data, {"a": {"1": "x"}}, out, passphrase=PASS)
        self.assertTrue(B.verify_bundle(out, passphrase=PASS)["ok"])
        self.assertEqual(report["settings_keys"], 1)

    def test_import_and_export_hold_the_backup_lock(self):
        data = self.data_dir()
        B.set_backup_passphrase(data, PASS)
        src = self.data_dir("src")
        bundle = os.path.join(self.root, "b.vyukbak")
        B.create_backup(src, {}, bundle, passphrase=PASS)
        held = []

        def try_lock():
            got = B._BACKUP_LOCK.acquire(timeout=0.2)
            held.append(not got)
            if got:
                B._BACKUP_LOCK.release()

        def probe_lock(*args, **kwargs):
            worker = threading.Thread(target=try_lock)
            worker.start()
            worker.join()
            return {"applied": [], "missing": [], "extra": [],
                    "failed": [], "settings": {},
                    "memory_files": 0, "memory_files_kept": 0,
                    "coverage_restored": [], "rolled_back": False}

        with mock.patch.object(B, "restore_bundle", probe_lock):
            B.import_my_data(bundle, data_dir=data)
        self.assertEqual(held, [True])
        held.clear()
        real_verify = B.verify_bundle

        def probe_verify(*args, **kwargs):
            worker = threading.Thread(target=try_lock)
            worker.start()
            worker.join()
            return real_verify(*args, **kwargs)

        with mock.patch.object(B, "verify_bundle", probe_verify):
            B.export_my_data(
                os.path.join(self.root, "out.vyukbak"), data_dir=data)
        self.assertTrue(held and all(held))


if __name__ == "__main__":
    unittest.main()
