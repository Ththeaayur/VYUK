import errno
import json
import os
import pathlib
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import store_base


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def quarantines(self, name):
        return sorted(self.dir.glob(name + ".corrupt-*"))

    def make_db(self, name="s.sqlite3", rows=500):
        path = self.dir / name
        conn = sqlite3.connect(str(path))
        conn.execute("CREATE TABLE t (x TEXT)")
        for i in range(rows):
            conn.execute("INSERT INTO t VALUES (?)", ("row-%d" % i,))
        conn.commit()
        conn.close()
        return path


class SaveJsonStoreRecoveryTests(Base):
    def test_unserializable_new_value_keeps_corrupt_predecessor(self):
        target = self.dir / "a.json"
        target.write_text('{"x": torn', encoding="utf-8")
        with self.assertRaises(TypeError):
            store_base.save_json_store(target, {"bad": object()})
        self.assertEqual(target.read_text(encoding="utf-8"), '{"x": torn')
        self.assertEqual(self.quarantines("a.json"), [])

    def test_unserializable_new_value_keeps_wrong_shape_predecessor(self):
        target = self.dir / "a.json"
        target.write_text("[1, 2, 3]", encoding="utf-8")
        with self.assertRaises(TypeError):
            store_base.save_json_store(
                target, {"bad": object()}, expect=dict)
        self.assertEqual(target.read_text(encoding="utf-8"), "[1, 2, 3]")
        self.assertEqual(self.quarantines("a.json"), [])

    def test_circular_new_value_keeps_valid_predecessor(self):
        target = self.dir / "a.json"
        target.write_text('{"y": 1}', encoding="utf-8")
        circ = {}
        circ["self"] = circ
        with self.assertRaises(ValueError):
            store_base.save_json_store(target, circ)
        self.assertEqual(target.read_text(encoding="utf-8"), '{"y": 1}')

    def test_unreadable_predecessor_refuses_overwrite(self):
        target = self.dir / "a.json"
        target.write_text('{"keep": true}', encoding="utf-8")
        real_read = pathlib.Path.read_bytes

        def denied(self_path):
            if self_path == target:
                raise PermissionError(errno.EACCES, "denied")
            return real_read(self_path)

        with mock.patch.object(pathlib.Path, "read_bytes", denied):
            with self.assertRaises(OSError) as ctx:
                store_base.save_json_store(target, {"new": 1})
        self.assertIn("refusing to overwrite", str(ctx.exception))
        self.assertEqual(
            target.read_text(encoding="utf-8"), '{"keep": true}')
        self.assertEqual(self.quarantines("a.json"), [])

    def test_disk_full_during_save_keeps_original(self):
        target = self.dir / "a.json"
        target.write_text('{"keep": true}', encoding="utf-8")
        with mock.patch.object(
                store_base.os, "fsync",
                side_effect=OSError(errno.ENOSPC, "No space left")):
            with self.assertRaises(OSError):
                store_base.save_json_store(target, {"new": 1})
        self.assertEqual(
            target.read_text(encoding="utf-8"), '{"keep": true}')
        self.assertEqual(
            [p.name for p in self.dir.iterdir()
             if p.name.startswith(".tmp-")], [])


class AtomicWriteShapeTests(Base):
    def test_non_bytes_data_refuses_before_touching_disk(self):
        target = self.dir / "a.bin"
        for bad in (123, None, 1.5, {"a": 1}, ["x"]):
            with self.assertRaises(TypeError):
                store_base.atomic_write(target, bad)
        self.assertFalse(target.exists())
        self.assertEqual(list(self.dir.iterdir()), [])

    def test_bytes_like_data_still_writes(self):
        target = self.dir / "a.bin"
        store_base.atomic_write(target, bytearray(b"hi"))
        self.assertEqual(target.read_bytes(), b"hi")
        store_base.atomic_write(target, memoryview(b"yo"))
        self.assertEqual(target.read_bytes(), b"yo")


class AppendLineShapeTests(Base):
    def test_embedded_newline_refuses_and_writes_nothing(self):
        target = self.dir / "log.jsonl"
        store_base.append_line(target, json.dumps({"n": 1}))
        with self.assertRaises(ValueError):
            store_base.append_line(
                target, '{"n": 2}\n{"forged": true}')
        lines = target.read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines, ['{"n": 1}'])

    def test_blank_and_non_string_lines_refuse(self):
        target = self.dir / "log.jsonl"
        for bad in ("", "   ", "\n", '{"n": 1}\n\n'):
            with self.assertRaises(ValueError):
                store_base.append_line(target, bad)
        for bad in (123, None, b'{"n": 1}'):
            with self.assertRaises(TypeError):
                store_base.append_line(target, bad)
        self.assertFalse(target.exists())

    def test_single_trailing_newline_still_appends(self):
        target = self.dir / "log.jsonl"
        store_base.append_line(target, '{"n": 1}\n')
        store_base.append_line(target, '{"n": 2}')
        self.assertEqual(
            target.read_text(encoding="utf-8").splitlines(),
            ['{"n": 1}', '{"n": 2}'])


