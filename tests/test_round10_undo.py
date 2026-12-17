import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from core import undo_completion as undo7
from core import undo_producers_p1 as prod
from core.funnel import tool_classification as tc
from core.resilience import resilience_gate as gate


class _Base(unittest.TestCase):
    def setUp(self):
        gate.reset_for_tests()
        prod.reset_producers_for_tests()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store_path = os.path.join(self._tmp.name, "undo.json")
        gate.configure_undo(self.store_path)
        undo7.ensure_undo_completion_registered()

    def tearDown(self):
        gate.reset_for_tests()
        prod.reset_producers_for_tests()


class EnumerationTests(unittest.TestCase):
    def test_state_changing_census(self):
        from core.funnel.tools_registry import tools
        decls = tools.get_declarations()
        self.assertEqual(len(decls), 934)
        counts = {"read": 0, "confirm": 0, "free": 0}
        tiers = {}
        for decl in decls:
            name = decl["name"]
            counts[tc.classify(name)] += 1
            tier = tc.tool_tier_static(name)[0]
            tiers[(tc.classify(name), tier)] = \
                tiers.get((tc.classify(name), tier), 0) + 1
        self.assertEqual(counts,
                         {"read": 440, "confirm": 263, "free": 231})
        self.assertEqual(tiers[("confirm", "T2")], 244)
        self.assertEqual(tiers[("confirm", "T3")], 19)

    def test_every_confirm_tool_discloses_reversibility(self):
        from core.funnel.tools_registry import tools
        for decl in tools.get_declarations():
            name = decl["name"]
            if tc.classify(name) != "confirm":
                continue
            tier = tc.tool_tier_static(name)[0]
            _comps, manual = tc.risk_compensation(name, {}, tier)
            self.assertEqual(len(manual), 1, name)
            self.assertTrue(manual[0].strip(), name)

    def test_undoable_tools_are_named_not_denied(self):
        for name in ("write_file", "extension_register",
                     "extension_approve", "extension_enable",
                     "extension_disable"):
            _comps, manual = tc.risk_compensation(name, {}, "T2")
            self.assertIn("Undo can restore", manual[0], name)
        _comps, manual = tc.risk_compensation(
            "file_control", {"action": "delete"}, "T2")
        self.assertIn("central trash", manual[0])
        self.assertNotIn("Recycle Bin", manual[0])
        _comps, manual = tc.risk_compensation(
            "create_calendar_event", {}, "T3")
        self.assertNotIn("unsent", manual[0])
        self.assertIn("No automatic undo", manual[0])

    def test_undo_tool_description_matches_resolution(self):
        from core.funnel.tools_registry import tools
        decl = next(d for d in tools.get_declarations()
                    if d["name"] == "undo_last_change")
        self.assertNotIn("skipped and listed", decl["description"])
        self.assertIn("no older change is undone instead",
                      decl["description"])


