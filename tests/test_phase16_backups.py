"""Phase 16, item 16f — backups and protection.

Coverage fix (playbooks/routines/timeline/watches/index/senses/
schedule join the bundle), voice status + loss check, Recycle Bin
restore, and the voice restore reuse (my_data import — no second
restore tool). Headless Linux: the COM path is exercised through
an injected Shell double; the real Shell is Windows-only and the
field check proves it there.
"""

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import core.config as config
import core.confirm_gate as confirm_gate
from core import backup as bk
from core import tool_receipts
from core.funnel.tool_classification import classify_call
from core.funnel.tools_gate import _confirmation_args, _needs_confirmation
from core.funnel.tools_registry import tools


def _call(name, args, approve=False):
    """One funnel call, the way a voice command makes it."""
    confirm_gate.clear_handler()
    if approve:
        confirm_gate.register_handler(lambda n, s: True)
    try:
        return tools.execute(name, dict(args))
    finally:
        confirm_gate.clear_handler()


def _result(payload):
    assert payload.get("status") == "success", payload
    return payload.get("result")


class _FakeVerb:
    def __init__(self, name):
        self.Name = name


class _FakeBinItem:
    """One Recycle Bin item: Name + original Path + verbs. The
    fake restore recreates the file at its original path, the
    way the Shell's restore verb does."""

    def __init__(self, name, original, exists=True):
        self.Name = name
        self.Path = original
        self._exists = exists
        self.restored = False

    def Verbs(self):
        return [_FakeVerb("Restore"), _FakeVerb("Delete")]

    def InvokeVerb(self, verb=None):
        if not self._exists:
            raise RuntimeError("item is gone")
        self.restored = True
        Path(self.Path).parent.mkdir(parents=True, exist_ok=True)
        Path(self.Path).write_text("restored content",
                                   encoding="utf-8")


class _FakeBinNamespace:
    def __init__(self, items):
        self._items = items

    def Items(self):
        return list(self._items)


class _FakeShell:
    def __init__(self, items):
        self._ns = _FakeBinNamespace(items)

    def Namespace(self, value):
        assert value == 0xA
        return self._ns


def _seed_data_dir(data_dir: Path, *, with_coverage=True):
    """A data dir with the stores the coverage list protects."""
    (data_dir / "memories").mkdir(parents=True, exist_ok=True)
    (data_dir / "memories" / "fact-1.json").write_text(
        '{"fact": "likes tea"}', encoding="utf-8")
    (data_dir / "milestones.jsonl").write_text(
        '{"event": "started"}\n', encoding="utf-8")
    if with_coverage:
        import sqlite3 as _sqlite3
        (data_dir / "playbooks.json").write_text(
            '[{"name": "morning notes", "steps": []}]',
            encoding="utf-8")
        (data_dir / "routines.json").write_text(
            '[{"name": "tidy downloads"}]', encoding="utf-8")
        (data_dir / "timeline.jsonl").write_text(
            '{"ts": "2026-12-05T10:00:00Z", "kind": "app", '
            '"message": "Word 2h"}\n', encoding="utf-8")
        (data_dir / "watches.json").write_text(
            '{"watches": []}', encoding="utf-8")
        (data_dir / "senses_timeline.jsonl").write_text(
            '{"ts": "2026-12-05T10:00:00Z", "kind": "battery", '
            '"message": "low"}\n', encoding="utf-8")
        _idx = _sqlite3.connect(str(data_dir / "disk_index.sqlite3"))
        _idx.execute("CREATE TABLE IF NOT EXISTS idx (k TEXT)")
        _idx.commit()
        _idx.close()
        for _name in ("permission_grants.json",
                      "permission_folders.json",
                      "confirm_allowlist.json",
                      "confirm_allowlist_paused.json",
                      "browser_site_grants.json",
                      "browser_denylist.json",
                      "vision_exclusions.json",
                      "scheduler_reminders.json",
                      "people_graph.json", "profiles.json",
                      "snippets.json", "routine_templates.json",
                      "anticipation_routines.json"):
            (data_dir / _name).write_text("{}", encoding="utf-8")
        (data_dir / "always_allow_events.jsonl").write_text(
            '{"event": "allow"}\n', encoding="utf-8")
        (data_dir / "disk_index_roots.json").write_text(
            '{"roots": []}', encoding="utf-8")
        # A live assistant.db (a valid, empty SQLite file — the
        # backup snapshots it via the sqlite backup API) and a
        # schedule record, so both are coverable too.
        import sqlite3 as _sqlite3
        _conn = _sqlite3.connect(str(data_dir / "assistant.db"))
        _conn.execute("CREATE TABLE IF NOT EXISTS meta (k TEXT)")
        _conn.commit()
        _conn.close()
        bk.save_schedule_record(str(data_dir),
                                bk.default_schedule_record())


