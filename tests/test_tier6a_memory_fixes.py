"""Tier 6 Group A fixes — regression tests.

Covers the Tier 6 A-1..A-19 fixes in core/memory/memory.py,
knowledge.py, learning.py, episodes.py, privacy.py and
core/funnel/toolbox_embeddings.py. Temp dirs / temp DBs only;
no real user data, no network, no model files.
"""

import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core.memory import knowledge as kn
from core.memory import learning as learn
from core.memory import episodes
from core.memory import privacy
from core.memory.memory import MemoryStore
from core.memory.knowledge import KnowledgeStore


def _tmp_store(testcase):
    tmp = tempfile.TemporaryDirectory()
    testcase.addCleanup(tmp.cleanup)
    return MemoryStore(db_path=str(Path(tmp.name) / "mem.db"))


class SaveFactContractTests(unittest.TestCase):
    """Tier 6 A-1 / A-6: save_fact returns False (never raises)
    for credential-shaped values and for empty key/value."""

    def test_credential_shaped_returns_false_not_raise(self):
        store = _tmp_store(self)
        self.assertFalse(
            store.save_fact("general", "wifi_password", "hunter2"))
        self.assertIsNone(
            store.get_fact("general", "wifi_password"))
        self.assertFalse(store.save_fact(
            "preferences", "my_token", "sk-proj-abcdefghij1234567890"))
        self.assertIsNone(store.get_fact("preferences", "my_token"))

    def test_skill_category_with_credential_word_still_stores(self):
        store = _tmp_store(self)
        self.assertTrue(store.save_fact(
            "flashcards", "password", "what keeps an account safe?"))

    def test_empty_key_or_value_returns_false(self):
        store = _tmp_store(self)
        self.assertFalse(store.save_fact("general", "", "v"))
        self.assertFalse(store.save_fact("general", "k", ""))
        self.assertFalse(store.save_fact("general", "   ", "v"))
        self.assertFalse(store.save_fact("general", "k", "   "))
        self.assertEqual(store.count_facts(), 0)

    def test_healthy_save_still_returns_true(self):
        store = _tmp_store(self)
        self.assertTrue(
            store.save_fact("general", "home_city", "Mumbai"))
        self.assertEqual(
            store.get_fact("general", "home_city")["value"], "Mumbai")


class LearnHonoursRefusalTests(unittest.TestCase):
    """Tier 6 A-14: learn_from_text honours save_fact's False."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = MemoryStore(
            db_path=str(Path(self._tmp.name) / "mem.db"))
        self._orig_store = learn.memory_store
        learn.memory_store = self.store
        self.addCleanup(setattr, learn, "memory_store",
                        self._orig_store)

    def test_refused_save_is_not_reported_learned(self):
        # Any refusal shape (here: a stubbed False) must not be
        # reported as learned, stored, or counted.
        with mock.patch.object(self.store, "save_fact",
                               return_value=False):
            stored = learn.learn_from_text("my city is Mumbai")
        self.assertEqual(stored, [])
        self.assertEqual(learn.get_learned_facts(), [])
        self.assertIsNone(self.store.get_fact("learned", "my_city"))

    def test_credential_teaching_is_refused_not_learned(self):
        stored = learn.learn_from_text("my password is hunter2")
        self.assertEqual(stored, [])
        self.assertEqual(learn.get_learned_facts(), [])
        self.assertTrue(learn.take_refused_secrets())


class ForgetIdCoercionTests(unittest.TestCase):
    """Tier 6 A-15: string ids delete; bool ids never delete."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = MemoryStore(
            db_path=str(Path(self._tmp.name) / "mem.db"))
        self._orig_store = learn.memory_store
        learn.memory_store = self.store
        self.addCleanup(setattr, learn, "memory_store",
                        self._orig_store)

    def test_string_id_deletes(self):
        self.store.save_fact("learned", "forgetme", "forgetval")
        row = self.store.get_fact("learned", "forgetme")
        self.assertTrue(
            learn.forget_learned_fact(str(row["id"])))
        self.assertIsNone(self.store.get_fact("learned", "forgetme"))

    def test_bool_id_deletes_nothing(self):
        self.store.save_fact("learned", "keepme", "keepval")
        first = self.store.get_fact("learned", "keepme")
        self.assertFalse(learn.forget_learned_fact(True))
        self.assertIsNotNone(self.store.get_fact("learned", "keepme"))
        self.assertEqual(first["id"],
                         self.store.get_fact("learned", "keepme")["id"])
        self.assertFalse(learn.forget_user_fact(True))

    def test_garbage_id_refuses(self):
        self.assertFalse(learn.forget_learned_fact("not-a-number"))
        self.assertFalse(learn.forget_user_fact(None))


