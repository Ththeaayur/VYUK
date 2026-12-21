import io
import json
import os
import pathlib
import shutil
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

PASS = "round18-passphrase"


def make_data(root, routines='{"v": 1}', memory="fact A\n"):
    os.makedirs(os.path.join(root, "memories"), exist_ok=True)
    with open(os.path.join(root, "memories", "a.md"), "w") as fh:
        fh.write(memory)
    with open(os.path.join(root, "routines.json"), "w") as fh:
        fh.write(routines)
    with open(os.path.join(root, "milestones.jsonl"), "w") as fh:
        fh.write('{"event": "x"}\n')
    return root


def craft_bundle(path, entries, manifest_extra=None):
    manifest = {"format": "vyuk-backup-v2",
                "created_at": "2026-01-01T00:00:00Z",
                "hashes": {k: B._sha256(v) for k, v in entries.items()}}
    if manifest_extra:
        manifest.update(manifest_extra)
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w") as zf:
        zf.writestr("manifest.json", json.dumps(manifest))
        for key, value in entries.items():
            zf.writestr(key, value)
    with open(path, "wb") as fh:
        fh.write(B.encrypt_backup_blob(inner.getvalue(), PASS))
    return path


class Round18BackupRestoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        w10_wiring._BACKUP_FAILED_ATTEMPTS.clear()
        self.saved = []
        patcher = mock.patch(
            "core.config.save_env_setting",
            side_effect=lambda k, v, **kw: self.saved.append((k, v)))
        patcher.start()
        self.addCleanup(patcher.stop)

    def bundle_from(self, src, name="b.vyukbak", settings=None):
        path = os.path.join(self.root, name)
        B.create_backup(src, settings or {"theme": "dark"}, path,
                        passphrase=PASS)
        return path

    def test_empty_and_settings_less_bundles_refuse(self):
        empty = craft_bundle(os.path.join(self.root, "e.vyukbak"), {})
        self.assertFalse(B.verify_bundle(empty, passphrase=PASS)["ok"])
        no_settings = craft_bundle(
            os.path.join(self.root, "n.vyukbak"),
            {"milestones.jsonl": b""})
        check = B.verify_bundle(no_settings, passphrase=PASS)
        self.assertFalse(check["ok"])
        self.assertTrue(any("manifest-incomplete" in f
                            for f in check["failed"]))
        tgt = make_data(os.path.join(self.root, "tgt"))
        rep = B.restore_bundle(no_settings, tgt, passphrase=PASS)
        self.assertEqual(rep["applied"], [])
        self.assertTrue(rep["failed"])

    def test_uncompressed_size_cap_refuses(self):
        entries = {"settings.json": b"{}",
                   "memories/big.md": b"x" * 4096,
                   "milestones.jsonl": b""}
        path = craft_bundle(os.path.join(self.root, "big.vyukbak"),
                            entries)
        with mock.patch.object(B, "_MAX_BUNDLE_UNCOMPRESSED_BYTES",
                               1024):
            check = B.verify_bundle(path, passphrase=PASS)
        self.assertFalse(check["ok"])
        self.assertTrue(any("bundle-too-large" in f
                            for f in check["failed"]))

    def test_corrupt_schedule_record_sanitized(self):
        cases = [
            {"interval_seconds": "abc"},
            {"interval_seconds": float("nan")},
            {"interval_seconds": -5},
            {"interval_seconds": 0},
            {"total_runs": "many"},
            {"last_status": "banana", "last_run": "not-a-date",
             "next_due": 42, "last_bundle": 7,
             "last_failure": "oops"},
        ]
        for index, record in enumerate(cases):
            data = os.path.join(self.root, "sched%d" % index)
            os.makedirs(data)
            with open(os.path.join(data, B.SCHEDULE_FILENAME),
                      "w") as fh:
                json.dump(record, fh)
            loaded = B.load_schedule_record(data)
            self.assertGreaterEqual(loaded["interval_seconds"], 60)
            self.assertIsInstance(loaded["total_runs"], int)
            result = B.schedule_tick(
                loaded, datetime(2026, 1, 1, tzinfo=timezone.utc),
                lambda: {"bundle": "b.vyukbak"})
            self.assertTrue(result["ok"], record)

    def test_first_failure_named_in_status_sentence(self):
        data = os.path.join(self.root, "failstatus")
        os.makedirs(data)
        record = B.default_schedule_record()
        record["last_status"] = "failed"
        record["last_failure"] = {"at": "2026-01-01T00:00:00Z",
                                  "error": "disk full"}
        B.save_schedule_record(data, record)
        sentence = B.backup_status_sentence(data)
        self.assertIn("disk full", sentence)
        self.assertNotIn("No backup has run yet", sentence)

    def test_partial_restore_preflight_applies_nothing(self):
        src = make_data(os.path.join(self.root, "src"))
        bundle = self.bundle_from(src)
        tgt = make_data(os.path.join(self.root, "tgt"),
                        routines='{"v": 2}', memory="newer fact\n")
        os.remove(os.path.join(tgt, "routines.json"))
        os.makedirs(os.path.join(tgt, "routines.json"))
        store = {}
        rep = B.restore_bundle(bundle, tgt, settings_store=store,
                               passphrase=PASS)
        self.assertTrue(rep["failed"])
        self.assertEqual(rep["applied"], [])
        self.assertEqual(store, {})
        with open(os.path.join(tgt, "memories", "a.md")) as fh:
            self.assertEqual(fh.read(), "newer fact\n")

    def test_mid_apply_failure_rolls_everything_back(self):
        src = make_data(os.path.join(self.root, "src"))
        with open(os.path.join(src, "memories", "b.md"), "w") as fh:
            fh.write("fact B\n")
        bundle = self.bundle_from(src)
        tgt = make_data(os.path.join(self.root, "tgt"),
                        routines='{"v": "live"}', memory="live fact\n")
        store = {"theme": "light", "other": 1}
        real_write = B.store_base.atomic_write

        def fail_on_routines(path, data):
            if str(path).endswith("routines.json"):
                raise OSError(28, "No space left on device")
            return real_write(path, data)

        with mock.patch.object(B.store_base, "atomic_write",
                               fail_on_routines):
            rep = B.restore_bundle(bundle, tgt, settings_store=store,
                                   passphrase=PASS)
        self.assertTrue(rep["failed"])
        self.assertTrue(rep["rolled_back"])
        self.assertEqual(rep["applied"], [])
        self.assertEqual(store, {"theme": "light", "other": 1})
        with open(os.path.join(tgt, "memories", "a.md")) as fh:
            self.assertEqual(fh.read(), "live fact\n")
        self.assertFalse(os.path.exists(
            os.path.join(tgt, "memories", "b.md")))
        with open(os.path.join(tgt, "routines.json")) as fh:
            self.assertEqual(fh.read(), '{"v": "live"}')
        leftovers = [n for n in os.listdir(tgt)
                     if n.startswith(".vyuk-restore-undo-")]
        self.assertEqual(leftovers, [])

    def test_read_back_corruption_rolls_back(self):
        src = make_data(os.path.join(self.root, "src"))
        bundle = self.bundle_from(src)
        tgt = make_data(os.path.join(self.root, "tgt"),
                        routines='{"v": "live"}')
        real_write = B.store_base.atomic_write

        def corrupt(path, data):
            if str(path).endswith("routines.json"):
                return real_write(path, b'{"v": "torn"}')
            return real_write(path, data)

        with mock.patch.object(B.store_base, "atomic_write", corrupt):
            rep = B.restore_bundle(bundle, tgt, passphrase=PASS)
        self.assertTrue(rep["rolled_back"])
        self.assertTrue(any("read back" in f for f in rep["failed"]))
        with open(os.path.join(tgt, "routines.json")) as fh:
            self.assertEqual(fh.read(), '{"v": "live"}')

    def test_memory_symlink_escape_refused(self):
        entries = {"settings.json": b"{}",
                   "memories/sub/evil.md": b"pwned\n",
                   "milestones.jsonl": b""}
        bundle = craft_bundle(os.path.join(self.root, "esc.vyukbak"),
                              entries)
        tgt = os.path.join(self.root, "tgt")
        outside = os.path.join(self.root, "outside")
        os.makedirs(os.path.join(tgt, "memories"))
        os.makedirs(outside)
        os.symlink(outside, os.path.join(tgt, "memories", "sub"))
        rep = B.restore_bundle(bundle, tgt, passphrase=PASS)
        self.assertTrue(rep["failed"])
        self.assertEqual(os.listdir(outside), [])

    def test_export_destination_parent_symlink_refused(self):
        src = make_data(os.path.join(self.root, "src"))
        os.makedirs(os.path.join(src, "backups"))
        os.symlink(src, os.path.join(src, "backups", "loop"))
        with self.assertRaises(ValueError):
            B.create_backup(
                src, {},
                os.path.join(src, "backups", "loop", "routines.json"),
                passphrase=PASS)
        with open(os.path.join(src, "routines.json")) as fh:
            self.assertEqual(fh.read(), '{"v": 1}')

    def test_pre_restore_same_second_never_overwrites(self):
        src = make_data(os.path.join(self.root, "src"))
        bundle = self.bundle_from(src)
        tgt = make_data(os.path.join(self.root, "tgt"),
                        routines='{"v": "original"}')
        with mock.patch.object(B, "_utcnow",
                               return_value="2026-01-01T00:00:00Z"):
            B.restore_bundle(bundle, tgt, passphrase=PASS)
            with open(os.path.join(tgt, "routines.json"), "w") as fh:
                fh.write('{"v": "second"}')
            B.restore_bundle(bundle, tgt, passphrase=PASS)
        pres = sorted(n for n in os.listdir(tgt)
                      if n.startswith("routines.json.pre-restore-"))
        self.assertEqual(len(pres), 2)
        bodies = sorted(open(os.path.join(tgt, n)).read()
                        for n in pres)
        self.assertEqual(bodies,
                         ['{"v": "original"}', '{"v": "second"}'])

    def test_snapshot_keep_zero_keeps_new_snapshot(self):
        data = make_data(os.path.join(self.root, "snap", "data"))
        snap = B.snapshot_data_dir(data, keep=0)
        self.assertTrue(os.path.isdir(snap))

    def test_snapshot_partial_copy_cleaned_up(self):
        data = make_data(os.path.join(self.root, "snap2", "data"))
        real_copytree = shutil.copytree

        def broken(src, dest, **kw):
            os.makedirs(dest)
            with open(os.path.join(dest, "partial"), "w") as fh:
                fh.write("x")
            raise OSError(28, "No space left on device")

        with mock.patch.object(shutil, "copytree", broken):
            with self.assertRaises(OSError):
                B.snapshot_data_dir(data)
        parent = os.path.dirname(data)
        leftovers = [n for n in os.listdir(parent)
                     if n.startswith(B.SNAPSHOT_PREFIX)]
        self.assertEqual(leftovers, [])
        self.assertTrue(callable(real_copytree))

    def test_scheduled_torn_store_fails_and_keeps_older(self):
        data = make_data(os.path.join(self.root, "sched"))
        B.set_backup_passphrase(data, PASS)
        backups = os.path.join(data, "backups")
        os.makedirs(backups)
        older = os.path.join(backups, "vyuk-backup-old.vyukbak")
        B.create_backup(data, {}, older, passphrase=PASS)
        with open(os.path.join(data, "routines.json"), "w") as fh:
            fh.write('{"v": 1')
        result = w10_wiring.backup_tick(
            datetime(2026, 1, 1, tzinfo=timezone.utc), data, {})
        self.assertTrue(result["ran"])
        self.assertFalse(result["ok"])
        self.assertEqual(result["record"]["last_status"], "failed")
        self.assertIn("incomplete",
                      result["record"]["last_failure"]["error"])
        self.assertIn("routines.json",
                      result["record"]["last_failure"]["error"])
        self.assertTrue(os.path.isfile(older))
        bundles = [n for n in os.listdir(backups)
                   if n.endswith(".vyukbak")]
        self.assertEqual(bundles, ["vyuk-backup-old.vyukbak"])

    def test_scheduled_failure_throttled_until_passphrase_fixed(self):
        data = make_data(os.path.join(self.root, "throttle"))
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        first = w10_wiring.backup_tick(now, data, {})
        self.assertTrue(first["ran"])
        self.assertFalse(first["ok"])
        second = w10_wiring.backup_tick(now, data, {})
        self.assertFalse(second["ran"])
        self.assertTrue(second.get("throttled"))
        self.assertEqual(second["record"]["total_runs"], 1)
        B.set_backup_passphrase(data, PASS)
        third = w10_wiring.backup_tick(now, data, {})
        self.assertTrue(third["ran"])
        self.assertTrue(third["ok"])

    def test_import_older_bundle_warns_and_dates_it(self):
        data = make_data(os.path.join(self.root, "live"))
        B.set_backup_passphrase(data, PASS)
        bundle = self.bundle_from(data, name="old.vyukbak")
        future = os.path.getmtime(bundle) + 3600
        os.utime(os.path.join(data, "routines.json"),
                 (future, future))
        out = B.import_my_data(bundle, data_dir=data)
        self.assertTrue(out["bundle_older_than_live"])
        self.assertIn("older than your current data", out["sentence"])
        self.assertIn("made ", out["sentence"])

    def test_import_failure_applies_no_settings(self):
        src = make_data(os.path.join(self.root, "src"))
        bundle = self.bundle_from(src)
        data = make_data(os.path.join(self.root, "live"))
        B.set_backup_passphrase(data, PASS)
        os.remove(os.path.join(data, "routines.json"))
        os.makedirs(os.path.join(data, "routines.json"))
        out = B.import_my_data(bundle, data_dir=data)
        self.assertTrue(out["failed"])
        self.assertEqual(out["settings_applied"], [])
        self.assertEqual(self.saved, [])
        self.assertIn("no settings were applied", out["sentence"])

    def test_wrong_passphrase_hint_names_passphrase_change(self):
        data = make_data(os.path.join(self.root, "live"))
        B.set_backup_passphrase(data, PASS)
        bundle = os.path.join(self.root, "other.vyukbak")
        B.create_backup(data, {}, bundle, passphrase="different-pw")
        with self.assertRaises(ValueError) as ctx:
            B.import_my_data(bundle, data_dir=data)
        self.assertIn("changed your backup passphrase",
                      str(ctx.exception))

    def test_export_to_folder_is_plain_refusal(self):
        data = make_data(os.path.join(self.root, "live"))
        B.set_backup_passphrase(data, PASS)
        with self.assertRaises(ValueError) as ctx:
            B.export_my_data(self.root, data_dir=data)
        self.assertIn("is a folder", str(ctx.exception))

    def test_memory_files_kept_counted(self):
        src = make_data(os.path.join(self.root, "src"))
        bundle = self.bundle_from(src)
        tgt = make_data(os.path.join(self.root, "tgt"))
        with open(os.path.join(tgt, "memories", "newer.md"),
                  "w") as fh:
            fh.write("newer\n")
        rep = B.restore_bundle(bundle, tgt, passphrase=PASS)
        self.assertEqual(rep["memory_files_kept"], 1)
        self.assertTrue(os.path.isfile(
            os.path.join(tgt, "memories", "newer.md")))


if __name__ == "__main__":
    unittest.main()
