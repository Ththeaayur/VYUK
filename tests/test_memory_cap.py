"""Field-check fix #14 (T9): the 101st fact is silently dropped at the
100-fact memory cap.

The fix: a brand-new fact skipped at the cap is recorded for
take_dropped_at_cap() (the chat layer announces it in the moment),
so nothing the user taught vanishes silently. The cap itself is
unchanged — the 101st fact is still not stored; the fix is the
notice, not storage. The store under test is a temp MemoryStore and
the learning feed is redirected to a temp dir, so no test touches
the live data/.
"""
from __future__ import annotations

import itertools
import os
import pathlib
import shutil
import sqlite3
import string
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.memory import learning as learn  # noqa: E402
from core.memory import memory_files  # noqa: E402
from core.funnel import tools_handlers_command_url as thcu  # noqa: E402
from core.memory.memory import (  # noqa: E402
    MemoryCountUnavailableError,
    MemoryStore,
)


def _fill_words(n=100):
    return ["f" + "".join(c) for c in itertools.islice(
        itertools.product(string.ascii_lowercase, repeat=3), n)]


class MemoryCapTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="memory_cap_")
        self._orig_store = learn.memory_store
        self._orig_feed = os.environ.get("VYUK_LEARNING_FEED_DIR")
        self._orig_memories = os.environ.get("VYUK_MEMORIES_DIR")
        os.environ["VYUK_LEARNING_FEED_DIR"] = os.path.join(
            self._tmp, "feed")
        os.environ["VYUK_MEMORIES_DIR"] = os.path.join(
            self._tmp, "memories")
        learn.memory_store = MemoryStore(
            os.path.join(self._tmp, "assistant.db"))
        learn.take_dropped_at_cap()
        learn.take_count_failures()

    def tearDown(self):
        learn.memory_store = self._orig_store
        if self._orig_feed is None:
            os.environ.pop("VYUK_LEARNING_FEED_DIR", None)
        else:
            os.environ["VYUK_LEARNING_FEED_DIR"] = self._orig_feed
        if self._orig_memories is None:
            os.environ.pop("VYUK_MEMORIES_DIR", None)
        else:
            os.environ["VYUK_MEMORIES_DIR"] = self._orig_memories
        learn.take_dropped_at_cap()
        learn.take_count_failures()
        shutil.rmtree(self._tmp, ignore_errors=True)

    def _fill_to_cap(self):
        stored = 0
        for n, w in enumerate(_fill_words(), start=1):
            stored += len(learn.learn_from_text(f"My {w} is value {n}."))
        self.assertEqual(stored, 100)
        self.assertEqual(len(learn.get_learned_facts()), 100)

    def test_101st_fact_is_reported_not_silently_dropped(self):
        self._fill_to_cap()
        got = learn.learn_from_text("My zzzq is value onezerothree.")
        self.assertEqual(got, [])
        self.assertEqual(len(learn.get_learned_facts()), 100)
        dropped = learn.take_dropped_at_cap()
        self.assertEqual(len(dropped), 1)
        self.assertEqual(dropped[0]["key"], "my_zzzq")
        self.assertIn("onezerothree", dropped[0]["display"])

    def test_drain_returns_each_drop_once(self):
        self._fill_to_cap()
        learn.learn_from_text("My zzzq is value onezerothree.")
        self.assertEqual(len(learn.take_dropped_at_cap()), 1)
        self.assertEqual(learn.take_dropped_at_cap(), [])

    def test_two_drops_in_one_call_are_both_reported(self):
        self._fill_to_cap()
        got = learn.learn_from_text(
            "My zzzq is value one. My zzzr is value two.")
        self.assertEqual(got, [])
        dropped = learn.take_dropped_at_cap()
        self.assertEqual([d["key"] for d in dropped],
                         ["my_zzzq", "my_zzzr"])

    def test_replacement_at_cap_still_stores_and_is_not_a_drop(self):
        self._fill_to_cap()
        got = learn.learn_from_text("My faaa is value ninehundred.")
        self.assertEqual(len(got), 1)
        self.assertEqual(len(learn.get_learned_facts()), 100)
        self.assertEqual(learn.take_dropped_at_cap(), [])

    def test_identical_fact_at_cap_is_not_a_drop(self):
        self._fill_to_cap()
        learn.learn_from_text("My faaa is value ninehundred.")
        learn.take_dropped_at_cap()
        got = learn.learn_from_text("My faaa is value ninehundred.")
        self.assertEqual(got, [])
        self.assertEqual(learn.take_dropped_at_cap(), [])

    def test_below_cap_nothing_is_reported(self):
        got = learn.learn_from_text("My faaa is value one.")
        self.assertEqual(len(got), 1)
        self.assertEqual(learn.take_dropped_at_cap(), [])

    def test_incomplete_file_scan_blocks_count(self):
        with mock.patch(
                "core.memory.memory_files.list_facts",
                return_value=([], 1)):
            with self.assertRaises(MemoryCountUnavailableError):
                learn.memory_store.count_remembered_facts()

    def test_file_scan_reports_directory_errors(self):
        os.makedirs(os.environ["VYUK_MEMORIES_DIR"], exist_ok=True)

        def failing_walk(_root, onerror):
            onerror(PermissionError("unreadable"))
            return iter(())

        with mock.patch.object(
                memory_files.os, "walk", side_effect=failing_walk):
            _records, skipped = memory_files.list_facts()
        self.assertEqual(skipped, 1)

    def test_database_read_failure_blocks_count(self):
        with mock.patch.object(
                learn.memory_store, "_read_facts",
                side_effect=sqlite3.OperationalError("database is locked")):
            with self.assertRaises(MemoryCountUnavailableError):
                learn.memory_store.count_remembered_facts()

    def test_learning_skips_write_and_signals_count_failure(self):
        with mock.patch.object(
                learn.memory_store, "count_remembered_facts",
                side_effect=MemoryCountUnavailableError("unreadable")):
            stored = learn.learn_from_text("My zzzq is value one.")
        self.assertEqual(stored, [])
        self.assertEqual(learn.memory_store.get_all_facts(), [])
        self.assertEqual(learn.take_count_failures(), 1)

    def test_remember_tool_skips_write_when_count_is_unavailable(self):
        # GAPS-23 (F-V7): _tool_* handlers can only run through
        # ToolRegistry.execute() — a direct call raises once the
        # registry has been imported (e.g. by test_r3q57_memory.py
        # running first in a combined run), so this test goes
        # through the funnel like a real call. The handler's
        # RuntimeError then surfaces as a funnel failure
        # (kind handler_error) carrying the same sentence.
        from core.config import config as app_config
        from core.funnel import tools_gate as tools_gate_mod
        from core.funnel.tools_registry import tools
        original_store = thcu.memory_store
        thcu.memory_store = learn.memory_store
        self.addCleanup(setattr, thcu, "memory_store", original_store)
        # remember_user_fact is confirm-gated: run it in a
        # user-started session (the P1 pattern) so the call reaches
        # the handler instead of refusing at the confirm stage.
        orig_prov = tools_gate_mod.session_provenance()
        orig_lock = getattr(app_config, "session_provenance_lock", False)
        tools_gate_mod.set_session_provenance("user")
        app_config.session_provenance_lock = False
        self.addCleanup(tools_gate_mod.set_session_provenance, orig_prov)
        self.addCleanup(setattr, app_config,
                        "session_provenance_lock", orig_lock)
        with mock.patch.object(
                learn.memory_store, "count_remembered_facts",
                side_effect=MemoryCountUnavailableError("unreadable")):
            out = tools.execute("remember_user_fact",
                                {"key": "new_key", "value": "new_value"})
        self.assertEqual(out.get("status"), "failure")
        self.assertEqual(out.get("kind"), "handler_error")
        self.assertIn("verify the memory limit", out.get("message", ""))
        self.assertIsNone(
            learn.memory_store.get_fact("general", "new_key"))


if __name__ == "__main__":
    unittest.main()