class TestCoverage(unittest.TestCase):
    """D-16F-1 — the bundle covers what VYUK learned."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name) / "data"
        self.data_dir.mkdir()
        _seed_data_dir(self.data_dir)

    def tearDown(self):
        self._tmp.cleanup()

    def test_create_covers_playbooks_routines_timeline_watches(self):
        started = time.monotonic()
        out = str(self.data_dir / "backups" / "test.vyukbak")
        report = bk.create_backup(
            str(self.data_dir), {"theme": "dark"}, out,
            passphrase="test-passphrase")
        create_ms = (time.monotonic() - started) * 1000.0
        print("\n[phase16-16f] create_backup MEASURED (headless "
              "Linux, synthetic data): %.1f ms" % create_ms)
        for name in ("playbooks.json", "routines.json",
                     "timeline.jsonl", "watches.json",
                     "senses_timeline.jsonl", "disk_index.sqlite3",
                     "disk_index_roots.json",
                     "backup_schedule_v565.json"):
            self.assertIn(name, report["coverage_files"], name)
        self.assertEqual(report["coverage_missing"], [])
        check = bk.verify_bundle(out, passphrase="test-passphrase")
        self.assertTrue(check["ok"], check)
        manifest = check["manifest"]
        for name in report["coverage_files"]:
            self.assertIn(name, manifest["hashes"], name)

    def test_create_names_missing_coverage_files(self):
        (self.data_dir / "playbooks.json").unlink()
        (self.data_dir / "timeline.jsonl").unlink()
        out = str(self.data_dir / "backups" / "test.vyukbak")
        report = bk.create_backup(
            str(self.data_dir), {}, out, passphrase="test-passphrase")
        self.assertIn("playbooks.json", report["coverage_missing"])
        self.assertIn("timeline.jsonl", report["coverage_missing"])
        self.assertNotIn("playbooks.json", report["coverage_files"])

    def test_restore_brings_routine_and_lesson_back(self):
        out = str(self.data_dir / "backups" / "test.vyukbak")
        bk.create_backup(str(self.data_dir), {"theme": "dark"}, out,
                         passphrase="test-passphrase")
        # Live data changes after the backup: the routine is
        # re-taught differently, the playbook is edited.
        (self.data_dir / "routines.json").write_text(
            '[{"name": "something else"}]', encoding="utf-8")
        (self.data_dir / "playbooks.json").write_text(
            '[]', encoding="utf-8")
        target = Path(self._tmp.name) / "restored"
        target.mkdir()
        started = time.monotonic()
        report = bk.restore_bundle(out, str(target),
                                   passphrase="test-passphrase")
        restore_ms = (time.monotonic() - started) * 1000.0
        print("[phase16-16f] restore_bundle MEASURED (headless "
              "Linux, synthetic data): %.1f ms" % restore_ms)
        self.assertEqual(report["failed"], [], report)
        for name in ("playbooks.json", "routines.json",
                     "timeline.jsonl", "watches.json"):
            self.assertIn(name, report["coverage_restored"], name)
        self.assertEqual(
            json.loads((target / "routines.json").read_text(
                encoding="utf-8")),
            [{"name": "tidy downloads"}])
        self.assertEqual(
            json.loads((target / "playbooks.json").read_text(
                encoding="utf-8")),
            [{"name": "morning notes", "steps": []}])

    def test_restore_keeps_pre_restore_copies(self):
        out = str(self.data_dir / "backups" / "test.vyukbak")
        bk.create_backup(str(self.data_dir), {}, out,
                         passphrase="test-passphrase")
        target = Path(self._tmp.name) / "restored"
        target.mkdir()
        (target / "routines.json").write_text(
            '[{"name": "live version"}]', encoding="utf-8")
        report = bk.restore_bundle(out, str(target),
                                   passphrase="test-passphrase")
        self.assertEqual(report["failed"], [], report)
        copy = report["coverage_backups"].get("routines.json")
        self.assertIsNotNone(copy)
        self.assertTrue(os.path.isfile(copy), copy)
        self.assertIn(".pre-restore-", copy)
        self.assertEqual(
            json.loads(Path(copy).read_text(encoding="utf-8")),
            [{"name": "live version"}])

    def test_old_bundle_restores_with_coverage_missing(self):
        # A bundle made before the coverage fix holds no coverage
        # entries: restore reports them missing, never invented.
        old_dir = Path(self._tmp.name) / "old-data"
        old_dir.mkdir()
        _seed_data_dir(old_dir, with_coverage=False)
        out = str(self.data_dir / "backups" / "old.vyukbak")
        bk.create_backup(str(old_dir), {}, out,
                         passphrase="test-passphrase")
        target = Path(self._tmp.name) / "restored-old"
        target.mkdir()
        report = bk.restore_bundle(out, str(target),
                                   passphrase="test-passphrase")
        self.assertEqual(report["failed"], [], report)
        self.assertIn("playbooks.json", report["missing"])
        self.assertIn("routines.json", report["missing"])
        self.assertEqual(report["coverage_restored"], [])


class TestStatusAndLossCheck(unittest.TestCase):
    """D-16F-2 + D-16F-5 — quiet on success, loud on failure."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name) / "data"
        self.data_dir.mkdir()
        _seed_data_dir(self.data_dir)
        self._orig_data_dir = config.DATA_DIR
        config.DATA_DIR = self.data_dir
        tool_receipts.reset_default()

    def tearDown(self):
        config.DATA_DIR = self._orig_data_dir
        tool_receipts.reset_default()
        self._tmp.cleanup()

    def test_status_without_a_run_is_the_honest_line(self):
        self.assertFalse(_needs_confirmation("backup_run_status", {}))
        speech = _result(_call("backup_run_status", {}))
        self.assertIn("No backup has run yet", speech)
        self.assertIn("Backup passphrase", speech)
        self.assertIn("never pruned", speech)

    def test_status_names_last_run_next_due_and_failure(self):
        record = bk.default_schedule_record()
        record.update({
            "last_run": "2026-12-05T09:00:00Z",
            "next_due": "2026-12-12T09:00:00Z",
            "last_status": "failed",
            "last_failure": {"at": "2026-12-05T09:00:00Z",
                             "error": "disk full"},
            "total_runs": 3,
        })
        bk.save_schedule_record(str(self.data_dir), record)
        speech = _result(_call("backup_run_status", {}))
        self.assertIn("2026-12-05T09:00:00Z", speech)
        self.assertIn("2026-12-12T09:00:00Z", speech)
        self.assertIn("disk full", speech)

    def test_loss_check_all_present_and_verified(self):
        bk.set_backup_passphrase(str(self.data_dir), "test-passphrase")
        out = str(self.data_dir / "backups" / "test.vyukbak")
        bk.create_backup(str(self.data_dir), {}, out,
                         passphrase="test-passphrase")
        record = bk.default_schedule_record()
        record["last_run"] = "2026-12-05T09:00:00Z"
        bk.save_schedule_record(str(self.data_dir), record)
        started = time.monotonic()
        report = bk.loss_check(str(self.data_dir))
        loss_ms = (time.monotonic() - started) * 1000.0
        print("[phase16-16f] loss_check MEASURED (headless Linux, "
              "synthetic data): %.1f ms" % loss_ms)
        self.assertEqual(report["missing"], [], report)
        self.assertTrue(report["bundle_verified"])
        self.assertIn("Nothing is lost", report["sentence"])
        self.assertIn("File History", report["sentence"])

    def test_loss_check_names_a_missing_store(self):
        (self.data_dir / "routines.json").unlink()
        report = bk.loss_check(str(self.data_dir))
        self.assertIn("taught routines", report["missing"])
        self.assertIn("Yes", report["sentence"])
        self.assertIn("taught routines", report["sentence"])

    def test_loss_check_without_a_bundle_cannot_verify(self):
        report = bk.loss_check(str(self.data_dir))
        self.assertFalse(report["bundle_verified"])
        self.assertIn("no bundle", report["bundle_failure"])
        self.assertIn("could not be verified", report["sentence"])

    def test_voice_loss_check(self):
        self.assertFalse(_needs_confirmation("backup_loss_check", {}))
        speech = _result(_call("backup_loss_check", {}))
        self.assertIn("File History", speech)


