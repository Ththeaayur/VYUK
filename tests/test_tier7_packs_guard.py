"""Tier 7 Group E regression suite: the pack guards, the
gallery signature, the skill-gate caps, the journal seam, and
the admin honest-save / delete surface.

Every test pins a Tier 7 fix against its pre-fix behaviour
(a failing registrar killing startup, a bad plugin aborting
the rest, an unsigned gallery entry admitted by fiat, a
zip bomb read whole, a self-supplied confirmed=True
reconciling, a lost save claimed as saved, a borrow
overwrite, a warehouse move that debits and then lies).
All behavioural checks run against tempfile stores or fakes
— they never touch the tree's data/.

Run from the tree root with PYTHONPATH=. :
    python -m pytest tests/test_tier7_packs_guard.py -q
"""

import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

TREE = Path(__file__).resolve().parent.parent


def _temp_store(monkey=None):
    """A real MemoryStore on a temp file, returned with its
    temp dir (the caller keeps the dir alive)."""
    from core.memory.memory import MemoryStore
    tmp = tempfile.TemporaryDirectory()
    store = MemoryStore(Path(tmp.name) / "m.db")
    return tmp, store


def _install_temp_admin_store(test):
    """Point the admin helpers at a temp MemoryStore for the
    duration of one test; returns (tmpdir, store).

    The seam is patched in every namespace that resolves it:
    helpers._store (used by _save/_load/_delete_fact_by_key)
    AND skills_admin_schedules._store (delete_contact_detail
    and emergency_card import _store into their own module
    namespace — test_ui_p3.py patches that name the same way).
    """
    import core.skills_admin_helpers as helpers
    import core.skills_admin_schedules as schedules
    tmp, store = _temp_store()
    test.addCleanup(tmp.cleanup)
    orig_helpers = helpers._store
    helpers._store = lambda: store
    test.addCleanup(setattr, helpers, "_store", orig_helpers)
    orig_schedules = schedules._store
    schedules._store = lambda: store
    test.addCleanup(setattr, schedules, "_store", orig_schedules)
    return tmp, store


class TestPackGuard(unittest.TestCase):
    def setUp(self):
        from core.funnel import pack_registration as pr
        self._pr = pr
        self._saved = list(pr.PACK_REGISTRATION_FAILURES)
        pr.PACK_REGISTRATION_FAILURES.clear()

    def tearDown(self):
        self._pr.PACK_REGISTRATION_FAILURES[:] = self._saved

    def test_failing_registrar_does_not_kill_import(self):
        # Tier 7 (E-H1): a registrar that raises mid-pack
        # lands in PACK_REGISTRATION_FAILURES with the tools
        # it did register, and the packs after it still run.
        from core.funnel.tools_registry import _register_packs

        class FakeRegistry:
            def __init__(self):
                self._tools = {}

            def register(self, name, description="",
                         parameters=None, handler=None):
                self._tools[name] = {"handler": handler}

            def _register_good_tools(self):
                self.register(name="good_tool",
                              handler=lambda: "ok")

            def _register_bad_tools(self):
                self.register(name="partial_tool",
                              handler=lambda: "ok")
                raise ValueError("boom in the bad pack")

            def _register_good2_tools(self):
                self.register(name="good_tool_2",
                              handler=lambda: "ok")

        fake = FakeRegistry()
        _register_packs(registry=fake, packs=[
            ("good", "_register_good_tools"),
            ("bad", "_register_bad_tools"),
            ("good2", "_register_good2_tools"),
        ])
        self.assertIn("good_tool", fake._tools)
        self.assertIn("good_tool_2", fake._tools)
        self.assertIn("partial_tool", fake._tools)
        failures = [f for f in
                    self._pr.PACK_REGISTRATION_FAILURES
                    if f["pack"] == "_register_bad_tools"]
        self.assertEqual(len(failures), 1)
        self.assertEqual(failures[0]["partial"], ["partial_tool"])
        self.assertIn("ValueError", failures[0]["error"])

    def test_load_plugins_isolates_bad_plugin(self):
        # Tier 7 (E-H2): one bad plugin records a failure
        # and the plugins after it still register; the gate
        # class is set only for the ones that landed.
        import core.plugin_loader as loader
        from core.funnel.tools_handlers_data_services import (
            ToolHandlersDataServicesMixin)
        from core.funnel.tools_handlers_data_services import (
            _PLUGIN_GATE_CLASS)

        def good_handler():
            return "ok"

        discovered = [
            {"name": "good_a", "description": "",
             "parameters": {"type": "object", "properties": {}},
             "_handler": good_handler, "_gate_class": "gated"},
            {"name": "bad_plugin", "description": "",
             "parameters": {"type": "object", "properties": {}},
             "_handler": good_handler, "_gate_class": "gated"},
            {"name": "good_b", "description": "",
             "parameters": {"type": "object", "properties": {}},
             "_handler": good_handler, "_gate_class": "gated"},
        ]
        orig = loader.discover_plugins
        loader.discover_plugins = (
            lambda existing_names=None: list(discovered))
        self.addCleanup(setattr, loader, "discover_plugins", orig)

        class FakeRegistry:
            def __init__(self):
                self._tools = {}

            def register(self, name, description="",
                         parameters=None, handler=None):
                if name == "bad_plugin":
                    raise ValueError("boom in register")
                self._tools[name] = {"handler": handler}

        fake = FakeRegistry()
        saved_gate = dict(_PLUGIN_GATE_CLASS)
        gate_seen = {}
        try:
            ToolHandlersDataServicesMixin.load_plugins(fake)
            gate_seen.update(_PLUGIN_GATE_CLASS)
        finally:
            _PLUGIN_GATE_CLASS.clear()
            _PLUGIN_GATE_CLASS.update(saved_gate)
        self.assertIn("good_a", fake._tools)
        self.assertIn("good_b", fake._tools)
        self.assertNotIn("bad_plugin", fake._tools)
        self.assertEqual(gate_seen.get("good_a"), "gated")
        self.assertEqual(gate_seen.get("good_b"), "gated")
        self.assertNotIn("bad_plugin", gate_seen)
        failures = [f for f in
                    self._pr.PACK_REGISTRATION_FAILURES
                    if f["pack"] == "load_plugins"]
        self.assertTrue(any(f["item"] == "bad_plugin"
                            for f in failures))

    def test_admin_save_raises_when_write_does_not_land(self):
        # Tier 7 (E-H5): _save raises RuntimeError when the
        # store reports the write did not land, instead of
        # returning an "existed" bool the handlers would read
        # as "Saved".
        import core.skills_admin_helpers as helpers

        class NeverLandingStore:
            def get_fact(self, category, key):
                return None

            def save_fact(self, category, key, value):
                return False

            def get_all_facts(self):
                return []

        orig = helpers._store
        helpers._store = lambda: NeverLandingStore()
        try:
            with self.assertRaises(RuntimeError):
                helpers._save("gift", "someone | idea",
                              {"person": "X", "idea": "Y"})
        finally:
            helpers._store = orig


