"""Tier 6 Group B regression: fact-filename slug collision (B-H1).

Two distinct (category, key) pairs that used to slug to the same
filename — "my-project" vs "my_project", and two keys sharing a
64-char prefix — must both survive write_fact + a round-trip read,
and migrate_from_db must not livelock/raise on colliding rows.
"""
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

from core.memory import memory_files as mf


def _record(category, key, value, kind="fact"):
    return {
        "category": category, "key": key, "kind": kind,
        "source": "user_stated", "provenance": "",
        "created_at": "2026-12-04 10:00:00",
        "updated_at": "2026-12-04 10:00:00",
        "valid_from": "", "valid_to": "",
        "recorded_at": "2026-12-04 10:00:00",
        "supersedes": "", "volatility": "0.3",
        "due_date": "", "last_verified": "", "expires_at": "",
        "value": value,
    }


class SlugCollisionTests(unittest.TestCase):
    def test_dash_vs_underscore_keys_both_survive(self):
        with tempfile.TemporaryDirectory() as tmp:
            mf.write_fact(_record("general", "my-project", "dash value"),
                          base=tmp)
            mf.write_fact(_record("general", "my_project", "underscore value"),
                          base=tmp)
            dash = mf.read_fact("general", "my-project", base=tmp)
            underscore = mf.read_fact("general", "my_project", base=tmp)
            self.assertIsNotNone(dash)
            self.assertIsNotNone(underscore)
            self.assertEqual(dash["value"], "dash value")
            self.assertEqual(underscore["value"], "underscore value")
            records, _skipped = mf.list_facts(base=tmp)
            values = sorted(r["value"] for r in records)
            self.assertEqual(values, ["dash value", "underscore value"])

    def test_shared_64_char_prefix_keys_both_survive(self):
        prefix = "a" * 70
        with tempfile.TemporaryDirectory() as tmp:
            mf.write_fact(_record("general", prefix + "ONE", "first"),
                          base=tmp)
            mf.write_fact(_record("general", prefix + "TWO", "second"),
                          base=tmp)
            self.assertEqual(
                mf.read_fact("general", prefix + "ONE", base=tmp)["value"],
                "first")
            self.assertEqual(
                mf.read_fact("general", prefix + "TWO", base=tmp)["value"],
                "second")

    def test_same_key_different_categories_both_survive(self):
        with tempfile.TemporaryDirectory() as tmp:
            mf.write_fact(_record("general", "q3-report", "general value"),
                          base=tmp)
            mf.write_fact(_record("work", "q3 report", "work value"),
                          base=tmp)
            self.assertEqual(
                mf.read_fact("general", "q3-report", base=tmp)["value"],
                "general value")
            self.assertEqual(
                mf.read_fact("work", "q3 report", base=tmp)["value"],
                "work value")

    def test_migrate_colliding_rows_does_not_livelock(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "facts.db"
            conn = sqlite3.connect(str(db))
            conn.execute(
                "CREATE TABLE facts (id INTEGER PRIMARY KEY, "
                "category TEXT, key TEXT, value TEXT, "
                "created_at TEXT, updated_at TEXT)")
            conn.execute(
                "INSERT INTO facts (category, key, value, created_at, "
                "updated_at) VALUES ('general', 'my-project', "
                "'dash value', '2026-12-04 10:00:00', "
                "'2026-12-04 10:00:00')")
            conn.execute(
                "INSERT INTO facts (category, key, value, created_at, "
                "updated_at) VALUES ('general', 'my_project', "
                "'underscore value', '2026-12-04 10:00:00', "
                "'2026-12-04 10:00:00')")
            conn.commit()
            conn.close()
            # Used to raise RuntimeError("migration verification
            # failed…") on the second colliding row, so no receipt
            # was written and migrate_if_needed retried forever.
            receipt = mf.migrate_from_db(str(db), base=tmp)
            self.assertEqual(receipt["migrated"], 2)
            self.assertTrue(receipt["verified"])
            self.assertEqual(
                mf.read_fact("general", "my-project", base=tmp)["value"],
                "dash value")
            self.assertEqual(
                mf.read_fact("general", "my_project", base=tmp)["value"],
                "underscore value")
            # A receipt exists, so the lazy path does not re-run.
            self.assertIsNone(mf.migrate_if_needed(str(db), base=tmp))

    def test_legacy_slug_only_file_still_reads(self):
        with tempfile.TemporaryDirectory() as tmp:
            legacy_dir = Path(tmp) / "memories" / "general"
            legacy_dir.mkdir(parents=True)
            record = _record("general", "old-key", "legacy value")
            (legacy_dir / "old_key.md").write_bytes(mf.render_record(record))
            got = mf.read_fact("general", "old-key", base=tmp)
            self.assertIsNotNone(got)
            self.assertEqual(got["value"], "legacy value")
            # Writing the fact moves it to the hashed name and
            # drops the legacy file, so the store never lists
            # the same fact twice.
            mf.write_fact(record, base=tmp)
            self.assertFalse((legacy_dir / "old_key.md").exists())
            self.assertEqual(
                mf.read_fact("general", "old-key", base=tmp)["value"],
                "legacy value")

    def test_expired_archive_names_do_not_collide(self):
        with tempfile.TemporaryDirectory() as tmp:
            mf.write_fact(_record("general", "same-key", "v1",
                                  kind="inferred"), base=tmp)
            mf.write_fact(_record("work", "same-key", "v2",
                                  kind="inferred"), base=tmp)
            # Force both records expired: rewrite with an old
            # created/expires pair via new_inferred_record.
            for category in ("general", "work"):
                record = mf.new_inferred_record(
                    category, "same-key", "v-" + category,
                    created="2020-01-01")
                mf.write_fact(record, base=tmp)
            archived = mf.sweep_expired(base=tmp, today="2026-12-04")
            self.assertEqual(len(archived), 2)
            self.assertEqual(len(set(archived)), 2)
            expired_dir = Path(tmp) / "memories" / "_expired"
            self.assertEqual(
                len(list(expired_dir.glob("*.md"))), 2)


if __name__ == "__main__":
    unittest.main()