class FileUndoTests(_Base):
    def test_exact_bytes_and_created_file(self):
        path = os.path.join(self._tmp.name, "a.bin")
        Path(path).write_bytes(b"\x00\xffold\r\n")
        result = prod.record_file_write_bytes(
            path, new_bytes=b"new\n", encoding="utf-8")
        self.assertTrue(result["ok"], result)
        Path(path).write_bytes(b"new\n")
        undone = gate.undo_last(approved=True)
        self.assertTrue(undone["undone"], undone)
        self.assertEqual(Path(path).read_bytes(), b"\x00\xffold\r\n")
        created = os.path.join(self._tmp.name, "b.txt")
        self.assertTrue(
            prod.write_file_with_undo(created, "hi")["ok"])
        self.assertTrue(gate.undo_last(approved=True)["undone"])
        self.assertFalse(os.path.exists(created))

    def test_lifo_chain_order(self):
        path = os.path.join(self._tmp.name, "chain.txt")
        Path(path).write_text("one", encoding="utf-8")
        prod.write_file_with_undo(path, "two")
        prod.write_file_with_undo(path, "three")
        self.assertTrue(gate.undo_last(approved=True)["undone"])
        self.assertEqual(Path(path).read_text(encoding="utf-8"),
                         "two")
        self.assertTrue(gate.undo_last(approved=True)["undone"])
        self.assertEqual(Path(path).read_text(encoding="utf-8"),
                         "one")

    def test_changed_since_refused_and_chain_unblocked(self):
        older = os.path.join(self._tmp.name, "older.txt")
        newer = os.path.join(self._tmp.name, "newer.txt")
        Path(older).write_text("old-a", encoding="utf-8")
        Path(newer).write_text("new-a", encoding="utf-8")
        prod.write_file_with_undo(older, "old-b")
        prod.write_file_with_undo(newer, "new-b")
        Path(newer).write_text("user edit", encoding="utf-8")
        refused = gate.undo_last(approved=True)
        self.assertFalse(refused["undone"], refused)
        self.assertIn("written again", refused["reason"])
        self.assertEqual(Path(newer).read_text(encoding="utf-8"),
                         "user edit")
        summary = gate.shared_undo_store().summary()
        self.assertTrue(summary[-1]["unavailable"])
        self.assertFalse(summary[-1]["can_be_taken_back"])
        undone = gate.undo_last(approved=True)
        self.assertTrue(undone["undone"], undone)
        self.assertEqual(Path(older).read_text(encoding="utf-8"),
                         "old-a")

    def test_expired_and_deleted_since_refused(self):
        path = os.path.join(self._tmp.name, "exp.txt")
        Path(path).write_text("a", encoding="utf-8")
        recorded = prod.record_file_write(
            path, new_content="b")
        self.assertTrue(recorded["ok"], recorded)
        Path(path).write_text("b", encoding="utf-8")
        records = gate.shared_undo_store().records()
        records[-1]["before"]["recorded_at"] = \
            time.time() - 8 * 24 * 3600
        Path(self.store_path).write_text(
            json.dumps(records), encoding="utf-8")
        refused = gate.undo_last(approved=True)
        self.assertFalse(refused["undone"], refused)
        self.assertIn("expired", refused["reason"])
        self.assertEqual(Path(path).read_text(encoding="utf-8"),
                         "b")
        other = os.path.join(self._tmp.name, "gone.txt")
        Path(other).write_text("a", encoding="utf-8")
        prod.write_file_with_undo(other, "b")
        os.remove(other)
        refused = gate.undo_last(approved=True)
        self.assertFalse(refused["undone"], refused)
        self.assertIn("deleted since", refused["reason"])
        self.assertFalse(os.path.exists(other))

    def test_unreadable_prior_never_recorded_missing(self):
        path = os.path.join(self._tmp.name, "locked.txt")
        Path(path).write_text("secret", encoding="utf-8")
        with mock.patch("builtins.open",
                        side_effect=PermissionError("denied")):
            recorded = prod.record_file_write_bytes(
                path, new_bytes=b"x", encoding="utf-8")
            written = prod.write_file_with_undo(path, "x")
        self.assertFalse(recorded["ok"], recorded)
        self.assertFalse(written["ok"], written)
        self.assertEqual(gate.shared_undo_store().summary(), [])
        self.assertEqual(Path(path).read_text(encoding="utf-8"),
                         "secret")

    def test_undo_survives_restart_and_double_undo_refused(self):
        path = os.path.join(self._tmp.name, "restart.txt")
        Path(path).write_text("before", encoding="utf-8")
        prod.write_file_with_undo(path, "after")
        gate.reset_for_tests()
        prod.reset_producers_for_tests()
        gate.configure_undo(self.store_path)
        undo7.ensure_undo_completion_registered()
        undone = gate.undo_last(approved=True)
        self.assertTrue(undone["undone"], undone)
        self.assertEqual(Path(path).read_text(encoding="utf-8"),
                         "before")
        store = gate.shared_undo_store()
        again = store.undo(undone["id"], lambda before: True)
        self.assertFalse(again["undone"], again)
        self.assertIn("already taken back", again["reason"])


class SettingUndoTests(_Base):
    def test_exact_changed_since_and_restart_honesty(self):
        store = {"sounds_enabled": True}
        result = prod.apply_setting_change(
            store, "sounds_enabled", False)
        self.assertTrue(result["ok"], result)
        self.assertTrue(gate.undo_last(approved=True)["undone"])
        self.assertEqual(store, {"sounds_enabled": True})
        prod.apply_setting_change(store, "sounds_enabled", False)
        store["sounds_enabled"] = True
        refused = gate.undo_last(approved=True)
        self.assertFalse(refused["undone"], refused)
        self.assertIn("changed again", refused["reason"])
        prod.apply_setting_change(store, "sounds_enabled", False)
        gate.reset_for_tests()
        prod.reset_producers_for_tests()
        gate.configure_undo(self.store_path)
        undo7.ensure_undo_completion_registered()
        refused = gate.undo_last(approved=True)
        self.assertFalse(refused["undone"], refused)
        self.assertIn("does not survive a restart",
                      refused["reason"])
        summary = gate.shared_undo_store().summary()
        self.assertFalse(summary[-1]["can_be_taken_back"])


