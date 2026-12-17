import json
import tempfile
import unicodedata
import unittest
from pathlib import Path

import core.skills_admin_helpers as admin_helpers
import core.skills_admin_schedules as schedules
import core.skills_money_helpers as money_helpers
import core.skills_notes as notes_mod
from core import dagflow
from core.memory import people
from core.memory.memory import MemoryStore


class _StoreCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.store = MemoryStore(self.dir / "assistant.db")
        self._old = []
        for module in (money_helpers, notes_mod, admin_helpers,
                       schedules):
            self._old.append((module, module._store))
            module._store = lambda: self.store

    def tearDown(self):
        for module, old in self._old:
            module._store = old
        self._tmp.cleanup()


class NoteContextAndShapes(_StoreCase):
    def test_pin_and_edit_keep_capture_context(self):
        notes_mod.notes("add", text="alpha body", title="Alpha",
                        context="Chrome - Docs")
        entry = notes_mod._load_notes()[0][0]
        ok, _msg = notes_mod._set_note_pinned(entry["key"], True)
        self.assertTrue(ok)
        self.assertEqual(
            notes_mod._load_notes()[0][0]["context"], "Chrome - Docs")
        ok, _msg = notes_mod._edit_note_by_key(
            entry["key"], "Alpha2", "alpha body v2")
        self.assertTrue(ok)
        saved = notes_mod._load_notes()[0][0]
        self.assertEqual(saved["context"], "Chrome - Docs")
        self.assertTrue(saved["pinned"])

    def test_broken_stored_shapes_counted_not_coerced(self):
        self.store.save_fact("notes", "20990101-000000", json.dumps(
            {"title": "Ghost", "text": "boo", "pinned": "false",
             "edited": {"x": 1}, "context": ["a"]}))
        self.store.save_fact("notes", "20990102-000000", json.dumps(
            {"title": 42, "text": 123}))
        notes_mod.notes("add", text="real body", title="Real")
        entries, broken = notes_mod._load_notes()
        self.assertEqual(broken, 2)
        self.assertEqual([e["title"] for e in entries], ["Real"])
        self.assertIn("couldn't be read", notes_mod.notes("list"))

    def test_index_must_be_a_whole_number(self):
        notes_mod.notes("add", text="only body", title="Only")
        for index in (1.9, "1.5", True, float("inf"), float("nan")):
            with self.subTest(index=index):
                out = notes_mod.notes("remove", index=index)
                self.assertIn("number", out)
                self.assertEqual(len(notes_mod._load_notes()[0]), 1)
        self.assertIn("Note 1", notes_mod.notes("read", index=1.0))


class NoteTitlesAndTags(_StoreCase):
    def test_duplicate_titles_disclosed_and_distinguished(self):
        notes_mod.notes("add", text="first body here", title="Same")
        out = notes_mod.notes("add", text="second body here",
                              title="Same")
        self.assertIn("2 notes now share that title", out)
        listed = notes_mod.notes("list")
        self.assertIn("first body here", listed)
        self.assertIn("second body here", listed)

    def test_rename_into_existing_title_disclosed(self):
        notes_mod.notes("add", text="one body", title="Taken")
        notes_mod.notes("add", text="two body", title="Other")
        entry = [e for e in notes_mod._load_notes()[0]
                 if e["title"] == "Other"][0]
        ok, msg = notes_mod._edit_note_by_key(
            entry["key"], "Taken", "two body")
        self.assertTrue(ok)
        self.assertIn("share that title", msg)

    def test_hashtag_search_matches_only_tagged_notes(self):
        notes_mod.notes("add", text="work stuff plain", title="Plain")
        notes_mod.notes("add", text="tagged #work only", title="Tagged")
        out = notes_mod.notes("search", query="#work")
        self.assertIn("Tagged", out)
        self.assertNotIn("Plain", out)
        out = notes_mod.notes("search", query="#work tagged")
        self.assertIn("Tagged", out)
        out = notes_mod.notes("search", query="#missing")
        self.assertIn("No notes mention", out)


