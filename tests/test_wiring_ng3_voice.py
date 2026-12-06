"""Wiring follow-up fix NG-3 (audit 5, §3): rights-ledger list + update.

Every test drives the real funnel (tools.execute), the way a voice
command does: no handler is called directly at the funnel boundary.
The only fakes are the seams the production code already owns (the
temp DATA_DIR, the temp receipts store, the always-yes confirm
handler for the gated update) — the voice path itself is real,
including the confirm gate: a gated tool with no approval runs
nothing.

Voice proof:
  NG-3  "List my licensed assets" -> the ledger, read back
        (creative_rights_list; capped at 5 spoken, total named)
  NG-3  "Update asset 3 licensor to X" -> the correction,
        confirmed (creative_rights_update; confirm-gated T2)
  NG-3  empty ledger -> an honest empty line, never an invented
        asset; an unknown field / a missing asset -> an honest
        refusal, nothing written.
"""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import core.confirm_gate as confirm_gate
from core import senses_log as _sl
from core.funnel.tools_gate import set_session_provenance
from core.funnel.tools_handlers import reset_tool_budget
from core.funnel.tools_registry import tools


def setUpModule():  # noqa: N802 -- unittest module hook
    # Merge to main #3 (2026-12-06): the funnel's tool-call safety
    # budget (120 calls / 60 s) is process-global. Without a
    # per-module reset, this file's calls add to the previous files'
    # when several voice test files run in one pytest process, and
    # the brake refuses later calls. Same pattern as the gate file
    # and test_wiring_wave3a_proof_chains.py.
    reset_tool_budget()


def tearDownModule():  # noqa: N802 -- unittest module hook
    reset_tool_budget()


def _call(name, args, approve=False):
    """One funnel call, the way a voice command makes it."""
    confirm_gate.clear_handler()
    if approve:
        confirm_gate.register_handler(lambda n, s: True)
    try:
        return tools.execute(name, dict(args))
    finally:
        confirm_gate.clear_handler()


def _result(payload):
    assert payload.get("status") == "success", payload
    return payload.get("result")


def _payload(result):
    """A handler's JSON string (or an already-parsed dict)."""
    if isinstance(result, str):
        return json.loads(result)
    return result


class _TmpData(unittest.TestCase):
    """A temp DATA_DIR (core.config patch) shared by the rows
    whose handlers read the real data dir."""

    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)
        self._cfg = mock.patch("core.config.DATA_DIR",
                               self.data_dir)
        self._cfg.start()
        # The receipts store is a lazy per-process singleton whose
        # path resolves from DATA_DIR at construction: drop it
        # here so this test's funnel receipts land in the tmp dir
        # (not the real data/ file), and drop it again in
        # tearDown so the restored DATA_DIR is re-resolved.
        from core import tool_receipts as _tr

        self._tr = _tr
        _tr.reset_default()
        _sl.reset_session_state()
        # A voice turn the owner started (push-to-talk marks the
        # session "user"): without this the provenance lock gates
        # every state-changing tool, and the voice path is never
        # reached. Restored to "unknown" in tearDown so no other
        # suite inherits a proven session.
        set_session_provenance("user")
        # Cross-suite pollution guard (Wave 4f): the Rule-of-Two
        # session budget and the injection taint are process-global
        # and survive across test modules. Each test starts from a
        # fresh user turn.
        from core import injection as _inj
        from core.funnel import rule_of_two as _rot
        _inj.clear_taint(force=True)
        _rot.reset_for_tests()

    def tearDown(self):
        set_session_provenance("unknown")
        _sl.reset_session_state()
        self._cfg.stop()
        self._tr.reset_default()
        self._tmp.cleanup()
        super().tearDown()


# ---------------------------------------------------------------------------
# NG-3 — rights ledger: "List my licensed assets" / "Update asset N ..."
# ---------------------------------------------------------------------------

