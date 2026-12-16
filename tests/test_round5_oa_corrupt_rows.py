import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

from core import store_base


def corrupt(db_path, sql, params=()):
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(sql, params)
        conn.commit()
    finally:
        conn.close()


class LoaderTests(unittest.TestCase):
    def test_load_row_json_names_corruption(self):
        with self.assertRaises(store_base.CorruptRowError) as ctx:
            store_base.load_row_json("{bad", "erp event payload")
        self.assertIn("corrupt erp event payload", str(ctx.exception))
        with self.assertRaises(store_base.CorruptRowError):
            store_base.load_row_json("[1]", "folio", expect=dict)
        self.assertEqual(
            store_base.try_load_row_json("{bad", "fallback"), "fallback")
        marker = store_base.load_event_payload("{bad")
        self.assertTrue(marker["unreadable"])


class LedgerCorruptTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def test_erp_invoice_translations_vehicle_verify(self):
        from core.erp import _ErpStore, erp
        from core.invoice import _InvoiceStore
        from core.translations import _TranslationsStore, _handler
        from core.vehicle_routes import _RPStore, vehicle_routes

        erp_store = _ErpStore(self.dir / "erp.db")
        self.assertTrue(erp_store.append_event("x", {"a": 1}))
        corrupt(self.dir / "erp.db",
                "UPDATE events SET payload = '{bad'")
        self.assertFalse(erp_store.verify_chain())
        self.assertIn("does NOT verify", erp(
            action="events", kind="verify", _store=erp_store))
        self.assertIn("does NOT verify", erp(
            action="status", _store=erp_store))

        inv = _InvoiceStore(self.dir / "inv.db")
        self.assertTrue(inv.append_event("x", {"a": 1}))
        corrupt(self.dir / "inv.db",
                "UPDATE events SET payload = '{bad'")
        self.assertEqual(inv.verify_chain(), (False, 1))

        tr = _TranslationsStore(self.dir / "tr.db")
        self.assertTrue(tr.append_event("x", {"a": 1}))
        corrupt(self.dir / "tr.db",
                "UPDATE events SET payload = '{bad'")
        self.assertEqual(tr.verify_chain(), (False, 1))
        listed = _handler(action="events", kind="list", _store=tr)
        self.assertEqual(listed["status"], "ok")
        self.assertTrue(listed["events"][0]["payload"]["unreadable"])

        vr = _RPStore(self.dir / "vr.db")
        self.assertTrue(vr.append_event("plan", {"a": 1}))
        corrupt(self.dir / "vr.db",
                "UPDATE events SET payload = '{bad'")
        self.assertFalse(vr.verify_chain())
        listed = vehicle_routes(action="events", mode="list", _store=vr)
        self.assertTrue(listed["events"][0]["payload"]["unreadable"])

    def test_deals_filament_events_list_marker(self):
        from core.deals import _DealsStore, _handler as deals_handler
        from core.filament import _FilamentStore, _handler as fil_handler

        deals = _DealsStore(self.dir / "deals.db")
        with deals._connect() as conn:
            deals._append_event_locked(conn, "x", {"a": 1})
            conn.commit()
        corrupt(self.dir / "deals.db",
                "UPDATE events SET payload = '{bad'")
        self.assertEqual(deals.verify_chain(), (False, 1))
        listed = deals_handler(action="events", kind="list",
                               _store=deals)
        self.assertTrue(listed["events"][0]["payload"]["unreadable"])

        fil = _FilamentStore(self.dir / "fil.db")
        with fil._connect() as conn:
            fil._append_event_locked(conn, "x", {"a": 1})
            conn.commit()
        corrupt(self.dir / "fil.db",
                "UPDATE events SET payload = '{bad'")
        self.assertEqual(fil.verify_chain(), (False, 1))
        listed = fil_handler(action="events", kind="list", _store=fil)
        self.assertTrue(listed["events"][0]["payload"]["unreadable"])

    def test_optimise_ta_time_tracker(self):
        from core.optimise import _OptStore, optimise
        from core.technical_analysis import _TaStore
        from core.time_tracker import _TimeStore

        opt = _OptStore(self.dir / "opt.db")
        self.assertTrue(opt.append_event(
            "tsp", {"summary": "tsp done"}))
        corrupt(self.dir / "opt.db",
                "UPDATE events SET payload = '{bad'")
        self.assertFalse(opt.verify_chain())
        out = optimise(action="events", _store=opt)
        self.assertIn("corrupt event payload", out)
        out = optimise(action="status", detail="full", _store=opt)
        self.assertIn("does NOT verify", out)

        ta = _TaStore(self.dir / "ta.db")
        added = ta.dataset_add("d1", [{"date": "2026-01-01",
                                       "close": 1.0}])
        self.assertEqual(added["rows"], 1)
        self.assertTrue(ta.append_event("x", {"a": 1}))
        corrupt(self.dir / "ta.db",
                "UPDATE datasets SET candles = '{bad'")
        corrupt(self.dir / "ta.db",
                "UPDATE events SET payload = '{bad'")
        self.assertFalse(ta.verify_chain())
        self.assertTrue(ta.dataset_list()[0]["corrupt"])
        got = ta.dataset_get(added["id"])
        self.assertTrue(got["corrupt"])
        self.assertIn("corrupt", got["error"])
        self.assertTrue(ta.list_events()[0]["payload"]["unreadable"])

        tt = _TimeStore(self.dir / "tt.db")
        tt.append_event("x", {"a": 1})
        corrupt(self.dir / "tt.db",
                "UPDATE events SET payload = '{bad'")
        self.assertFalse(tt.verify_chain())
        self.assertTrue(tt.list_events()[0]["payload"]["unreadable"])

    def test_media_audio_event_ticketing_voice_agent(self):
        from core.audio_localise import _AlStore
        from core.event_ticketing import _Ledger
        from core.media_chat import _McStore
        from core.voice_agent import VoiceAgentStore

        mc = _McStore(self.dir / "mc.db")
        conn = mc._connect()
        try:
            mc._append_event_locked(conn, "x", {"a": 1})
            conn.commit()
        finally:
            conn.close()
        corrupt(self.dir / "mc.db",
                "UPDATE events SET payload = '{bad'")
        ok, note, count = mc.verify_chain()
        self.assertFalse(ok)
        self.assertIn("corrupt", note)
        self.assertEqual(count, 1)

        al = _AlStore(self.dir / "al.db")
        conn = al._connect()
        try:
            al._append_event_locked(conn, "x", {"a": 1})
            conn.commit()
        finally:
            conn.close()
        corrupt(self.dir / "al.db",
                "UPDATE events SET payload = '{bad'")
        ok, count, note = al.verify_chain()
        self.assertFalse(ok)
        self.assertIn("corrupt", note)

        et = _Ledger(self.dir / "et.db")
        et.append_event("x", {"a": 1})
        corrupt(self.dir / "et.db",
                "UPDATE events SET payload_json = '{bad'")
        self.assertTrue(et.list_events()[0]["payload"]["unreadable"])
        self.assertFalse(et.verify_chain()[0])

        va = VoiceAgentStore(self.dir / "va.db")
        va.append_event("x", {"a": 1})
        corrupt(self.dir / "va.db",
                "UPDATE events SET payload_json = '{bad'")
        self.assertTrue(va.list_events()[0]["payload"]["unreadable"])
        self.assertFalse(va.verify_chain()[0])


class EntityCorruptTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def test_lodging_folio_and_events(self):
        from core.lodging import lodging

        db = str(self.dir / "lodging.db")
        lodging(action="property", property="Pine", timezone="UTC",
                currency="USD", _db_path=db)
        lodging(action="unit", property="Pine", unit="Cabin",
                type="cabin", sleeps=2, cents=10000, _db_path=db)
        booked = lodging(action="book", property="Pine", unit="Cabin",
                         guest="Maya", check_in="2027-01-10",
                         check_out="2027-01-12", _db_path=db)
        self.assertIn("Stay #1 booked", booked)
        corrupt(db, "UPDATE stays SET folio_json = '{bad'")
        corrupt(db, "UPDATE events SET body_json = '{bad' "
                    "WHERE kind = 'stay_booked'")
        listed = lodging(action="list", _db_path=db)
        self.assertIn("corrupt stored folio", listed)
        day = lodging(action="day", property="Pine",
                      date="2027-01-10", _db_path=db)
        self.assertIn("corrupt stored folio", day)
        cancelled = lodging(action="cancel", stay_id=1, _db_path=db)
        self.assertIn("cannot be cancelled", cancelled)
        self.assertIn("Nothing was changed", cancelled)
        events = lodging(action="events", _db_path=db)
        self.assertIn("corrupt stored payload", events)
        self.assertIn("CHAIN BROKEN", events)

    def test_wardrobe_garment_ids(self):
        from core.wardrobe import wardrobe

        db = str(self.dir / "wardrobe.db")
        wardrobe(action="garment", mode="add", name="Shirt",
                 category="top", colour="blue", _db_path=db)
        built = wardrobe(action="outfit", mode="build", name="Look",
                         garment_ids="1", _db_path=db)
        self.assertIn("Look", built)
        corrupt(db, "UPDATE outfits SET garment_ids = '{bad'")
        listed = wardrobe(action="outfit", mode="list", _db_path=db)
        self.assertIn("corrupt stored garment list", listed)
        removed = wardrobe(action="garment", mode="remove",
                           garment_id=1, _db_path=db)
        self.assertIn("corrupt stored garment list", removed)
        worn = wardrobe(action="wear", outfit_id=1,
                        date="2020-01-10", _db_path=db)
        self.assertIn("corrupt stored garment list", worn)
        corrupt(db, "UPDATE events SET payload = '{bad'")
        events = wardrobe(action="events", _db_path=db)
        self.assertIn("unreadable", events)

    def test_stage_lighting_rows(self):
        from core.stage_lighting import stage_lighting

        db = str(self.dir / "stage.db")
        stage_lighting(action="fixture", mode="add", fixture="Spot",
                       type="dimmer", channels="dimmer:1", _db_path=db)
        stage_lighting(action="scene", mode="save", scene="Warm",
                       universe=0, levels="1:200", _db_path=db)
        stage_lighting(action="chase", mode="save", chase="Loop",
                       steps="Warm:500", _db_path=db)
        corrupt(db, "UPDATE fixtures SET channels_json = '{bad'")
        corrupt(db, "UPDATE scenes SET levels_json = '{bad'")
        corrupt(db, "UPDATE chases SET steps_json = '{bad'")
        self.assertIn("corrupt stored channel map", stage_lighting(
            action="fixture", mode="list", _db_path=db))
        self.assertIn("corrupt stored levels", stage_lighting(
            action="scene", mode="list", _db_path=db))
        run = stage_lighting(action="scene", mode="run",
                             scene="Warm", _db_path=db)
        self.assertIn("cannot run", run)
        self.assertIn("nothing was sent", run)
        self.assertIn("corrupt stored steps", stage_lighting(
            action="chase", mode="list", _db_path=db))
        step = stage_lighting(action="chase", mode="step",
                              chase="Loop", _db_path=db)
        self.assertIn("cannot step", step)
        self.assertIn("nothing was sent", step)

    def test_agent_bookings_prompt_tune_proactivity(self):
        from core import proactivity
        from core.agent_call import _AgentCallDB
        from core.bookings import _BookingsDB
        from core.prompt_tune import _PromptTuneDB, _do_dataset

        agent_db = _AgentCallDB(self.dir / "agent.db")
        agent_db.upsert_agent("a1", "http://x/card", "http://x/",
                              "1", "", "desc", "1", ["skill"])
        corrupt(self.dir / "agent.db",
                "UPDATE agent_call_agents SET skills_json = '{bad'")
        agent = agent_db.get_agent("a1")
        self.assertTrue(agent["skills_corrupt"])
        self.assertEqual(agent["skills"], [])
        self.assertTrue(agent_db.remove_agent("a1"))

        bookings = _BookingsDB(self.dir / "bookings.db")
        conn = bookings._connect()
        try:
            bookings.upsert_resource(conn, {
                "name": "room", "capacity": 1, "timezone": "UTC",
                "schedule": "{}", "buffer_minutes": 0,
                "booking_window_days": 365, "cancel_hours": 24})
            bookings.insert_booking(conn, {
                "id": "bk_1", "resource": "room",
                "start_utc": "2027-01-10T10:00:00Z",
                "end_utc": "2027-01-10T11:00:00Z", "customer": "Maya",
                "price": None, "idempotency_key": "k1",
                "rules": {"cancel_hours": 24}})
            conn.commit()
            corrupt(self.dir / "bookings.db",
                    "UPDATE bookings SET rules_json = '{bad'")
            got = bookings.get_booking(conn, "bk_1")
        finally:
            conn.close()
        self.assertTrue(got["rules_corrupt"])
        self.assertEqual(got["rules"], {})

        pt = _PromptTuneDB(self.dir / "pt.db")
        added = pt.add_dataset("d1", [{"input": "a",
                                       "expected": "b"}])
        corrupt(self.dir / "pt.db",
                "UPDATE prompt_tune_datasets "
                "SET examples_json = '{bad'")
        self.assertTrue(pt.get_dataset(added["id"])["corrupt"])
        self.assertTrue(pt.list_datasets()[0]["corrupt"])
        self.assertIn("corrupt stored examples", _do_dataset(
            pt, "list", None, None, None, 20))
        self.assertIn("corrupt stored examples", _do_dataset(
            pt, "get", added["id"], None, None, 20))
        self.assertTrue(pt.remove_dataset(added["id"]))

        pdb = self.dir / "proactivity.db"
        proactivity.init_store(pdb)
        conn = sqlite3.connect(str(pdb))
        try:
            conn.execute(
                "INSERT INTO score_measurements (id, created_at, "
                "candidate_text, kind, score, threshold, decision, "
                "reasons_json, evidence_json) VALUES ('s1', 1, 'x', "
                "'k', 0.5, 0.6, 'silent', '{bad', '{}')")
            conn.execute(
                "INSERT INTO bench_runs (id, created_at, threshold, "
                "cases, tp, fp, tn, fn, precision, recall, f1, "
                "accuracy, per_case_json) VALUES ('r1', 1, 0.6, 1, "
                "0, 0, 1, 0, 0, 0, 0, 1, '{bad')")
            conn.commit()
        finally:
            conn.close()
        rows = proactivity.list_scores(db_path=pdb)
        self.assertIn("corrupt", rows[0]["reasons"][0])
        run = proactivity.get_bench_run("r1", db_path=pdb)
        self.assertIn("unreadable", run["per_case"][0]["corrupt"])

    def test_resilience_rows(self):
        from core.resilience.resilience_durability import (
            CompensationRegistry, EffectLedger)
        from core.resilience.resilience_outbox import Outbox
        from core.resilience.resilience_power import CheckpointStore

        effects = EffectLedger(str(self.dir / "effects.db"))
        effects.record_effect("k1", {"ok": True})
        corrupt(self.dir / "effects.db",
                "UPDATE effects SET outcome = '{bad'")
        self.assertTrue(effects.get_effect("k1")["corrupt"])
        replay = effects.record_effect("k1", {"ok": True})
        self.assertTrue(replay["corrupt"])
        self.assertFalse(replay["recorded"])

        saga = CompensationRegistry(str(self.dir / "saga.db"))
        saga.register("send", "undo_send", {"x": 1})
        corrupt(self.dir / "saga.db",
                "UPDATE saga_specs SET requires = '{bad'")
        self.assertTrue(saga.get("send")["corrupt"])
        self.assertTrue(saga.list_specs()[0]["corrupt"])

        outbox = Outbox(str(self.dir / "outbox.db"))
        entry_id = outbox.enqueue({"id": "m1"})
        corrupt(self.dir / "outbox.db",
                "UPDATE outbox SET payload = '{bad'")
        self.assertTrue(outbox.get(entry_id)["corrupt"])
        self.assertTrue(
            outbox.list_by_status("pending")[0]["corrupt"])
        self.assertEqual(outbox.claim_due(), [])
        self.assertEqual(outbox.get(entry_id)["status"], "dead")

        checkpoints = CheckpointStore(str(self.dir / "ckpt.db"))
        checkpoints.save_checkpoint("k", {"step": 1})
        corrupt(self.dir / "ckpt.db",
                "UPDATE checkpoints SET state = '{bad'")
        self.assertTrue(checkpoints.load_checkpoint("k")["corrupt"])


class RecursiveProtectedTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.root = self.dir / "docs"
        self.root.mkdir()
        (self.root / "notes.txt").write_text(
            "hello searchable marker\n", encoding="utf-8")
        (self.root / "credentials.json").write_text(
            '{"token": "SECRETVALUE123 searchable"}\n',
            encoding="utf-8")
        ssh = self.root / ".ssh"
        ssh.mkdir()
        (ssh / "notes.txt").write_text(
            "SECRETVALUE123 searchable\n", encoding="utf-8")

    def test_disk_index_and_document_memory_skip_protected(self):
        from core import disk_index, document_memory

        old_data = disk_index.DATA_DIR
        disk_index.DATA_DIR = self.dir / "data"
        disk_index.DATA_DIR.mkdir()
        self.addCleanup(setattr, disk_index, "DATA_DIR", old_data)
        old_env = os.environ.get("VYUK_KNOWLEDGE_DIR")
        os.environ["VYUK_KNOWLEDGE_DIR"] = str(self.dir / "knowledge")
        self.addCleanup(self._restore_env, old_env)
        if not disk_index.fts5_available():
            self.skipTest("SQLite FTS5 is unavailable")

        indexed = disk_index.index_files(folders=str(self.root))
        self.assertIn("protected", indexed)
        found = disk_index.search_indexed_files("searchable")
        self.assertIn("notes.txt", found)
        self.assertNotIn("SECRETVALUE123", found)
        self.assertNotIn("credentials", found)
        secret = disk_index.search_indexed_files("SECRETVALUE123")
        self.assertNotIn("SECRETVALUE123", secret.split("'", 2)[-1])
        self.assertNotIn("credentials", secret)

        docs = document_memory.search_documents("searchable")
        blob = str(docs)
        self.assertIn("notes.txt", blob)
        self.assertNotIn("SECRETVALUE123", blob)
        self.assertNotIn("credentials", blob)
        listed = document_memory.list_documents()
        self.assertNotIn("credentials", str(listed))
        passages = document_memory.get_document_passages(
            str(self.root / "credentials.json"))
        self.assertEqual(passages["count"], 0)

        synced = document_memory.sync_file(
            self.root / "credentials.json")
        self.assertEqual(synced["status"], "skipped")
        self.assertIn("protected", synced["reason"])

    def _restore_env(self, old_env):
        if old_env is None:
            os.environ.pop("VYUK_KNOWLEDGE_DIR", None)
        else:
            os.environ["VYUK_KNOWLEDGE_DIR"] = old_env

    def test_preexisting_protected_index_row_not_shown(self):
        from core import disk_index

        old_data = disk_index.DATA_DIR
        disk_index.DATA_DIR = self.dir / "data2"
        disk_index.DATA_DIR.mkdir()
        self.addCleanup(setattr, disk_index, "DATA_DIR", old_data)
        old_env = os.environ.get("VYUK_KNOWLEDGE_DIR")
        os.environ["VYUK_KNOWLEDGE_DIR"] = str(self.dir / "knowledge2")
        self.addCleanup(self._restore_env, old_env)
        if not disk_index.fts5_available():
            self.skipTest("SQLite FTS5 is unavailable")
        disk_index.index_files(folders=str(self.root))
        db_path = disk_index._index_db_path()
        corrupt(db_path,
                "UPDATE files SET path = ? WHERE name = 'notes.txt'",
                (str(self.root / "credentials.json"),))
        found = disk_index.search_indexed_files("searchable")
        self.assertNotIn("SECRETVALUE123", found)
        self.assertNotIn("credentials", found)
        # Round 10 AP: no protected-hit count or wording - the
        # answer for a secret-only term is the same shape as an
        # absent term, so search is not a query oracle.
        absent = disk_index.search_indexed_files("absenttermzz")
        self.assertEqual(found, absent)

    def test_study_codebase_ebook_skip_protected(self):
        from core.creative_dev_social_t2 import (
            answer_codebase_question)
        from core.ebook_library import _scan_folder
        from core.study_wiring import ingest_notes_folder

        (self.root / "credentials.txt").write_text(
            "SECRETVALUE123 study\n", encoding="utf-8")
        result = ingest_notes_folder(str(self.root))
        self.assertTrue(result["ok"])
        self.assertNotIn("SECRETVALUE123", str(result))
        self.assertNotIn("credentials", str(result["files"]))
        self.assertTrue(any(
            "protected" in s["reason"] for s in result["skipped"]))

        code = self.dir / "code"
        code.mkdir()
        (code / "credentials.py").write_text(
            "def secret_fn():\n    return 1\n", encoding="utf-8")
        (code / "main.py").write_text(
            "def hello_fn():\n    return 2\n", encoding="utf-8")
        answer = answer_codebase_question(
            str(code), "where is secret_fn")
        self.assertFalse(answer["cited"])
        self.assertNotIn("credentials", str(answer))
        answer = answer_codebase_question(
            str(code), "where is hello_fn")
        self.assertTrue(answer["cited"])

        books = self.dir / "books"
        books.mkdir()
        (books / "credentials.epub").write_bytes(b"not a book")
        found, skipped, errors = _scan_folder(str(books))
        self.assertEqual(found, [])
        self.assertEqual(errors, [])
        self.assertTrue(any("protected" in k for k in skipped))


if __name__ == "__main__":
    unittest.main()