class TestGallerySignature(unittest.TestCase):
    def _entry(self):
        from core.skill_gallery import make_entry
        return make_entry(
            "demo", "1.0", ["read"], "demo card", ["step one"],
            {"SKILL.md": b"# demo\nDo a thing.\n"})

    def test_unsigned_entry_is_refused(self):
        # Tier 7 (E-H4): make_entry no longer defaults to the
        # "signed-by-first-party" placeholder — an unsigned
        # entry is refused, not admitted by fiat.
        from core.skill_gallery import admission_refusal
        entry = self._entry()
        self.assertEqual(entry["signature"], "signed-by-first-party")
        self.assertIsNotNone(admission_refusal(entry, "any-pin"))

    def test_placeholder_signature_is_refused(self):
        from core.skill_gallery import admission_refusal
        entry = self._entry()
        entry["signature"] = "signed-by-first-party"
        self.assertIsNotNone(admission_refusal(entry, "any-pin"))

    def test_signed_entry_admits_with_real_pin(self):
        # A real Ed25519 signature over the pinned hashes,
        # with the catalogue pinning the signer's public key,
        # is admitted.
        from core import skill_signing as ss
        from core.skill_gallery import (
            admission_refusal, sign_entry)
        seed = bytes(range(32))
        pin = ss.key_id_for_public_key(ss.public_key_from_seed(seed))
        entry = self._entry()
        entry["signer_key_id"] = pin
        sign_entry(entry, seed)
        self.assertIsNone(admission_refusal(
            entry, pin,
            public_key=ss.public_key_from_seed(seed)))

    def test_tampered_entry_is_refused(self):
        from core import skill_signing as ss
        from core.skill_gallery import (
            admission_refusal, sign_entry)
        seed = bytes(range(32))
        pin = ss.key_id_for_public_key(ss.public_key_from_seed(seed))
        entry = self._entry()
        sign_entry(entry, seed)
        entry["files"]["SKILL.md"] = b"# demo\nDo a THING.\n"
        self.assertIsNotNone(admission_refusal(entry, pin))


class TestSkillGateCaps(unittest.TestCase):
    def test_archive_bomb_is_refused_without_full_read(self):
        # Tier 7 (M7): a zip member that decompresses past the
        # 8 MB cap is refused as archive-oversize — the scan
        # never holds the whole member in memory.
        from core.skill_gate_scan import scan_skill_dir
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "SKILL.md").write_text("# demo\n", encoding="utf-8")
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w",
                                 zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("zeros.bin", b"\x00" * (9 * 1024 * 1024))
            (root / "payload.zip").write_bytes(buf.getvalue())
            result = scan_skill_dir(root)
        self.assertFalse(result["admitted"])
        codes = [f["code"] for f in result["findings"]]
        self.assertIn("archive-oversize", codes)