class SqliteConnectRecoveryTests(Base):
    def test_truncated_db_without_pragmas_recovers(self):
        path = self.make_db()
        blob = path.read_bytes()
        path.write_bytes(blob[:len(blob) // 3])
        conn = store_base.connect(str(path))
        try:
            conn.execute("CREATE TABLE IF NOT EXISTS t (x TEXT)")
            conn.commit()
            rows = conn.execute("SELECT COUNT(*) FROM t").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(rows, 0)
        self.assertEqual(len(self.quarantines("s.sqlite3")), 1)
        self.assertEqual(
            self.quarantines("s.sqlite3")[0].read_bytes(),
            blob[:len(blob) // 3])

    def test_slightly_truncated_db_recovers(self):
        path = self.make_db()
        blob = path.read_bytes()
        path.write_bytes(blob[:int(len(blob) * 0.9)])
        conn = store_base.connect(str(path))
        try:
            conn.execute("CREATE TABLE IF NOT EXISTS t (x TEXT)")
            conn.commit()
        finally:
            conn.close()
        self.assertEqual(len(self.quarantines("s.sqlite3")), 1)

    def test_garbage_after_valid_header_recovers(self):
        path = self.make_db()
        blob = path.read_bytes()
        path.write_bytes(blob[:100] + os.urandom(len(blob) - 100))
        conn = store_base.connect(str(path))
        try:
            conn.execute("CREATE TABLE IF NOT EXISTS t (x TEXT)")
            conn.commit()
        finally:
            conn.close()
        self.assertEqual(len(self.quarantines("s.sqlite3")), 1)

    def test_healthy_db_not_quarantined_by_probe(self):
        path = self.make_db(rows=10)
        conn = store_base.connect(str(path))
        try:
            rows = conn.execute("SELECT COUNT(*) FROM t").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(rows, 10)
        self.assertEqual(self.quarantines("s.sqlite3"), [])

    def test_wal_db_with_live_sidecar_not_quarantined(self):
        path = self.dir / "w.sqlite3"
        conn = sqlite3.connect(str(path))
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE t (x TEXT)")
        for i in range(200):
            conn.execute("INSERT INTO t VALUES (?)", ("row-%d" % i,))
        conn.commit()
        conn2 = store_base.connect(str(path))
        try:
            rows = conn2.execute(
                "SELECT COUNT(*) FROM t").fetchone()[0]
        finally:
            conn2.close()
            conn.close()
        self.assertEqual(rows, 200)
        self.assertEqual(self.quarantines("w.sqlite3"), [])

    def test_locked_db_without_pragmas_never_quarantined(self):
        path = self.make_db(rows=5)
        holder = sqlite3.connect(str(path), timeout=0.1)
        holder.execute("BEGIN EXCLUSIVE")
        holder.execute("INSERT INTO t VALUES ('a')")
        try:
            with self.assertRaises(sqlite3.DatabaseError):
                store_base.connect(str(path), timeout=0.1)
        finally:
            holder.rollback()
            holder.close()
        self.assertEqual(self.quarantines("s.sqlite3"), [])
        self.assertTrue(path.exists())


if __name__ == "__main__":
    unittest.main()


class TornFirstReceiptTests(Base):
    def test_torn_only_line_recovers_instead_of_bricking(self):
        from core.tool_receipts_store import ReceiptStore

        path = self.dir / "tool_receipts.jsonl"
        path.write_bytes(b'{"type": "attempt", "receipt_id": "r1", "to')
        store = ReceiptStore(path)
        self.assertEqual(store.attempts(), [])
        sidecars = sorted(self.dir.glob("tool_receipts.jsonl.torn-*"))
        self.assertEqual(len(sidecars), 1)
        self.assertIn(b'"receipt_id": "r1"', sidecars[0].read_bytes())
        self.assertEqual(path.read_bytes(), b"")


class CorruptStoreRecoveryTests(Base):
    def _garbage(self, name):
        path = self.dir / name
        path.write_bytes(b"not a database at all" * 40)
        return path

    def test_effect_ledger_recovers_from_garbage(self):
        from core.resilience.resilience_durability import EffectLedger

        path = self._garbage("rl_effects.sqlite3")
        ledger = EffectLedger(str(path))
        self.assertEqual(ledger.claim_effect("k1"), {"claimed": True})
        self.assertEqual(len(self.quarantines("rl_effects.sqlite3")), 1)

    def test_outbox_recovers_from_garbage(self):
        from core.resilience.resilience_outbox import Outbox

        path = self._garbage("outbox.sqlite3")
        outbox = Outbox(str(path))
        entry_id = outbox.enqueue({"kind": "note"})
        self.assertIsInstance(entry_id, int)
        self.assertEqual(len(self.quarantines("outbox.sqlite3")), 1)

    def test_checkpoint_store_recovers_from_garbage(self):
        from core.resilience.resilience_power import CheckpointStore

        path = self._garbage("checkpoints.sqlite3")
        store = CheckpointStore(str(path))
        store.save_checkpoint("k", {"v": 1})
        self.assertEqual(len(self.quarantines("checkpoints.sqlite3")), 1)

    def test_knowledge_pack_recovers_from_garbage(self):
        from core.resilience.resilience_offline import KnowledgePack

        path = self._garbage("pack.sqlite3")
        pack = KnowledgePack(str(path))
        pack.add_doc("d1", "Title", "body text")
        self.assertEqual(len(self.quarantines("pack.sqlite3")), 1)

    def test_cost_ledger_stays_fail_closed_on_garbage(self):
        from core.cost_ledger import CostLedger

        path = self._garbage("cost_ledger.sqlite3")
        ledger = CostLedger(db_path=path)
        with self.assertRaises(sqlite3.DatabaseError):
            ledger._connect()
        self.assertEqual(len(self.quarantines("cost_ledger.sqlite3")), 0)
        self.assertTrue(path.read_bytes().startswith(b"not a database"))

    def test_job_store_recovers_from_garbage(self):
        from core.desktop import job_scheduler

        path = self._garbage("scheduled_jobs.sqlite3")
        self.assertEqual(job_scheduler._read_missed(str(path)), [])
        self.assertEqual(
            len(self.quarantines("scheduled_jobs.sqlite3")), 1)

    def test_dagflow_store_recovers_from_garbage(self):
        from core import dagflow

        path = self._garbage("dagflow.sqlite3")
        conn = dagflow._connect(path)
        conn.close()
        self.assertEqual(len(self.quarantines("dagflow.sqlite3")), 1)

    def test_rights_ledger_recovers_from_garbage(self):
        from core import creative_rights_ledger

        path = self._garbage("rights.sqlite3")
        conn = creative_rights_ledger._connect(str(path))
        conn.close()
        self.assertEqual(len(self.quarantines("rights.sqlite3")), 1)


class PinLockoutPersistenceTests(Base):
    def test_lock_holds_when_attempts_file_unwritable(self):
        from core import voice_pin

        data_dir = str(self.dir)
        voice_pin.set_voice_pin(data_dir, "2468")
        with mock.patch.object(
                voice_pin.os, "replace",
                side_effect=OSError(errno.ENOSPC, "No space left")):
            for _ in range(3):
                self.assertFalse(
                    voice_pin.check_voice_pin(data_dir, "9999"))
        self.assertGreater(
            voice_pin.pin_lock_seconds_remaining(data_dir), 0)
        self.assertFalse(voice_pin.check_voice_pin(data_dir, "2468"))


class FeedbackJsonlRecoveryTests(Base):
    def test_torn_utf8_tail_keeps_pending_reports(self):
        from core import feedback_report

        path = self.dir / "feedback_reports.jsonl"
        report = feedback_report.build_feedback_report(
            "wrong", "general")
        self.assertTrue(feedback_report.record_pending_report(
            report, path=path))
        with open(path, "ab") as handle:
            handle.write(b'{"kind": "feedback", "note": "\xff\xfe torn')
        self.assertEqual(
            len(feedback_report.pending_reports(path=path)), 1)
        self.assertTrue(feedback_report.record_pending_report(
            report, path=path))
        self.assertEqual(
            len(feedback_report.pending_reports(path=path)), 2)


class SensesTimelineRecoveryTests(Base):
    def test_non_object_line_does_not_block_compaction(self):
        from core import senses_log

        path = self.dir / "timeline.jsonl"
        import datetime

        recent = datetime.datetime.now().isoformat(timespec="seconds")
        path.write_text(
            "123\n"
            + json.dumps({"ts": recent, "kind": "note"}) + "\n",
            encoding="utf-8")
        result = senses_log.compact_timeline(data_dir=str(self.dir))
        self.assertEqual(result, {"kept": 1, "dropped": 1})


class PersonalSkillOrphanTests(Base):
    def test_orphan_dir_from_killed_create_recovers(self):
        from core.personal_skills import PersonalLibrary

        root = self.dir / "skills"
        orphan = root / "morning-brief"
        orphan.mkdir(parents=True)
        (orphan / "SKILL.md").write_text("torn", encoding="utf-8")
        skills = PersonalLibrary(root)
        entry = skills.create_draft(
            "morning-brief", ["read the calendar"])
        self.assertEqual(entry["state"], "draft")
        self.assertIn(
            "read the calendar",
            (orphan / "SKILL.md").read_text(encoding="utf-8"))

    def test_foreign_folder_refuses_with_remedy_named(self):
        from core.personal_skills import PersonalLibrary

        root = self.dir / "skills"
        foreign = root / "morning-brief"
        foreign.mkdir(parents=True)
        (foreign / "notes.txt").write_text("mine", encoding="utf-8")
        skills = PersonalLibrary(root)
        with self.assertRaises(ValueError) as ctx:
            skills.create_draft("morning-brief", ["read the calendar"])
        self.assertIn("not a recorded skill", str(ctx.exception))
        self.assertEqual(
            (foreign / "notes.txt").read_text(encoding="utf-8"), "mine")


class UpdaterRecoveryNoticeTests(Base):
    def test_missing_backup_recovery_writes_startup_notice(self):
        from core.health import updater_apply

        journal = {"version": "1.0.1", "from_version": "1.0.0",
                   "phase": "swapping", "backup_dir": "nope",
                   "inventory": []}
        with mock.patch.object(
                updater_apply, "_data_dir", return_value=self.dir), \
                mock.patch.object(
                    updater_apply, "_package_root",
                    return_value=self.dir), \
                mock.patch.object(
                    updater_apply, "write_startup_notice") as notice:
            result = updater_apply._recover_interrupted(journal)
        self.assertEqual(result["state"], "error")
        notice.assert_called_once()
        self.assertIn("mixed-version", notice.call_args[0][0])

    def test_unreadable_journal_writes_startup_notice(self):
        from core.health import updater_apply

        journal_path = self.dir / updater_apply._JOURNAL_NAME
        journal_path.write_text("{torn", encoding="utf-8")
        with mock.patch.object(
                updater_apply, "_data_dir", return_value=self.dir), \
                mock.patch.object(
                    updater_apply, "_frozen_windows",
                    return_value=False), \
                mock.patch.object(
                    updater_apply, "write_startup_notice") as notice:
            result = updater_apply._apply_staged()
        self.assertEqual(result["state"], "error")
        notice.assert_called_once()
        self.assertIn("unreadable", notice.call_args[0][0])
        self.assertTrue(journal_path.exists())


class SocialAttemptRecoveryTests(Base):
    def test_unresolved_attempt_detected_from_receipts(self):
        from core import social_send

        receipts = [
            {"data": {"draft_id": "d1", "outcome": "send_attempted"}},
            {"data": {"draft_id": "d2", "outcome": "done"}},
        ]
        with mock.patch.object(
                social_send, "_receipts", return_value=receipts):
            self.assertTrue(social_send._attempt_unresolved("d1"))
            self.assertFalse(social_send._attempt_unresolved("d2"))
            self.assertFalse(social_send._attempt_unresolved("d3"))

    def test_resolved_attempt_is_not_unresolved(self):
        from core import social_send

        receipts = [
            {"data": {"draft_id": "d1", "outcome": "done"}},
            {"data": {"draft_id": "d1", "outcome": "send_attempted"}},
        ]
        with mock.patch.object(
                social_send, "_receipts", return_value=receipts):
            self.assertFalse(social_send._attempt_unresolved("d1"))


class SendToInboxRecoveryTests(Base):
    def test_stale_entries_expire_fresh_ones_collect(self):
        import time

        from core import file_qa

        inbox = self.dir / "send_to_inbox.json"
        now = time.time()
        inbox.write_text(json.dumps([
            {"path": "/old.txt", "ts": now - 7200},
            {"path": "/new.txt", "ts": now},
        ]), encoding="utf-8")
        with mock.patch.object(
                file_qa, "_data_dir", return_value=str(self.dir)):
            self.assertEqual(
                file_qa.collect_send_to_inbox(), ["/new.txt"])

    def test_corrupt_inbox_quarantined_not_reset_over(self):
        from core import file_qa

        inbox = self.dir / "send_to_inbox.json"
        inbox.write_text("{torn", encoding="utf-8")
        with mock.patch.object(
                file_qa, "_data_dir", return_value=str(self.dir)):
            result = file_qa.deliver_to_running_instance(["/a.txt"])
            self.assertTrue(result["delivered"])
            self.assertEqual(
                file_qa.collect_send_to_inbox(), ["/a.txt"])
        self.assertEqual(
            len(self.quarantines("send_to_inbox.json")), 1)