class TestRecycleBinRestore(unittest.TestCase):
    """D-16F-4 — the Bin is the only honest recovery."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name) / "data"
        self.data_dir.mkdir()
        self._orig_data_dir = config.DATA_DIR
        config.DATA_DIR = self.data_dir
        tool_receipts.reset_default()

    def tearDown(self):
        config.DATA_DIR = self._orig_data_dir
        tool_receipts.reset_default()
        self._tmp.cleanup()

    def test_restore_finds_and_verifies_at_original_path(self):
        original = self.data_dir / "notes.txt"
        item = _FakeBinItem("notes.txt", str(original))
        shell = _FakeShell([item])
        speech = bk.restore_deleted_file("notes.txt", _shell=shell)
        self.assertIn("Restored 'notes.txt'", speech)
        self.assertIn(str(original), speech)
        self.assertTrue(item.restored)
        self.assertTrue(original.is_file())

    def test_restore_missing_file_refuses_honestly(self):
        shell = _FakeShell([])
        speech = bk.restore_deleted_file("gone.txt", _shell=shell)
        self.assertIn("couldn't find 'gone.txt'", speech)
        self.assertIn("can't get it back", speech)

    def test_restore_ambiguous_file_asks(self):
        first = _FakeBinItem("notes.txt",
                             str(self.data_dir / "a" / "notes.txt"))
        second = _FakeBinItem("notes.txt",
                              str(self.data_dir / "b" / "notes.txt"))
        shell = _FakeShell([first, second])
        speech = bk.restore_deleted_file("notes.txt", _shell=shell)
        self.assertIn("2 files", speech)
        self.assertIn("Tell me which one", speech)
        self.assertFalse(first.restored)
        self.assertFalse(second.restored)

    def test_restore_refuses_while_bin_is_being_emptied(self):
        item = _FakeBinItem("notes.txt",
                            str(self.data_dir / "notes.txt"))
        bk.recycle_bin_empty_started()
        try:
            speech = bk.restore_deleted_file(
                "notes.txt", _shell=_FakeShell([item]))
        finally:
            bk.recycle_bin_empty_finished()
        self.assertIn("being emptied", speech)
        self.assertFalse(item.restored)

    def test_restore_on_linux_without_a_shell_refuses(self):
        speech = bk.restore_deleted_file("notes.txt")
        self.assertIn("not Windows", speech)

    def test_voice_restore_is_confirm_gated(self):
        self.assertTrue(_needs_confirmation(
            "restore_deleted_file", {"name": "notes.txt"}))
        view = _confirmation_args(
            "restore_deleted_file", {"name": "notes.txt"})
        self.assertEqual(view, {"file": "notes.txt"})
        payload = _call("restore_deleted_file", {"name": "notes.txt"})
        self.assertEqual(payload.get("kind"), "not_confirmed")
        speech = _result(_call("restore_deleted_file",
                               {"name": "notes.txt"}, approve=True))
        self.assertIn("not Windows", speech)

    def test_classification(self):
        for name in ("backup_run_status", "backup_loss_check"):
            kind = classify_call(name, {})
            self.assertTrue(kind.is_read, name)
            self.assertFalse(kind.needs_confirmation, name)
        kind = classify_call("restore_deleted_file",
                             {"name": "notes.txt"})
        self.assertTrue(kind.needs_confirmation)
        from core.funnel.tool_classification import tool_tier
        self.assertEqual(
            tool_tier("restore_deleted_file",
                      {"name": "notes.txt"})[0], "T2")


class TestVoiceRestoreReuse(unittest.TestCase):
    """The plan's voice restore is my_data import (Phase 18) —
    no duplicate restore tool: prove it restores the coverage
    files too, and that a corrupt bundle applies nothing."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name) / "data"
        self.data_dir.mkdir()
        _seed_data_dir(self.data_dir)
        self._orig_data_dir = config.DATA_DIR
        config.DATA_DIR = self.data_dir
        tool_receipts.reset_default()
        bk.set_backup_passphrase(str(self.data_dir), "test-passphrase")

    def tearDown(self):
        config.DATA_DIR = self._orig_data_dir
        tool_receipts.reset_default()
        self._tmp.cleanup()

    def test_my_data_import_restores_a_taught_routine(self):
        report = bk.export_my_data(data_dir=str(self.data_dir))
        bundle = report["bundle"]
        (self.data_dir / "routines.json").write_text(
            '[{"name": "live version"}]', encoding="utf-8")
        imported = bk.import_my_data(bundle,
                                     data_dir=str(self.data_dir))
        self.assertEqual(imported["failed"], [], imported)
        self.assertIn("routines.json",
                      imported["coverage_restored"])
        self.assertEqual(
            json.loads((self.data_dir / "routines.json").read_text(
                encoding="utf-8")),
            [{"name": "tidy downloads"}])
        self.assertIn("previous data is kept", imported["sentence"])

    def test_corrupt_bundle_applies_nothing(self):
        report = bk.export_my_data(data_dir=str(self.data_dir))
        bundle = Path(report["bundle"])
        blob = bytearray(bundle.read_bytes())
        blob[len(blob) // 2] ^= 0xFF
        corrupt = Path(self._tmp.name) / "corrupt.vyukbak"
        corrupt.write_bytes(bytes(blob))
        with self.assertRaises(ValueError) as ctx:
            bk.import_my_data(str(corrupt),
                              data_dir=str(self.data_dir))
        self.assertIn("failed verification", str(ctx.exception))
        # The live routine is untouched: nothing was applied.
        self.assertEqual(
            json.loads((self.data_dir / "routines.json").read_text(
                encoding="utf-8")),
            [{"name": "tidy downloads"}])


if __name__ == "__main__":
    unittest.main()