class ExtensionUndoTests(_Base):
    def _write_store(self, entries):
        path = os.path.join(self._tmp.name, "extensions.json")
        Path(path).write_text(
            json.dumps({"entries": entries}), encoding="utf-8")
        return path

    def test_revoked_extension_never_resurrected(self):
        path = self._write_store(
            {"ext": {"state": "enabled", "log": []}})
        recorded = undo7.record_extension_transition(
            path, "ext", {"state": "approved", "log": []},
            "enabled")
        self.assertTrue(recorded["ok"], recorded)
        self._write_store({"ext": {"state": "revoked", "log": []}})
        undo7.note_irreversible_change(
            "revoke-1", change_class=undo7.EXTENSION_REVOKED,
            after={"name": "ext"})
        refused = gate.undo_last(approved=True)
        self.assertFalse(refused["undone"], refused)
        self.assertIn("revoked", refused["reason"])
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        self.assertEqual(data["entries"]["ext"]["state"],
                         "revoked")

    def test_changed_state_refused_and_exact_undo(self):
        path = self._write_store(
            {"ext": {"state": "enabled", "log": []}})
        undo7.record_extension_transition(
            path, "ext", {"state": "approved", "log": []},
            "enabled")
        self._write_store(
            {"ext": {"state": "disabled", "log": []}})
        refused = gate.undo_last(approved=True)
        self.assertFalse(refused["undone"], refused)
        self.assertIn("changed again", refused["reason"])
        path = self._write_store(
            {"ext": {"state": "enabled", "log": []}})
        undo7.record_extension_transition(
            path, "ext", {"state": "approved", "log": []},
            "enabled")
        undone = gate.undo_last(approved=True)
        self.assertTrue(undone["undone"], undone)
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        self.assertEqual(data["entries"]["ext"]["state"],
                         "approved")


class SandboxUndoTests(_Base):
    def test_exact_and_changed_since(self):
        from core import sandbox_filesystem as sandbox_mod
        root = os.path.join(self._tmp.name, "sandbox")
        os.makedirs(root)
        sandbox = sandbox_mod.FileSystemSandbox(root)
        sandbox.write("note.txt", "one")
        result = undo7.write_sandbox_file_with_undo(
            sandbox, "note.txt", "two")
        self.assertTrue(result["ok"], result)
        sandbox.write("note.txt", "user edit")
        refused = gate.undo_last(approved=True)
        self.assertFalse(refused["undone"], refused)
        self.assertIn("changed again", refused["reason"])
        self.assertEqual(sandbox.read("note.txt")["content"],
                         "user edit")
        result = undo7.write_sandbox_file_with_undo(
            sandbox, "note.txt", "three")
        self.assertTrue(result["ok"], result)
        self.assertTrue(gate.undo_last(approved=True)["undone"])
        self.assertEqual(sandbox.read("note.txt")["content"],
                         "user edit")


class TrashRestoreTests(unittest.TestCase):
    def test_delete_restore_round_trip_never_overwrites(self):
        from core.desktop import control_files
        with tempfile.TemporaryDirectory() as tmp:
            trash = Path(tmp) / "trash"
            trash.mkdir()
            target = Path(tmp) / "doc.txt"
            target.write_bytes(b"exact\x00bytes")
            with mock.patch.object(control_files, "_trash_root",
                                   return_value=trash):
                deleted = control_files.file_control(
                    "delete", str(target), confirm=True)
                self.assertFalse(target.exists(), deleted)
                restored = control_files.file_control(
                    "restore", str(target))
                self.assertTrue(target.exists(), restored)
                self.assertEqual(target.read_bytes(),
                                 b"exact\x00bytes")
                control_files.file_control(
                    "delete", str(target), confirm=True)
                target.write_bytes(b"newer")
                refused = control_files.file_control(
                    "restore", str(target))
                self.assertEqual(target.read_bytes(), b"newer",
                                 refused)


if __name__ == "__main__":
    unittest.main()
