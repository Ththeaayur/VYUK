import datetime
import errno
import json
import os
import pathlib
import sqlite3
import sys
import tempfile
import time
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


class AtomicWriteTests(Base):
    def test_roundtrip_and_no_temp_left(self):
        target = self.dir / "store.json"
        store_base.atomic_write(target, b'{"a": 1}')
        self.assertEqual(target.read_bytes(), b'{"a": 1}')
        self.assertEqual(list(self.dir.glob(".tmp-*")), [])

    def test_kill_at_replace_leaves_original_and_no_temp(self):
        target = self.dir / "store.json"
        target.write_bytes(b"old-good")
        with mock.patch.object(
                store_base.os, "replace",
                side_effect=OSError(errno.ENOSPC, "disk full")):
            with self.assertRaises(OSError):
                store_base.atomic_write(target, b"new")
        self.assertEqual(target.read_bytes(), b"old-good")
        self.assertEqual(list(self.dir.glob(".tmp-*")), [])

    def test_disk_full_at_fsync_leaves_original(self):
        target = self.dir / "store.json"
        target.write_bytes(b"old-good")
        with mock.patch.object(
                store_base.os, "fsync",
                side_effect=OSError(errno.ENOSPC, "disk full")):
            with self.assertRaises(OSError):
                store_base.atomic_write(target, b"new")
        self.assertEqual(target.read_bytes(), b"old-good")

    def test_stale_temp_orphan_swept_fresh_one_kept(self):
        target = self.dir / "store.json"
        stale = self.dir / ".tmp-1-2-abcdef00-store.json"
        fresh = self.dir / ".tmp-1-2-abcdef01-store.json"
        stale.write_bytes(b"torn")
        fresh.write_bytes(b"live writer")
        old = time.time() - 7200
        os.utime(stale, (old, old))
        store_base.atomic_write(target, b"{}")
        self.assertFalse(stale.exists())
        self.assertTrue(fresh.exists())


class SaveJsonStoreTests(Base):
    def test_every_truncation_class_quarantines_exact_bytes(self):
        blob = json.dumps({"skills": [{"name": "a"}, {"name": "b"}]})
        for cut in (1, 5, len(blob) // 2, len(blob) - 1):
            with self.subTest(cut=cut):
                target = self.dir / "index.json"
                target.write_text(blob[:cut], encoding="utf-8")
                store_base.save_json_store(
                    target, {"skills": []}, expect=dict)
                kept = self.quarantines("index.json")
                self.assertEqual(len(kept), 1)
                self.assertEqual(
                    kept[0].read_text(encoding="utf-8"), blob[:cut])
                self.assertEqual(
                    json.loads(target.read_text(encoding="utf-8")),
                    {"skills": []})
                kept[0].unlink()

    def test_zero_byte_replaced_without_quarantine(self):
        target = self.dir / "index.json"
        target.write_bytes(b"")
        store_base.save_json_store(target, {"a": 1}, expect=dict)
        self.assertEqual(self.quarantines("index.json"), [])
        self.assertEqual(
            json.loads(target.read_text(encoding="utf-8")), {"a": 1})

    def test_wrong_shape_quarantined_valid_overwrite_not(self):
        target = self.dir / "index.json"
        target.write_text('["not", "a", "dict"]', encoding="utf-8")
        store_base.save_json_store(target, {"a": 1}, expect=dict)
        self.assertEqual(len(self.quarantines("index.json")), 1)
        store_base.save_json_store(target, {"a": 2}, expect=dict)
        self.assertEqual(len(self.quarantines("index.json")), 1)

    def test_quarantine_failure_refuses_and_preserves(self):
        target = self.dir / "index.json"
        target.write_text('{"torn": ', encoding="utf-8")
        with mock.patch.object(
                store_base, "quarantine_file", return_value=None):
            with self.assertRaises(OSError):
                store_base.save_json_store(
                    target, {"a": 1}, expect=dict)
        self.assertEqual(
            target.read_text(encoding="utf-8"), '{"torn": ')


class AppendLineTests(Base):
    def test_torn_tail_never_glues_next_record(self):
        target = self.dir / "events.jsonl"
        target.write_text(
            json.dumps({"n": 1}) + "\n" + '{"n": 2, "par',
            encoding="utf-8")
        store_base.append_line(target, json.dumps({"n": 3}))
        parsed = []
        for line in target.read_text(encoding="utf-8").splitlines():
            try:
                parsed.append(json.loads(line)["n"])
            except ValueError:
                pass
        self.assertEqual(parsed, [1, 3])

    def test_clean_file_gets_no_blank_line(self):
        target = self.dir / "events.jsonl"
        store_base.append_line(target, '{"n": 1}')
        store_base.append_line(target, '{"n": 2}')
        self.assertEqual(
            target.read_text(encoding="utf-8"),
            '{"n": 1}\n{"n": 2}\n')


class ReceiptsChaosTests(Base):
    def _store(self):
        from core.tool_receipts_store import ReceiptStore
        return ReceiptStore(self.dir / "receipts.jsonl")

    def test_torn_final_line_recovers_and_preserves_tail(self):
        store = self._store()
        store.record_attempt(tool="open_app", args={})
        path = self.dir / "receipts.jsonl"
        with open(path, "a", encoding="utf-8") as handle:
            handle.write('{"type":"outcome","receipt_id":"x","sta')
        recovered = self._store()
        recovered.record_attempt(tool="open_app", args={})
        torn = sorted(self.dir.glob("receipts.jsonl.torn-*"))
        self.assertEqual(len(torn), 1)
        self.assertIn(b'"sta', torn[0].read_bytes())
        lines = path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 2)
        for line in lines:
            self.assertEqual(json.loads(line)["type"], "attempt")

    def test_destroyed_store_single_partial_line_recovers(self):
        path = self.dir / "receipts.jsonl"
        path.write_bytes(b'{"type":"attempt","receipt_id":"x","to')
        self._store().record_attempt(tool="open_app", args={})
        sidecars = sorted(self.dir.glob("receipts.jsonl.torn-*"))
        self.assertEqual(len(sidecars), 1)
        self.assertEqual(
            sidecars[0].read_bytes(),
            b'{"type":"attempt","receipt_id":"x","to')
        lines = path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 1)
        self.assertEqual(json.loads(lines[0])["type"], "attempt")

    def test_middle_corruption_stays_loud(self):
        path = self.dir / "receipts.jsonl"
        good = json.dumps({"type": "attempt", "receipt_id": "a",
                           "tool": "t", "args": {}})
        path.write_text(good + "\n" + '{"broken"\n' + good + "\n",
                        encoding="utf-8")
        with self.assertRaises(ValueError):
            self._store().record_attempt(tool="open_app", args={})

    def test_terminated_corrupt_final_line_stays_loud(self):
        path = self.dir / "receipts.jsonl"
        good = json.dumps({"type": "attempt", "receipt_id": "a",
                           "tool": "t", "args": {}})
        path.write_text(good + "\n" + '{"broken"\n', encoding="utf-8")
        with self.assertRaises(ValueError):
            self._store().record_attempt(tool="open_app", args={})

    def test_valid_final_line_without_newline_not_glued(self):
        store = self._store()
        store.record_attempt(tool="open_app", args={})
        path = self.dir / "receipts.jsonl"
        raw = path.read_bytes()
        self.assertTrue(raw.endswith(b"\n"))
        path.write_bytes(raw.rstrip(b"\n"))
        self._store().record_attempt(tool="open_app", args={})
        lines = path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 2)
        for line in lines:
            json.loads(line)