class ListIdentityAndNumbers(_StoreCase):
    def test_unicode_spellings_are_one_entry(self):
        nfc = unicodedata.normalize("NFC", "Cafe\u0301 mug")
        nfd = unicodedata.normalize("NFD", "Cafe\u0301 mug")
        notes_mod.wishlist("add", item=nfc)
        out = notes_mod.wishlist("add", item=nfd)
        self.assertIn("already on your wishlist", out)
        self.assertEqual(len(notes_mod._load_wishlist()[0]), 1)
        notes_mod.watchlist(
            "add", title=unicodedata.normalize("NFC", "Ame\u0301lie"))
        out = notes_mod.watchlist(
            "add", title=unicodedata.normalize("NFD", "Ame\u0301lie"))
        self.assertIn("already on your watchlist", out)
        notes_mod.goal_tracker(
            "add", name=unicodedata.normalize("NFC", "Cafe\u0301 run"),
            target=10)
        out = notes_mod.goal_tracker(
            "add", name=unicodedata.normalize("NFD", "Cafe\u0301 run"),
            target=10)
        self.assertIn("already a goal", out)
        notes_mod.wishlist("add", item="Stra\u00dfe lamp")
        out = notes_mod.wishlist("add", item="STRASSE LAMP")
        self.assertIn("already on your wishlist", out)

    def test_unreadable_price_disclosed_not_silent(self):
        for price in (float("inf"), float("nan"), True, "abc"):
            with self.subTest(price=price):
                out = notes_mod.wishlist(
                    "add", item=f"thing {price}", price=price)
                self.assertIn("price could not be read", out)
        for entry in notes_mod._load_wishlist()[0]:
            self.assertIsNone(entry["price"])

    def test_stored_non_finite_numbers_never_listed_as_facts(self):
        self.store.save_fact(
            "wishlist", "nanitem",
            '{"item": "nanitem", "price": NaN}')
        self.store.save_fact(
            "goals", "nangoal",
            '{"name": "nangoal", "target": NaN, "progress": Infinity}')
        self.store.save_fact(
            "goals", "infgoal",
            '{"name": "infgoal", "target": Infinity, "progress": 5}')
        self.assertIn("nanitem", notes_mod.wishlist("list"))
        self.assertNotIn("nan", notes_mod.wishlist("list").split(
            "nanitem")[1][:10])
        goals = notes_mod.goal_tracker("list")
        self.assertIn("couldn't be read", goals)
        self.assertNotIn("inf of", goals)

    def test_remove_missing_names_are_capped(self):
        for i in range(300):
            self.store.save_fact("wishlist", f"bulk{i:04d}", json.dumps(
                {"item": f"bulk item {i}", "price": None}))
        out = notes_mod.wishlist("remove", item="not there")
        self.assertIn("and 280 more", out)
        self.assertLess(len(out), 1000)


class ServiceOverdue(_StoreCase):
    def test_interval_must_be_whole_months(self):
        for months in (2.5, True, float("inf"), float("nan"), 601):
            with self.subTest(months=months):
                out = schedules.service_schedule(
                    "save", item="car", last_done="2026-01-01",
                    every_months=months)
                self.assertIn("whole number of months", out)
        self.assertEqual(schedules._load_services()[0], [])

    def test_future_last_done_refused(self):
        out = schedules.service_schedule(
            "save", item="bike", last_done="2999-01-01",
            every_months=6)
        self.assertIn("in the future", out)
        self.assertEqual(schedules._load_services()[0], [])

    def test_one_broken_record_does_not_kill_the_list(self):
        self.store.save_fact("service", "ghost", json.dumps(
            {"item": "ghost", "last_done": "junk",
             "every_months": float("inf"), "next_due": "2020-01-01"}))
        schedules.service_schedule(
            "save", item="car", last_done="2026-01-31",
            every_months=1)
        listed = schedules.service_schedule("list")
        self.assertIn("car", listed)
        self.assertIn("ghost", listed)
        self.assertIn("Overdue (2)", schedules.maintenance_due())

    def test_maintenance_and_list_caps_name_the_remainder(self):
        for i in range(200):
            self.store.save_fact("service", f"svc{i:04d}", json.dumps(
                {"item": f"svc {i}", "last_done": "2020-01-01",
                 "every_months": 1, "next_due": "2020-02-01"}))
        due = schedules.maintenance_due()
        self.assertIn("Overdue (200)", due)
        self.assertIn("150 more due items not shown", due)
        listed = schedules.service_schedule("list")
        self.assertIn("150 more schedules not shown", listed)


