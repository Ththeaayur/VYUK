"""Phase 21 §10 — digital legacy. The record is encrypted with
the STORED backup passphrase (injected here); there is no
passphrase parameter anywhere — a passphrase argument would land
in the funnel's audit record in plaintext. Tests use a temp data
dir and a record_family chain pointed at it.
"""

import json
import tempfile
import unittest
from pathlib import Path

from core import phase21_tools as p21
from core import record_family as rf


class FakeStore:
    """The memory-fact mirror's store: records what was saved."""

    def __init__(self):
        self.facts = []

    def save_fact(self, category, key, value, source="user"):
        self.facts.append((category, key, value))
        return True


class LegacyTests(unittest.TestCase):
    def setUp(self):
        self._saved = dict(p21._PHASE21_INJECT)
        self._tmp = tempfile.TemporaryDirectory()
        self._saved_data_dir = p21._DATA_DIR
        p21._DATA_DIR = Path(self._tmp.name)
        self.passphrase = ["test-passphrase-123"]
        p21._PHASE21_INJECT["legacy_passphrase"] = (
            lambda: self.passphrase[0])
        self.store = FakeStore()
        p21._PHASE21_INJECT["legacy_store"] = lambda: self.store
        rf.configure(data_dir=Path(self._tmp.name))

    def tearDown(self):
        rf.reset_configuration()
        p21._PHASE21_INJECT.clear()
        p21._PHASE21_INJECT.update(self._saved)
        p21._DATA_DIR = self._saved_data_dir
        self._tmp.cleanup()

    def _record(self, **kw):
        return json.loads(p21.legacy_record_handler(**kw))

    def _set(self, question, answer):
        result = self._record(action="set", question=question,
                              answer=answer)
        self.assertTrue(result["ok"], result)
        return result

    def test_status_with_no_record(self):
        result = json.loads(p21.legacy_status_handler())
        self.assertTrue(result["ok"])
        self.assertIn("No legacy record yet", result["message"])

    def test_set_without_passphrase_refuses(self):
        self.passphrase[0] = None
        result = self._record(action="set", question="scope",
                              answer="everything")
        self.assertFalse(result["ok"])
        self.assertIn("backup passphrase", result["message"])

    def test_set_records_and_meta_tracks_decided(self):
        result = self._set("beneficiary", "Mum")
        self.assertIn("Mum", result["message"])
        self.assertIn("Still undecided", result["message"])
        meta = json.loads(
            (Path(self._tmp.name) / "phase21-legacy-meta.json")
            .read_text())
        self.assertEqual(meta["decided"], ["beneficiary"])
        self.assertEqual(len(meta["undecided"]), 5)
        # The blob never holds the answer in plaintext.
        blob = (Path(self._tmp.name) / "phase21-legacy.vyukbk1") \
            .read_bytes()
        self.assertTrue(blob.startswith(b"VYUKBK1"))
        self.assertNotIn(b"Mum", blob)
        # The mirror fact carries metadata only — no answer, no name.
        self.assertEqual(len(self.store.facts), 1)
        _category, _key, value = self.store.facts[0]
        self.assertNotIn("Mum", value)
        self.assertIn("beneficiary", value)

    def test_get_reads_back_verbatim(self):
        self._set("beneficiary", "Mum")
        self._set("scope", "memories only")
        result = self._record(action="get")
        self.assertTrue(result["ok"], result)
        self.assertIn("Who gets your VYUK memories: Mum",
                      result["message"])
        self.assertIn("What do they get: memories only",
                      result["message"])
        self.assertIn("undecided", result["message"])

    def test_wrong_passphrase_cannot_open(self):
        self._set("beneficiary", "Mum")
        self.passphrase[0] = "a-different-passphrase"
        result = self._record(action="get")
        self.assertFalse(result["ok"])
        self.assertIn("could not be opened", result["message"])

    def test_unknown_question_refused(self):
        result = self._record(action="set", question="heir",
                              answer="Mum")
        self.assertFalse(result["ok"])

    def test_test_trigger_refuses_undecided(self):
        result = self._record(action="test")
        self.assertFalse(result["ok"])
        self.assertIn("haven't decided", result["message"])
        self.assertIn("Who gets your VYUK memories",
                      result["message"])

    def test_test_trigger_exports_copy_and_ledgers(self):
        self._set("beneficiary", "Mum")
        self._set("scope", "everything")
        self._set("handover", "in person (a file)")
        before = set(Path(self._tmp.name).iterdir())
        result = self._record(action="test")
        self.assertTrue(result["ok"], result)
        self.assertIn("Nothing was wiped", result["message"])
        bundle = Path(result["bundle"])
        self.assertTrue(bundle.is_file())
        self.assertTrue(bundle.read_bytes().startswith(b"VYUKBK1"))
        # The export is a copy: the pre-existing files are untouched.
        self.assertTrue(before <= set(Path(self._tmp.name).iterdir()))
        entries = rf.read_events("legacy")
        self.assertEqual(len(entries), 1)
        data = entries[0].get("data") or {}
        self.assertEqual(data.get("mode"), "test")
        self.assertEqual(data.get("beneficiary"), "Mum")
        self.assertIn("nothing", str(data.get("wiped")))

    def test_barred_invoker_refused(self):
        self._set("beneficiary", "Mum")
        self._set("scope", "everything")
        self._set("handover", "in person (a file)")
        self._set("barred", "Ravi")
        result = self._record(action="test", invoked_by="Ravi")
        self.assertFalse(result["ok"])
        self.assertIn("barred", result["message"])
        # Case-insensitive, and the owner themselves still passes.
        result = self._record(action="test", invoked_by="ravi")
        self.assertFalse(result["ok"])
        result = self._record(action="test")
        self.assertTrue(result["ok"], result)

    def test_status_all_decided(self):
        for question, answer in (
                ("beneficiary", "Mum"), ("scope", "everything"),
                ("delete", "nothing"), ("barred", "nobody"),
                ("trigger", "my own instruction"),
                ("handover", "in person (a file)")):
            self._set(question, answer)
        result = json.loads(p21.legacy_status_handler())
        self.assertIn("all six questions decided", result["message"])


if __name__ == "__main__":
    unittest.main()