class SqliteChaosTests(Base):
    def test_garbage_file_quarantined_store_reopens(self):
        from core.time_tracker import _TimeStore
        path = self.dir / "time.sqlite3"
        path.write_bytes(b"not a database at all........")
        store = _TimeStore(path)
        self.assertEqual(store.project_list(), [])
        kept = self.quarantines("time.sqlite3")
        self.assertEqual(len(kept), 1)
        self.assertEqual(
            kept[0].read_bytes(), b"not a database at all........")

    def test_truncated_header_quarantined(self):
        path = self.dir / "s.sqlite3"
        path.write_bytes(b"SQLite format 3\x00" + b"\x00" * 20)
        conn = store_base.connect(
            str(path), pragmas=("PRAGMA journal_mode=WAL",))
        conn.execute("CREATE TABLE t (x INTEGER)")
        conn.commit()
        conn.close()
        self.assertEqual(len(self.quarantines("s.sqlite3")), 1)

    def test_zero_byte_is_a_fresh_store(self):
        path = self.dir / "s.sqlite3"
        path.write_bytes(b"")
        conn = store_base.connect(str(path))
        conn.execute("CREATE TABLE t (x INTEGER)")
        conn.commit()
        conn.close()
        self.assertEqual(self.quarantines("s.sqlite3"), [])

    def test_half_truncated_real_db_recovers_with_quarantine(self):
        path = self.dir / "s.sqlite3"
        conn = store_base.connect(
            str(path), pragmas=("PRAGMA journal_mode=WAL",))
        conn.execute("CREATE TABLE t (x TEXT)")
        for i in range(200):
            conn.execute("INSERT INTO t VALUES (?)", ("row-%d" % i,))
        conn.commit()
        conn.close()
        for suffix in ("-wal", "-shm"):
            sidecar = pathlib.Path(str(path) + suffix)
            if sidecar.exists():
                sidecar.unlink()
        blob = path.read_bytes()
        path.write_bytes(blob[:len(blob) // 3])
        conn = store_base.connect(
            str(path), pragmas=("PRAGMA journal_mode=WAL",))
        try:
            conn.execute("CREATE TABLE IF NOT EXISTS t (x TEXT)")
            conn.commit()
            rows = conn.execute("SELECT COUNT(*) FROM t").fetchone()[0]
        finally:
            conn.close()
        self.assertGreaterEqual(rows, 0)
        self.assertEqual(len(self.quarantines("s.sqlite3")), 1)

    def test_wal_leftover_recovers_committed_rows(self):
        path = self.dir / "s.sqlite3"
        conn = sqlite3.connect(str(path))
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE t (x TEXT)")
        conn.execute("INSERT INTO t VALUES ('kept')")
        conn.commit()
        conn.close()
        conn = store_base.connect(
            str(path), pragmas=("PRAGMA journal_mode=WAL",))
        rows = conn.execute("SELECT x FROM t").fetchall()
        conn.close()
        self.assertEqual(rows, [("kept",)])
        self.assertEqual(self.quarantines("s.sqlite3"), [])

    def test_locked_database_never_quarantined(self):
        path = self.dir / "s.sqlite3"
        holder = sqlite3.connect(str(path), timeout=0.1)
        holder.execute("CREATE TABLE t (x TEXT)")
        holder.commit()
        holder.execute("BEGIN EXCLUSIVE")
        holder.execute("INSERT INTO t VALUES ('a')")
        try:
            with self.assertRaises(sqlite3.DatabaseError):
                conn = store_base.connect(
                    str(path), timeout=0.1,
                    pragmas=("PRAGMA journal_mode=WAL",))
                conn.execute("CREATE TABLE IF NOT EXISTS u (y TEXT)")
                conn.close()
        finally:
            holder.rollback()
            holder.close()
        self.assertEqual(self.quarantines("s.sqlite3"), [])
        self.assertTrue(path.exists())


class JsonStoreChaosTests(Base):
    def _torn(self, path, obj):
        blob = json.dumps(obj)
        path.write_text(blob[:len(blob) // 2], encoding="utf-8")
        return blob[:len(blob) // 2]

    def test_fhir_torn_store_preserved_not_wiped(self):
        from core.health.health import FhirStore
        path = self.dir / "fhir.json"
        store = FhirStore(path)
        store.add({"resourceType": "Observation", "id": "1"})
        torn = self._torn(
            path, [{"resourceType": "Observation", "id": "1"}])
        self.assertTrue(
            store.add({"resourceType": "Observation", "id": "2"})["ok"])
        kept = self.quarantines("fhir.json")
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0].read_text(encoding="utf-8"), torn)

    def test_matrix_book_torn_preserved(self):
        from core.distribution_hardening import MatrixBook
        path = self.dir / "book.json"
        book = MatrixBook(str(path))
        book.record("r1", "pass", source="owner")
        torn = self._torn(path, [{"row": "r1"}])
        self.assertTrue(book.record("r2", "pass", source="owner")["recorded"])
        kept = self.quarantines("book.json")
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0].read_text(encoding="utf-8"), torn)

    def test_personal_skills_index_torn_preserved(self):
        from core.personal_skills import PersonalLibrary
        library = PersonalLibrary(self.dir / "skills")
        library._save_index([{"name": "a", "state": "admitted"}])
        torn = self._torn(
            library.index_path, {"skills": [{"name": "a"}]})
        library._upsert_entry({"name": "b", "state": "draft"})
        kept = sorted((self.dir / "skills").glob("index.json.corrupt-*"))
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0].read_text(encoding="utf-8"), torn)
        names = [e["name"] for e in library._load_index()]
        self.assertEqual(names, ["b"])

    def test_disk_index_roots_torn_preserved(self):
        from core import disk_index
        path = self.dir / "roots.json"
        torn = self._torn(path, ["/home/user/docs"])
        with mock.patch.object(
                disk_index, "_roots_path", return_value=path):
            disk_index._save_roots(["/home/user/music"])
        kept = self.quarantines("roots.json")
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0].read_text(encoding="utf-8"), torn)

    def test_price_watch_torn_preserved(self):
        from core import skills_web6_watch as watch
        with mock.patch.object(watch, "DATA_DIR", self.dir):
            self.assertTrue(watch._save_prices({"a": {"target": 5}}))
            path = watch._price_path()
            torn = self._torn(path, {"a": {"target": 5}})
            self.assertEqual(watch._load_prices(), {})
            self.assertTrue(watch._save_prices({"b": {"target": 9}}))
        kept = sorted(self.dir.glob(path.name + ".corrupt-*"))
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0].read_text(encoding="utf-8"), torn)

    def test_room_calibration_torn_preserved(self):
        from core.room_calibration import RoomProfile, RoomProfileStore
        path = self.dir / "room.json"
        torn = self._torn(path, {"mic1": {"gain": 2}})
        store = RoomProfileStore(file_path=str(path))
        store.put(RoomProfile(device_id="mic1"))
        self.assertTrue(store.save())
        kept = self.quarantines("room.json")
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0].read_text(encoding="utf-8"), torn)

    def test_terms_torn_acceptance_preserved_and_reasked(self):
        from core import terms
        terms.record_acceptance(str(self.dir))
        path = pathlib.Path(terms.acceptance_path(str(self.dir)))
        torn = self._torn(path, {"terms_version": 1})
        self.assertIsNone(terms.get_acceptance(str(self.dir)))
        terms.record_acceptance(str(self.dir))
        kept = sorted(self.dir.glob(path.name + ".corrupt-*"))
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0].read_text(encoding="utf-8"), torn)

    def test_hands_free_torn_mode_preserved(self):
        from core import hands_free
        path = self.dir / "mode.json"
        torn = self._torn(path, {"hands_free": True})
        state = hands_free.HandsFreeState()
        self.assertTrue(hands_free.save_mode(state, path=path))
        kept = self.quarantines("mode.json")
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0].read_text(encoding="utf-8"), torn)

    def test_backup_schedule_record_torn_preserved(self):
        from core import backup
        record = backup.save_schedule_record(
            str(self.dir), {"interval_seconds": 60})
        path = pathlib.Path(record)
        torn = self._torn(path, {"interval_seconds": 60})
        backup.save_schedule_record(
            str(self.dir), {"interval_seconds": 120})
        kept = sorted(self.dir.glob(path.name + ".corrupt-*"))
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0].read_text(encoding="utf-8"), torn)

    def test_safemode_reset_kill_at_replace_keeps_original(self):
        from core import safemode
        path = self.dir / "settings.json"
        path.write_text('{"mine": true}', encoding="utf-8")
        real_replace = store_base.os.replace
        calls = []

        def fail_second_replace(src, dst):
            calls.append(dst)
            if len(calls) > 1:
                raise OSError(errno.ENOSPC, "disk full")
            return real_replace(src, dst)

        with mock.patch.object(
                store_base.os, "replace",
                side_effect=fail_second_replace):
            result = safemode.reset_settings(
                str(path), {"default": True})
        self.assertFalse(result["ok"])
        self.assertEqual(
            path.read_text(encoding="utf-8"), '{"mine": true}')
        self.assertIsNotNone(result["backup_path"])