class DagDependencies(unittest.TestCase):
    def _workflow(self, tasks):
        return dagflow.Workflow.from_dict(
            {"workflow_id": "w1", "tasks": tasks})

    def test_depends_on_must_be_a_list_of_ids(self):
        for depends_on in ("b", {"b": 1}, [1, None], [""]):
            with self.subTest(depends_on=depends_on):
                with self.assertRaises(ValueError):
                    self._workflow([
                        {"task_id": "a", "tool": "notes",
                         "depends_on": depends_on},
                        {"task_id": "b", "tool": "notes"}])

    def test_duplicate_dependencies_collapse(self):
        workflow = self._workflow([
            {"task_id": "a", "tool": "notes"},
            {"task_id": "b", "tool": "notes",
             "depends_on": ["a", "a"]}])
        self.assertEqual(workflow.tasks["b"].depends_on, ["a"])
        self.assertEqual(
            workflow.validate(known_tools={"notes"}), [])
        self.assertEqual(workflow.get_execution_order(), ["a", "b"])

    def test_cycle_and_unknown_dependency_still_refuse(self):
        workflow = self._workflow([
            {"task_id": "a", "tool": "notes", "depends_on": ["b"]},
            {"task_id": "b", "tool": "notes", "depends_on": ["a"]}])
        errors = workflow.validate(known_tools={"notes"})
        self.assertTrue(any("Cycle" in e for e in errors))
        workflow = self._workflow([
            {"task_id": "a", "tool": "notes", "depends_on": ["zzz"]}])
        errors = workflow.validate(known_tools={"notes"})
        self.assertTrue(any("zzz" in e for e in errors))

    def test_broken_task_shapes_refuse_plainly(self):
        cases = [
            {"task_id": "", "tool": "notes"},
            {"task_id": "a", "tool": 123},
            {"task_id": "a", "tool": "notes", "args": [1, 2]},
            {"task_id": "a", "tool": "notes",
             "retries": float("nan")},
            {"task_id": "a", "tool": "notes", "retries": 2.5},
            {"task_id": "a", "tool": "notes", "retries": True},
            {"task_id": "a", "tool": "notes", "timeout": True},
            {"task_id": "a", "tool": "notes", "trigger_rule": 3},
        ]
        for task in cases:
            with self.subTest(task=task):
                with self.assertRaises(ValueError):
                    self._workflow([task])

    def test_non_finite_args_are_not_json(self):
        workflow = self._workflow([
            {"task_id": "a", "tool": "notes",
             "args": {"x": float("nan")}}])
        errors = workflow.validate(known_tools={"notes"})
        self.assertTrue(any("JSON" in e for e in errors))


class PromiseOverdue(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_invalid_due_date_refused_and_nothing_saved(self):
        for due in ("next Friday", "2026-13-45", "2026-02-30"):
            with self.subTest(due=due):
                with self.assertRaises(ValueError):
                    people.write_promise(
                        "Mum", "call her", due_date=due,
                        base=self.base)
        self.assertEqual(
            people.overdue_promises("2999-01-01", base=self.base), [])

    def test_datetime_due_date_normalises_to_a_day(self):
        people.write_promise(
            "Mum", "call her",
            due_date="2020-01-02T10:00:00+05:30", base=self.base)
        overdue = people.overdue_promises(
            "2020-01-03", base=self.base)
        self.assertEqual(len(overdue), 1)
        self.assertRegex(overdue[0]["due_date"], r"^\d{4}-\d{2}-\d{2}$")

    def test_overdue_compares_real_dates(self):
        people.write_promise(
            "A", "old", due_date="2020-01-01", base=self.base)
        people.write_promise(
            "B", "today", due_date="2020-01-03", base=self.base)
        people.write_promise(
            "C", "future", due_date="2020-01-04", base=self.base)
        people.write_promise("D", "undated", base=self.base)
        overdue = people.overdue_promises(
            "2020-01-03", base=self.base)
        self.assertEqual(
            [r["due_date"] for r in overdue], ["2020-01-01"])
        overdue = people.overdue_promises(
            "not-a-date", base=self.base)
        self.assertTrue(all(
            r["due_date"] < "2999" for r in overdue))


if __name__ == "__main__":
    unittest.main()