class RightsLedgerListUpdateTests(_TmpData):

    def _add(self, source, licensor, licence_name):
        payload = _payload(_result(_call(
            "creative_rights_add",
            {"source": source, "licensor": licensor,
             "licence_name": licence_name}, approve=True)))
        self.assertEqual(payload.get("status"), "ok", payload)
        return payload["asset_id"]

    def _list(self):
        return _payload(_result(_call("creative_rights_list", {})))

    def _ledger_row(self, asset_id):
        from core import creative_rights_ledger as _ledger

        return _ledger.get_asset(
            str(self.data_dir / "rights_ledger.db"), asset_id)

    def test_empty_ledger_is_honest(self):
        # NG-3: an empty ledger is an honest empty line, never an
        # invented asset.
        listed = self._list()
        self.assertEqual(listed.get("status"), "ok", listed)
        self.assertEqual(listed.get("total"), 0)
        self.assertEqual(listed.get("assets"), [])
        self.assertIn("rights ledger is empty", listed["speech"])

    def test_list_reads_back_added_assets(self):
        # NG-3 voice proof: "List my licensed assets" -> the
        # ledger, read back.
        self._add("looperman-loop-042", "Looperman",
                  "Looperman default non-commercial")
        self._add("suno-track-7", "Suno", "cc-by-4.0")
        listed = self._list()
        self.assertEqual(listed.get("status"), "ok", listed)
        self.assertEqual(listed.get("total"), 2)
        self.assertEqual(len(listed["assets"]), 2)
        speech = listed["speech"]
        self.assertIn("You have 2 licensed assets:", speech)
        self.assertIn("looperman-loop-042", speech)
        self.assertIn("Looperman", speech)
        self.assertIn("suno-track-7", speech)
        self.assertIn("cc-by-4.0", speech)

    def test_list_capped_at_five_with_total_named(self):
        # NG-3 / W-88 pattern: at most 5 spoken, the total always
        # named.
        for i in range(7):
            self._add("asset-%d" % (i + 1), "Licensor %d" % (i + 1),
                      "cc-by-4.0")
        listed = self._list()
        self.assertEqual(listed.get("total"), 7)
        self.assertEqual(len(listed["assets"]), 5)
        speech = listed["speech"]
        self.assertIn("You have 7 licensed assets:", speech)
        self.assertIn("asset-1", speech)
        self.assertIn("asset-5", speech)
        self.assertNotIn("asset-6", speech)
        self.assertIn("and 2 more in the ledger", speech)

    def test_update_corrects_a_field(self):
        # NG-3 voice proof: "Update asset 1 licensor to Acme" ->
        # the correction, confirmed — and the list reads the new
        # value back, not the old one.
        asset_id = self._add("looperman-loop-042", "Looperman",
                             "Looperman default non-commercial")
        updated = _payload(_result(_call(
            "creative_rights_update",
            {"asset_id": asset_id, "field": "licensor",
             "value": "Acme Music"}, approve=True)))
        self.assertEqual(updated.get("status"), "ok", updated)
        self.assertEqual(updated.get("asset_id"), asset_id)
        self.assertEqual(updated.get("field"), "licensor")
        self.assertEqual(updated.get("value"), "Acme Music")
        self.assertIn("Updated asset %d: licensor is now Acme Music."
                      % asset_id, updated["speech"])
        listed = self._list()
        self.assertEqual(listed["assets"][0]["licensor"], "Acme Music")
        self.assertIn(
            "#%d — looperman-loop-042 (Acme Music, Looperman "
            "default non-commercial)" % asset_id, listed["speech"])

    def test_update_boolean_field(self):
        # NG-3: the yes/no fields take a yes/no word by voice.
        asset_id = self._add("suno-track-7", "Suno", "cc-by-4.0")
        updated = _payload(_result(_call(
            "creative_rights_update",
            {"asset_id": asset_id,
             "field": "attribution_required",
             "value": "yes"}, approve=True)))
        self.assertEqual(updated.get("status"), "ok", updated)
        self.assertIs(updated.get("value"), True)
        self.assertIn("attribution_required is now yes",
                      updated["speech"])
        self.assertEqual(
            self._ledger_row(asset_id)["attribution_required"], 1)

    def test_update_missing_asset_is_honest(self):
        # NG-3: correcting an asset that is not in the ledger is
        # an honest refusal, not a silent no-op.
        updated = _payload(_result(_call(
            "creative_rights_update",
            {"asset_id": 99, "field": "licensor",
             "value": "Acme Music"}, approve=True)))
        self.assertEqual(updated.get("status"), "error", updated)
        self.assertIn("no asset with id 99", updated["message"])

    def test_update_unknown_field_is_refused(self):
        # NG-3: the leaf's allowlist (and the schema enum) refuse
        # an unknown field — a correction can never smuggle in a
        # field the ledger does not own.
        asset_id = self._add("looperman-loop-042", "Looperman",
                             "Looperman default non-commercial")
        payload = _call("creative_rights_update",
                        {"asset_id": asset_id, "field": "bogus",
                         "value": "x"}, approve=True)
        self.assertNotEqual(payload.get("status"), "success", payload)
        self.assertEqual(
            self._ledger_row(asset_id)["licensor"], "Looperman")
        # The leaf leg, directly: update_asset raises on an
        # unknown field.
        from core import creative_dev_social_t2 as _t2

        with self.assertRaises(ValueError):
            _t2.update_asset(None, asset_id, "bogus", "x")

    def test_update_without_approval_writes_nothing(self):
        # NG-3: the update is confirm-gated (T2, write parity
        # with creative_rights_add) — no approval, no write.
        asset_id = self._add("looperman-loop-042", "Looperman",
                             "Looperman default non-commercial")
        payload = _call("creative_rights_update",
                        {"asset_id": asset_id, "field": "licensor",
                         "value": "Acme Music"})
        self.assertNotEqual(payload.get("status"), "success", payload)
        self.assertEqual(
            self._ledger_row(asset_id)["licensor"], "Looperman")


if __name__ == "__main__":
    unittest.main()
