import os
import tempfile
import unittest
from unittest import mock

from core.memory import memory_files as mf
from core.memory import privacy, retention, review_inbox
from core.memory.memory import MemoryStore


class MemoryFactsLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.memories = os.path.join(self.tmp.name, "memories")
        env = mock.patch.dict(
            os.environ, {"VYUK_MEMORIES_DIR": self.memories})
        env.start()
        self.addCleanup(env.stop)
        self.store = MemoryStore(
            os.path.join(self.tmp.name, "assistant.db"))

    def _file_fact(self, category, key, value, **extra):
        record = {"category": category, "key": key, "kind": "fact",
                  "source": "user", "value": value,
                  "updated_at": "2026-01-01 00:00:00"}
        record.update(extra)
        mf.write_fact(record)
        return record

    def test_case_variant_key_updates_one_fact(self):
        self.assertTrue(self.store.save_fact("general", "City", "Pune"))
        self.assertTrue(self.store.save_fact("general", "city", "Mumbai"))
        rows = [f for f in self.store.get_all_facts()
                if f["key"].casefold() == "city"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["value"], "Mumbai")
        prompt = self.store.get_memory_context_prompt()
        self.assertIn("Mumbai", prompt)
        self.assertNotIn("Pune", prompt)

    def test_cross_category_contradiction_flagged_in_prompt(self):
        self.store.save_fact("preferences", "city", "Pune")
        self.store.save_fact("learned", "City", "Mumbai")
        prompt = self.store.get_memory_context_prompt()
        self.assertEqual(prompt.count("conflicting values"), 2)

    def test_remember_cross_category_updates_and_discloses(self):
        from core.funnel import tools_handlers_command_url as handler

        with mock.patch.object(handler, "memory_store", self.store):
            obj = handler.ToolHandlersCommandUrlMixin.__new__(
                handler.ToolHandlersCommandUrlMixin)
            first = obj._tool_remember_fact("city", "Pune", "preferences")
            second = obj._tool_remember_fact("city", "Mumbai", "general")
        self.assertIn("Saved", first)
        self.assertIn("Mumbai", second)
        self.assertIn("replaces", second)
        rows = [f for f in self.store.get_all_facts()
                if f["key"] == "city"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["value"], "Mumbai")

    def test_delete_fact_removes_file_and_archive_copies(self):
        self._file_fact("general", "drink", "coffee")
        self.store.save_fact("general", "drink", "coffee")
        row = self.store.get_fact("general", "drink")
        self.assertTrue(self.store.delete_fact(row["id"]))
        self.assertFalse(mf.fact_file_exists("general", "drink"))
        self.assertNotIn(
            "coffee", self.store.get_memory_context_prompt())

    def test_forget_fact_reaches_file_only_and_archive(self):
        from core import wave4f_voice_tools as tools

        self._file_fact("preferences", "likes_drink", "coffee")
        record = mf.new_inferred_record(
            "inferred", "trait_drink", "coffee trait",
            created="2020-01-01")
        mf.write_fact(record)
        mf.sweep_expired(today="2026-01-01")
        with mock.patch.object(
                tools, "_memory_store", return_value=self.store):
            result = tools.forget_fact("coffee")
        self.assertIn("Forgotten", result)
        self.assertFalse(
            mf.fact_file_exists("preferences", "likes_drink"))
        self.assertFalse(
            mf.fact_file_exists("inferred", "trait_drink"))
        self.assertEqual(mf.list_archived(), [])

    def test_edit_propagates_to_future_dated_file_copy(self):
        self._file_fact("general", "editor", "notepad",
                        updated_at="2999-01-01 00:00:00")
        self.store.save_fact("general", "editor", "vscode")
        prompt = self.store.get_memory_context_prompt()
        self.assertIn("vscode", prompt)
        self.assertNotIn("notepad", prompt)
        self.assertEqual(
            mf.read_fact("general", "editor")["value"], "vscode")

    def test_valid_to_passed_and_stale_due_flagged(self):
        self._file_fact("general", "job", "acme",
                        valid_to="2021-01-01 00:00:00")
        self._file_fact("general", "gym", "fitlife",
                        due_date="2020-06-01",
                        last_verified="2020-01-01")
        prompt = self.store.get_memory_context_prompt()
        self.assertNotIn("acme", prompt)
        self.assertIn("fitlife", prompt)
        self.assertIn("needs re-check", prompt)

    def test_opinion_and_expired_inferred_db_rows_not_prompted(self):
        self.store.save_fact("general", "city", "Pune")
        self.store.save_fact("opinion", "op1", "user is lazy")
        self.store.save_fact("inferred", "trait_x", "likes tea")
        self.store._execute(
            "UPDATE facts SET updated_at = '2020-01-01 00:00:00' "
            "WHERE category = 'inferred'")
        prompt = self.store.get_memory_context_prompt()
        self.assertNotIn("lazy", prompt)
        self.assertNotIn("likes tea", prompt)
        self.assertIn("expired inferred", prompt)

    def test_inferred_without_usable_expiry_out_of_recall(self):
        record = mf.new_inferred_record(
            "inferred", "trait_y", "mystery", created="garbage")
        self.assertTrue(mf.is_expired_inferred(record))
        record["expires_at"] = "9999-99-99"
        record["created_at"] = "2020-01-01"
        self.assertTrue(mf.is_expired_inferred(
            record, today="2026-01-01"))

    def test_retention_broken_shapes(self):
        self.assertEqual(retention.interval_for(float("nan")),
                         retention.interval_for(0.3))
        self.assertEqual(
            retention.interval_for(0.3, float("inf")), 6)
        self.assertEqual(retention.interval_for("x", "y"), 6)
        self.assertEqual(retention.interval_for(0.3, 10 ** 7), 180)
        self.assertTrue(retention.is_stale({"due_date": "garbage"}))
        self.assertTrue(retention.is_stale({"due_date": "2020-13-45"}))
        marked = retention.mark_reverified(
            {"volatility": 0.3}, today="garbage")
        self.assertNotEqual(marked["last_verified"], "garbage")
        self.assertTrue(marked["due_date"])

    def test_recall_union_credential_and_provenance(self):
        from core.funnel import tools_handlers_command_url as handler

        self._file_fact("general", "hobby", "chess")
        self.store._execute(
            "INSERT INTO facts(category, key, value, source) "
            "VALUES('flashcards', 'card1', "
            "'password is hunter2secret', 'user')")
        self.store.save_fact("general", "city", "Pune",
                             source="correction")
        with mock.patch.object(handler, "memory_store", self.store):
            obj = handler.ToolHandlersCommandUrlMixin.__new__(
                handler.ToolHandlersCommandUrlMixin)
            hobby = obj._tool_recall_memories("chess")
            secret = obj._tool_recall_memories("hunter2secret")
            city = obj._tool_recall_memories("Pune")
        self.assertIn("chess", hobby)
        self.assertNotIn("password is", secret)
        self.assertNotIn("card1", secret)
        self.assertIn("You corrected me", city)

    def test_review_inbox_normalized_conflict_and_origin(self):
        self.store.save_fact("preferences", "City", "Pune")
        self.store.save_fact("learned", "city", "Mumbai",
                             source="learned:voice")
        rows = review_inbox.collect_inbox_rows(self.store)
        conflicts = [r for r in rows if r["kind"] == "conflict"]
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(len(conflicts[0]["facts"]), 2)
        learned = [f for f in self.store.get_all_facts()
                   if f["source"] == "learned:voice"][0]
        self.assertEqual(
            review_inbox._learned_origin(learned),
            "learned from your voice")

    def test_privacy_delete_one_removes_both_stores(self):
        self._file_fact("general", "drink", "coffee")
        self.store.save_fact("general", "drink", "coffee")
        result = privacy.delete_one(
            "general", "drink", store=self.store)
        self.assertTrue(result["deleted"])
        self.assertIsNone(self.store.get_fact("general", "drink"))
        self.assertFalse(mf.fact_file_exists("general", "drink"))
        self.assertNotIn(
            "coffee", self.store.get_memory_context_prompt())

    def test_wipe_reports_failures_and_what_remains(self):
        self._file_fact("general", "drink", "coffee")
        self.store.save_fact("general", "drink", "coffee")
        result = privacy.wipe_all(
            confirm="WIPE ALL", store=self.store)
        self.assertEqual(result["failed"], 0)
        self.assertIn("conversation logs", result["remains_note"])
        self.assertEqual(self.store.get_all_facts(), [])
        self.assertFalse(mf.fact_file_exists("general", "drink"))

    def test_store_shape_refusals(self):
        self.assertFalse(self.store.save_fact(None, "k", "v"))
        self.assertFalse(self.store.save_fact("general", None, "v"))
        self.assertFalse(self.store.save_fact("general", "k", 123))
        self.assertIsNone(self.store.get_fact(None, "k"))
        self.store.save_fact("general", "city", "Pune")
        row = self.store.get_fact("general", "city")
        self.assertFalse(self.store.delete_fact(True))
        self.assertFalse(self.store.delete_fact(1.9))
        self.assertIsNotNone(self.store.get_fact("general", "city"))
        self.assertEqual(
            self.store.search_facts("city", limit=float("inf")), [])
        self.assertTrue(self.store.delete_fact(row["id"]))

    def test_file_shape_carries_provenance(self):
        self._file_fact("general", "city", "Pune",
                        provenance="told on a call",
                        due_date="2999-01-01")
        records, _skipped = mf.list_facts()
        shaped = mf.dual_read([], today="2026-01-02")
        self.assertEqual(len(records), 1)
        self.assertEqual(shaped[0]["provenance"], "told on a call")
        self.assertEqual(shaped[0]["source"], "user")
        self.assertEqual(shaped[0]["due_date"], "2999-01-01")


if __name__ == "__main__":
    unittest.main()
