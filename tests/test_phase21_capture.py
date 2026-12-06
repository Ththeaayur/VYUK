"""Phase 21 §4 — Quick capture ("note this down").

The `notes` tool gains: the "note this down" / "jot this down"
routing phrases (description), a `search` action (keyword search
over title + text, newest first, top 5), and a foreground-app
`context` field on every add (explicit param wins, else the
foreground window, else "" — a capture never fails because the
window could not be read). The store stays memory facts, so
Phase 16 indexes these notes without a migration.
"""

import json
import pathlib
import tempfile
import time
import unittest

from core import skills_money_helpers as money_helpers
from core import skills_notes as notes_mod


class _TempStore(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        import core.memory.memory as mem

        self.store = mem.MemoryStore(
            pathlib.Path(self._tmp.name) / "assistant.db")
        self._orig_notes_store = notes_mod._store
        self._orig_money_store = money_helpers._store
        notes_mod._store = lambda: self.store
        money_helpers._store = lambda: self.store
        self._orig_context = notes_mod._foreground_context
        # Deterministic context in tests: no window on this box.
        notes_mod._foreground_context = lambda: ""

    def tearDown(self):
        notes_mod._store = self._orig_notes_store
        money_helpers._store = self._orig_money_store
        notes_mod._foreground_context = self._orig_context
        self._tmp.cleanup()

    def _facts(self):
        return money_helpers._facts("notes")


class TestCaptureContext(_TempStore):
    def test_add_stores_explicit_context_and_list_shows_it(self):
        self.assertEqual(
            notes_mod.notes("add", text="call the plumber",
                            context="Chrome — Gmail"),
            "Noted: 'call the plumber'.")
        listed = notes_mod.notes("list")
        self.assertIn("call the plumber", listed)
        self.assertIn("Chrome — Gmail", listed)

    def test_add_uses_foreground_window_when_no_context_given(self):
        notes_mod._foreground_context = lambda: "Microsoft Word — report.docx"
        notes_mod.notes("add", text="fix the heading on page 2")
        listed = notes_mod.notes("list")
        self.assertIn("Microsoft Word — report.docx", listed)

    def test_add_still_saves_when_foreground_read_fails(self):
        def _boom():
            raise RuntimeError("no window server")

        notes_mod._foreground_context = _boom
        self.assertEqual(
            notes_mod.notes("add", text="still saved"),
            "Noted: 'still saved'.")
        self.assertIn("still saved", notes_mod.notes("list"))

    def test_old_shape_note_loads_without_context(self):
        # A note written before Phase 21 has no "context" key:
        # it loads, lists without a context suffix, and is not
        # counted broken.
        self.store.save_fact(
            "notes", "20260101-000000",
            json.dumps({"title": "old note", "text": "old text",
                        "added": "2026-01-01"}))
        entries, broken = notes_mod._load_notes()
        self.assertEqual(broken, 0)
        self.assertEqual(entries[0]["context"], "")
        self.assertNotIn(" — ", notes_mod.notes("list"))

    def test_read_shows_context(self):
        notes_mod.notes("add", text="review the budget",
                        context="Excel — budget.xlsx")
        out = notes_mod.notes("read", index=1)
        self.assertIn("[Excel — budget.xlsx]", out)
        self.assertIn("review the budget", out)


class TestCaptureSearch(_TempStore):
    def _seed(self):
        notes_mod.notes("add", text="call the plumber about the kitchen tap",
                        title="plumber")
        notes_mod.notes("add", text="buy milk and bread")
        notes_mod.notes("add", text="plumber came, tap fixed",
                        title="done")

    def test_search_finds_by_keyword_newest_first(self):
        self._seed()
        out = notes_mod.notes("search", query="plumber")
        self.assertIn("plumber", out)
        self.assertIn("(2)", out)
        # Newest first: the "done" note (tap fixed) precedes the
        # older "plumber" note.
        lines = out.splitlines()
        done_at = next(i for i, ln in enumerate(lines)
                       if ln.startswith("1. done"))
        plumber_at = next(i for i, ln in enumerate(lines)
                          if ln.startswith("2. plumber"))
        self.assertLess(done_at, plumber_at)

    def test_search_requires_every_word(self):
        self._seed()
        # Both plumber notes mention "tap" too — (2) is correct.
        out = notes_mod.notes("search", query="plumber tap")
        self.assertIn("(2)", out)
        self.assertNotIn("buy milk", out)
        # Words that never co-occur in one note find nothing.
        self.assertIn("No notes mention", notes_mod.notes(
            "search", query="plumber bread"))

    def test_search_matches_title_only(self):
        notes_mod.notes("add", text="something unrelated",
                        title="dentist appointment")
        out = notes_mod.notes("search", query="dentist")
        self.assertIn("dentist appointment", out)

    def test_search_no_hits_and_empty_query(self):
        self._seed()
        self.assertIn("No notes mention 'zebra'",
                      notes_mod.notes("search", query="zebra"))
        self.assertIn("No notes mention ''",
                      notes_mod.notes("search", query=""))

    def test_search_caps_at_five(self):
        for i in range(7):
            notes_mod.notes("add", text=f"repeatable note {i}")
        out = notes_mod.notes("search", query="repeatable")
        self.assertIn("(7)", out)
        self.assertNotIn("repeatable note 0", out)


class TestCaptureRouting(unittest.TestCase):
    def test_description_routes_note_this_down(self):
        # The routing fix is the description: the model routes on
        # it, so the phrase must be in the registered description.
        from core.funnel.tools_registry import tools

        desc = tools._tools["notes"]["description"]
        self.assertIn("note this down", desc)
        self.assertIn("jot this down", desc)
        self.assertIn("search", desc)
        props = tools._tools["notes"]["parameters"]["properties"]
        self.assertIn("query", props)
        self.assertIn("context", props)

    def test_notes_add_still_fast(self):
        # §4d budget is ≤ 2 s end-to-end (STT/TTS dominate); the
        # store leg must be nowhere near it. Linux number.
        with tempfile.TemporaryDirectory() as tmp:
            import core.memory.memory as mem

            store = mem.MemoryStore(
                pathlib.Path(tmp) / "assistant.db")
            orig_notes = notes_mod._store
            orig_money = money_helpers._store
            orig_context = notes_mod._foreground_context
            notes_mod._store = lambda: store
            money_helpers._store = lambda: store
            try:
                notes_mod._foreground_context = lambda: ""
                timings = []
                for i in range(5):
                    start = time.monotonic()
                    notes_mod.notes("add", text=f"timed note {i}")
                    timings.append(time.monotonic() - start)
            finally:
                notes_mod._store = orig_notes
                money_helpers._store = orig_money
                notes_mod._foreground_context = orig_context
        timings.sort()
        self.assertLess(timings[2], 0.5,
                        f"median notes add {timings[2]:.3f}s")


if __name__ == "__main__":
    unittest.main()