class AppendStoreChaosTests(Base):
    def test_always_allow_torn_tail_keeps_next_event(self):
        from core import always_allow
        path = self.dir / "events.jsonl"
        path.write_text(
            json.dumps({"subject": "a", "action": "granted"}) + "\n"
            + '{"subject": "b", "act', encoding="utf-8")
        with mock.patch.object(
                always_allow, "_events_path", return_value=path):
            self.assertTrue(always_allow.record_event(
                subject="c", action="granted", how="Settings"))
            subjects = [e["subject"]
                        for e in always_allow.read_events()]
        self.assertEqual(subjects, ["a", "c"])

    def test_milestones_torn_tail_keeps_next_event(self):
        from core import milestones
        path = self.dir / "milestones.jsonl"
        path.write_text(
            json.dumps({"event": "first"}) + "\n" + '{"event": "sec',
            encoding="utf-8")
        with mock.patch.object(milestones, "_path", return_value=path):
            self.assertTrue(milestones.record("third"))
            events = [e["event"] for e in milestones.read_events()]
        self.assertEqual(events, ["first", "third"])

    def test_senses_timeline_torn_tail_and_atomic_compact(self):
        from core import senses_log
        senses_log.append_timeline_event(
            "watcher", "one", data_dir=str(self.dir))
        path = senses_log._timeline_path(str(self.dir))
        with open(path, "a", encoding="utf-8") as handle:
            handle.write('{"ts": "2026-01-01", "kind": "wat')
        senses_log.append_timeline_event(
            "watcher", "two", data_dir=str(self.dir))
        rows = senses_log.read_timeline(
            datetime.date(2000, 1, 1), datetime.date(2999, 1, 1),
            data_dir=str(self.dir))
        messages = [r.get("message") for r in rows]
        self.assertIn("one", messages)
        self.assertIn("two", messages)

    def test_dv_serial_torn_line_skipped_not_crash(self):
        from core.dv_serial_v577 import TimestampedLog
        path = self.dir / "serial.jsonl"
        log = TimestampedLog(str(path))
        log.record("open", {"port": "COM1"})
        with open(path, "a", encoding="utf-8") as handle:
            handle.write('{"ts": 1, "kind": "rea')
        log.record("close", {})
        kinds = [e["kind"] for e in log.entries()]
        self.assertEqual(kinds, ["open", "close"])


if __name__ == "__main__":
    unittest.main()