class MigrationFailureTests(unittest.TestCase):
    """Tier 6 A-4: a failed migration is flagged, noticed at
    startup, and makes save_fact fail loudly — reads unaffected.
    Tier 6 A-2: a failed fresh-store creation never kills the
    import."""

    def test_migration_failed_flag_blocks_writes_not_reads(self):
        store = _tmp_store(self)
        store.save_fact("general", "home_city", "Mumbai")
        store._migration_failed = True
        store._migration_error = "simulated ALTER failure"
        self.assertIn("could not be updated", store.migration_notice())
        with self.assertRaisesRegex(RuntimeError, "migration"):
            store.save_fact("general", "other", "value")
        self.assertEqual(
            store.get_fact("general", "home_city")["value"], "Mumbai")

    def test_legacy_db_without_source_migrates_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "legacy.db"
            conn = sqlite3.connect(str(path))
            conn.execute(
                "CREATE TABLE facts (id INTEGER PRIMARY KEY "
                "AUTOINCREMENT, category TEXT NOT NULL, "
                "key TEXT NOT NULL, value TEXT NOT NULL, "
                "created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, "
                "updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, "
                "UNIQUE(category, key))")
            conn.execute(
                "INSERT INTO facts (category, key, value) VALUES "
                "('general', 'legacy_fact', 'preserve me')")
            conn.commit()
            conn.close()
            store = MemoryStore(db_path=str(path))
            self.assertFalse(store._migration_failed)
            self.assertEqual(store.migration_notice(), "")
            self.assertTrue(
                store.save_fact("general", "new_fact", "new value"))
            self.assertEqual(
                store.get_fact("general", "legacy_fact")["value"],
                "preserve me")

    def test_second_init_db_failure_marks_store_unusable(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "assistant.db"
            path.write_bytes(b"this is not a database")
            with mock.patch.object(
                    MemoryStore, "_init_db",
                    side_effect=[sqlite3.DatabaseError(
                        "file is not a database"),
                        sqlite3.DatabaseError("disk I/O error")]):
                store = MemoryStore(str(path))
            self.assertTrue(store._store_unusable)
            self.assertTrue(store.corrupt_db_detected)


class RepairFidelityTests(unittest.TestCase):
    """Tier 6 A-5: repair keeps pin + timestamps when the
    quarantine table has them."""

    def test_repair_preserves_pin_and_timestamps(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            source = tmp / "source.db"
            origin = MemoryStore(db_path=str(source))
            origin.save_fact("general", "home_city", "Mumbai")
            row = origin.get_fact("general", "home_city")
            origin.set_user_pinned(row["id"], True)
            before = origin.get_fact("general", "home_city")
            self.assertTrue(before["user_pinned"])
            # get_fact does not select created_at; read it direct.
            conn = sqlite3.connect(str(source))
            try:
                before_created = conn.execute(
                    "SELECT created_at FROM facts WHERE id = ?",
                    (row["id"],)).fetchone()[0]
            finally:
                conn.close()

            damaged = tmp / "damaged.db"
            damaged.write_bytes(b"garbage, not a database")
            store = MemoryStore(str(damaged))
            Path(store.quarantine_path).write_bytes(source.read_bytes())
            result = store.repair_from_quarantine()
            self.assertTrue(result["readable"])
            self.assertEqual(result["facts_recovered"], 1)
            recovered = store.get_fact("general", "home_city")
            self.assertEqual(recovered["value"], "Mumbai")
            self.assertEqual(recovered["user_pinned"], 1)
            self.assertEqual(recovered["updated_at"],
                             before["updated_at"])
            conn = sqlite3.connect(str(damaged))
            try:
                after_created = conn.execute(
                    "SELECT created_at FROM facts WHERE id = ?",
                    (recovered["id"],)).fetchone()[0]
            finally:
                conn.close()
            self.assertEqual(after_created, before_created)


class LaterCorruptionTests(unittest.TestCase):
    """Tier 6 A-8: corruption arising after startup quarantines
    (renames, never deletes) and the operation retries on a
    fresh store."""

    def test_later_corruption_quarantines_and_recovers(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "mem.db"
            store = MemoryStore(db_path=str(path))
            store.save_fact("general", "before", "corruption")
            # Corrupt the live file in place.
            path.write_bytes(b"garbage, not a database")
            self.assertTrue(store.save_fact("general", "after", "ok"))
            self.assertTrue(store.corrupt_db_detected)
            self.assertIsNotNone(store.quarantine_path)
            self.assertEqual(
                Path(store.quarantine_path).read_bytes(),
                b"garbage, not a database")
            self.assertEqual(
                store.get_fact("general", "after")["value"], "ok")
            # The pre-corruption fact lived in the quarantined
            # bytes, not the fresh store.
            self.assertIsNone(store.get_fact("general", "before"))

    def test_locked_db_is_never_quarantined(self):
        # A "database is locked" error is not corruption: it
        # must re-raise unchanged, with no quarantine.
        store = _tmp_store(self)
        with mock.patch.object(
                MemoryStore, "_execute_once",
                side_effect=sqlite3.OperationalError(
                    "database is locked")):
            with self.assertRaisesRegex(sqlite3.OperationalError,
                                        "locked"):
                store.count_facts()
        self.assertFalse(store.corrupt_db_detected)
        self.assertIsNone(store.quarantine_path)


class KnowledgeSearchTests(unittest.TestCase):
    """Tier 6 A-9 / A-11: FTS5 terms are quoted; LIKE patterns
    are escaped. Tier 6 A-12: short embedder output is reported."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = KnowledgeStore(
            db_path=str(Path(self._tmp.name) / "k.db"))

    def test_search_with_fts5_syntax_does_not_raise(self):
        self.store.add_document("d1", "fox", "the quick brown fox")
        for query in ('quick "OR" fox', '"unbalanced', "quick * fox",
                      "quick OR fox", "a ^ b"):
            result = self.store.search(query)
            self.assertIn("lanes", result)
        found = self.store.search("quick fox")
        self.assertEqual([r["doc_id"] for r in found["results"]],
                         ["d1"])

    def test_like_fallback_escapes_wildcards(self):
        self.store.add_document("pct", "pct", "100% sure")
        self.store.add_document("plain", "plain", "100 percent sure")
        self.store.add_document("under", "under", "a_b test")
        self.store.add_document("ex", "ex", "axb test")
        with mock.patch.object(kn, "fts5_available",
                               return_value=False):
            # Round 10 AP: the query is tokenised on
            # non-alphanumerics, so % and _ are punctuation,
            # never LIKE wildcards: "100%" is the term 100 and
            # matches both 100 documents; "a_b" is terms a+b.
            pct = self.store.search("100%")
            self.assertEqual([r["doc_id"] for r in pct["results"]],
                             ["pct", "plain"])
            self.assertEqual(pct["lanes"], ["like_fallback"])
            under = self.store.search("a_b")
            self.assertEqual([r["doc_id"] for r in under["results"]],
                             ["under", "ex"])

    def test_embed_missing_reports_short_vector_list(self):
        self.store.add_document("d1", "one", "first passage")
        self.store.add_document("d2", "two", "second passage")

        class _ShortEmbedder:
            def embed(self, texts):
                return [[0.1] * kn.EMBEDDING_DIMS]  # 1, not 2

        result = self.store.embed_missing(embedder=_ShortEmbedder())
        self.assertFalse(result["ok"])
        self.assertEqual(result["embedded"], 0)
        self.assertIn("1 vectors for 2 documents", result["reason"])
        self.assertEqual(
            self.store.vector_index_status()["embedded"], 0)


class EmbedderLatchTests(unittest.TestCase):
    """Tier 6 A-13: the failure latch resets when the model
    becomes ready."""

    def test_latch_resets_when_model_ready(self):
        from core.funnel import toolbox_embeddings as te

        class _FakeEmbedder:
            pass

        fake = _FakeEmbedder()
        orig_failed = te._embedder_failed
        orig_singleton = te._embedder_singleton
        orig_sig = te._failed_probe_sig
        try:
            te._embedder_singleton = None
            te._embedder_failed = True
            te._failed_probe_sig = None
            with mock.patch.object(te, "embedding_model_ready",
                                   return_value=True), \
                    mock.patch.object(te, "OnnxEmbedder",
                                      return_value=fake):
                self.assertIs(te.get_embedder(), fake)
            self.assertFalse(te._embedder_failed)
        finally:
            te._embedder_failed = orig_failed
            te._embedder_singleton = orig_singleton
            te._failed_probe_sig = orig_sig

    def test_latch_holds_when_model_still_absent(self):
        from core.funnel import toolbox_embeddings as te

        orig_failed = te._embedder_failed
        orig_singleton = te._embedder_singleton
        try:
            te._embedder_singleton = None
            te._embedder_failed = True
            with mock.patch.object(te, "embedding_model_ready",
                                   return_value=False):
                self.assertIsNone(te.get_embedder())
            self.assertTrue(te._embedder_failed)
        finally:
            te._embedder_failed = orig_failed
            te._embedder_singleton = orig_singleton


class EpisodeUniquenessTests(unittest.TestCase):
    """Tier 6 A-17: duplicate (date, kind, text) rows cannot land."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = MemoryStore(
            db_path=str(Path(self._tmp.name) / "mem.db"))
        self._orig_store = episodes.memory_store
        episodes.memory_store = self.store
        self.addCleanup(setattr, episodes, "memory_store",
                        self._orig_store)

    def test_duplicate_record_returns_false_once_only(self):
        self.assertTrue(episodes.record(
            "note", "same text", when="2026-12-01"))
        self.assertFalse(episodes.record(
            "note", "same text", when="2026-12-01"))
        self.assertEqual(len(episodes.day("2026-12-01")), 1)

    def test_unique_index_rejects_direct_duplicate_insert(self):
        episodes.record("note", "same text", when="2026-12-01")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store._execute(
                "INSERT INTO episodes (date, ts, kind, text) "
                "VALUES (?, ?, ?, ?)",
                ("2026-12-01", "2026-12-01T09:00:00", "note",
                 "same text"))


class WipeAllTests(unittest.TestCase):
    """Tier 6 A-18 / A-19: wipe all wipes the _expired archive
    AND the DB facts, under the same confirm gate."""

    def _setup(self, tmp):
        root = Path(tmp) / "memories"
        (root / "general").mkdir(parents=True)
        (root / "general" / "k.md").write_text(
            "---\ncategory: general\nkey: k\n---\nvalue\n",
            encoding="utf-8")
        (root / "_expired").mkdir(parents=True)
        (root / "_expired" / "old.md").write_text(
            "---\ncategory: general\nkey: old\n---\nvalue\n",
            encoding="utf-8")
        store = MemoryStore(db_path=str(Path(tmp) / "mem.db"))
        store.save_fact("general", "db_fact", "db value")
        store.save_fact("preferences", "db_pref", "pref value")
        return root, store

    def test_wipe_all_removes_expired_and_db_facts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, store = self._setup(tmp)
            result = privacy.wipe_all(confirm="WIPE ALL", base=tmp,
                                      store=store)
            self.assertFalse(result["refused"])
            self.assertEqual(result["wiped"], 2)
            self.assertEqual(result["db_wiped"], 2)
            self.assertFalse((root / "general" / "k.md").exists())
            self.assertFalse((root / "_expired" / "old.md").exists())
            self.assertEqual(store.get_all_facts(), [])

    def test_wipe_all_refuses_without_exact_confirm(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, store = self._setup(tmp)
            result = privacy.wipe_all(confirm="wipe all", base=tmp,
                                      store=store)
            self.assertTrue(result["refused"])
            self.assertTrue((root / "general" / "k.md").exists())
            self.assertTrue((root / "_expired" / "old.md").exists())
            self.assertEqual(len(store.get_all_facts()), 2)

    def test_wipe_all_without_store_leaves_db_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, store = self._setup(tmp)
            result = privacy.wipe_all(confirm="WIPE ALL", base=tmp)
            self.assertEqual(result["wiped"], 2)
            self.assertEqual(result["db_wiped"], 0)
            self.assertIn("db_note", result)
            self.assertEqual(len(store.get_all_facts()), 2)


if __name__ == "__main__":
    unittest.main()