class TestJournalSeam(unittest.TestCase):
    def test_confirmed_true_without_handler_reconciles_nothing(self):
        # Tier 7 (M11): a self-supplied confirmed=True no
        # longer runs reconcile — without a real confirmation
        # handler the seam refuses and the unknown entry stays
        # unknown.
        from core import tool_receipts as tr
        from core.desktop import action_journal as aj
        from core.funnel.tools_registry import tools
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "journal.jsonl"
            store = tr.install_store(path)
            try:
                receipt = tr.try_record_attempt(
                    tool="send_email", args={"to": "x@example.test"})
                self.assertIsNotNone(receipt)
                self.assertTrue(tr.try_mark_dispatched(receipt))
                result = tools.journal_action(
                    "reconcile", receipt_id=receipt["receipt_id"],
                    store_path=str(path), confirmed=True,
                    happened=True, verification="checked by hand",
                    confirmed_by="user")
            finally:
                tr.reset_default()
            self.assertIn("not confirmed", str(result).lower())
            fresh = tr.ReceiptStore(path=path)
            counts = aj.read_out(fresh)["counts"]
            self.assertEqual(counts.get("unknown"), 1)


class TestAdminHonesty(unittest.TestCase):
    def test_contact_key_hashes_full_detail(self):
        # Tier 7 (M15): two details sharing their first 80
        # characters no longer collide — both save distinctly.
        import core.skills_admin_schedules as sc
        _install_temp_admin_store(self)
        detail_a = "phone: +91 11111 " + "x" * 90
        detail_b = "phone: +91 11111 " + "y" * 90
        sc.contact_card("save", "Asha", detail_a)
        sc.contact_card("save", "Asha", detail_b)
        shown = sc.contact_card("show", "Asha")
        self.assertIn("x" * 10, shown)
        self.assertIn("y" * 10, shown)
        # And deleting one leaves the other standing.
        sc.contact_card("delete", "Asha", detail_b)
        shown = sc.contact_card("show", "Asha")
        self.assertIn("x" * 10, shown)
        self.assertNotIn("y" * 10, shown)

    def test_borrow_duplicate_out_is_refused(self):
        # Tier 7 (M14): a second lend of the same
        # item+person+direction while one is still out is
        # refused instead of silently resetting the first
        # loan's date.
        import core.skills_admin_lend_assets as la
        _install_temp_admin_store(self)
        first = la.borrow_log("lend", "Drill", "Ravi",
                              "2026-12-01")
        self.assertIn("2026-12-01", first)
        second = la.borrow_log("lend", "Drill", "Ravi",
                               "2026-12-02")
        self.assertIn("already lent", second)
        self.assertIn("Nothing was recorded", second)
        listed = la.borrow_log("list")
        self.assertIn("2026-12-01", listed)
        self.assertNotIn("2026-12-02", listed)

    def test_borrow_delete_refuses_out_loan(self):
        import core.skills_admin_lend_assets as la
        _install_temp_admin_store(self)
        la.borrow_log("lend", "Drill", "Ravi", "2026-12-01")
        refused = la.borrow_log("delete", "Drill", "Ravi")
        self.assertIn("still out", refused)
        la.borrow_log("returned", "Drill", "Ravi")
        deleted = la.borrow_log("delete", "Drill", "Ravi")
        self.assertIn("Deleted", deleted)

    def test_warehouse_move_restores_source_on_failed_credit(self):
        # Tier 7 (E-H6): when the destination credit fails,
        # the source debit is put back — a failed move leaves
        # both sides unchanged and says so.
        import core.skills_admin_helpers as helpers
        import core.skills_admin_lend_assets as la
        _install_temp_admin_store(self)
        received = la.warehouse_stock(
            "receive", item="Widget", location="A", quantity=10)
        self.assertIn("Widget", received)
        real_save = helpers._save
        calls = {"n": 0}

        def failing_second(category, key, payload):
            calls["n"] += 1
            if calls["n"] == 2:
                raise RuntimeError("simulated store failure")
            return real_save(category, key, payload)

        la._save = failing_second
        try:
            result = la.warehouse_stock(
                "move", item="Widget", from_location="A",
                to_location="B", quantity=4)
        finally:
            la._save = real_save
        self.assertIn("put back", result)
        self.assertIn("nothing was moved", result)
        entries, _broken = la._load_warehouse_stock()
        source = [e for e in entries
                  if e["item"] == "Widget"
                  and e["location"] == "A"]
        self.assertEqual(len(source), 1)
        self.assertEqual(source[0]["quantity"], 10)
        dest = [e for e in entries
                if e["item"] == "Widget"
                and e["location"] == "B"]
        self.assertEqual(dest, [])


if __name__ == "__main__":
    unittest.main()
