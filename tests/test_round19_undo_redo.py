import base64
import hashlib
import json
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
os.environ.setdefault("VYUK_TEST_MODE", "1")

from core import record_family as rf
from core import sandbox_filesystem as sb
from core import undo_completion as uc
from core import undo_producers_p1 as prod
from core.resilience import resilience_gate as gate
from core.undo_breadth import UniversalUndo
from core.undo_store import MAX_RECORDS, UndoStore, UndoStoreError


class UndoCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        gate.reset_for_tests()
        prod.reset_producers_for_tests()
        self.store_path = os.path.join(self.tmp, "undo.json")
        gate.configure_undo(self.store_path)
        uc.ensure_undo_completion_registered()

    def tearDown(self):
        gate.reset_for_tests()
        prod.reset_producers_for_tests()

    def restart(self):
        gate.reset_for_tests()
        prod.reset_producers_for_tests()
        gate.configure_undo(self.store_path)
        uc.ensure_undo_completion_registered()


class TestExactRestoreEachClass(UndoCase):
    def test_file_setting_sandbox_extension_exact(self):
        path = os.path.join(self.tmp, "f.txt")
        with open(path, "wb") as handle:
            handle.write(b"old\r\nbytes")
        self.assertTrue(prod.write_file_with_undo(path, "new")["ok"])
        store = {"k": [1, 2]}
        self.assertTrue(
            prod.apply_setting_change(store, "k", [3])["ok"])
        root = os.path.join(self.tmp, "sbx")
        os.makedirs(root)
        sandbox = sb.FileSystemSandbox(root)
        sandbox.write("a.txt", "sb-old")
        self.assertTrue(uc.write_sandbox_file_with_undo(
            sandbox, "a.txt", "sb-new")["ok"])
        ext_path = os.path.join(self.tmp, "ext.json")
        with open(ext_path, "w", encoding="utf-8") as handle:
            json.dump({"entries": {"e1": {"state": "enabled",
                                          "log": []}}}, handle)
        self.assertTrue(uc.record_extension_transition(
            ext_path, "e1", {"state": "registered", "log": []},
            "enabled")["ok"])
        for _ in range(4):
            self.assertTrue(gate.undo_last(approved=True)["undone"])
        with open(path, "rb") as handle:
            self.assertEqual(handle.read(), b"old\r\nbytes")
        self.assertEqual(store, {"k": [1, 2]})
        self.assertEqual(sandbox.read("a.txt")["content"], "sb-old")
        with open(ext_path, encoding="utf-8") as handle:
            self.assertEqual(
                json.load(handle)["entries"]["e1"]["state"],
                "registered")
        again = gate.undo_last(approved=True)
        self.assertFalse(again["undone"])

    def test_undo_after_restart_file_sandbox_extension(self):
        path = os.path.join(self.tmp, "r.txt")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("old")
        self.assertTrue(prod.write_file_with_undo(path, "new")["ok"])
        root = os.path.join(self.tmp, "sbx2")
        os.makedirs(root)
        sandbox = sb.FileSystemSandbox(root)
        sandbox.write("a.txt", "sb-old")
        self.assertTrue(uc.write_sandbox_file_with_undo(
            sandbox, "a.txt", "sb-new")["ok"])
        store = {"k": "old"}
        self.assertTrue(
            prod.apply_setting_change(store, "k", "new")["ok"])
        self.restart()
        self.assertFalse(gate.undo_last(approved=True)["undone"])
        self.assertTrue(gate.undo_last(approved=True)["undone"])
        self.assertTrue(gate.undo_last(approved=True)["undone"])
        with open(path, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "old")
        self.assertEqual(sandbox.read("a.txt")["content"], "sb-old")
        self.assertEqual(store, {"k": "new"})

    def test_new_file_undo_deletes_and_redo_not_claimed(self):
        path = os.path.join(self.tmp, "created.txt")
        self.assertTrue(prod.write_file_with_undo(path, "hi")["ok"])
        self.assertTrue(gate.undo_last(approved=True)["undone"])
        self.assertFalse(os.path.exists(path))
        summary = gate.shared_undo_store().summary()
        self.assertTrue(summary[-1]["taken_back"])
        self.assertFalse(summary[-1]["can_be_taken_back"])
        self.assertFalse(gate.undo_last(approved=True)["undone"])
        self.assertFalse(os.path.exists(path))


class TestStoreBoundsAndIdentity(UndoCase):
    def test_duplicate_id_refused(self):
        store = gate.shared_undo_store()
        store.record("same", change_class="file written",
                     before={}, after={})
        with self.assertRaises(UndoStoreError):
            store.record("same", change_class="file written",
                         before={}, after={})
        self.assertEqual(len(store.records()), 1)

    def test_cannot_undo_spelling_variants_forced(self):
        store = gate.shared_undo_store()
        variants = [
            "Message sent to another person",
            "message sent to another person ",
            "MESSAGE  SENT TO ANOTHER PERSON",
            "call placed.",
            "Payment or purchase completed!",
        ]
        for index, change_class in enumerate(variants):
            entry = store.record(
                f"v{index}", change_class=change_class,
                before=None, after=None, undoable=True)
            self.assertFalse(entry["undoable"], change_class)

    def test_stack_bounded_and_eviction_honest(self):
        store = gate.shared_undo_store()
        for index in range(MAX_RECORDS + 25):
            store.record(f"r{index}", change_class="file written",
                         before={"n": index}, after={})
        records = store.records()
        self.assertEqual(len(records), MAX_RECORDS)
        self.assertEqual(records[-1]["id"],
                         f"r{MAX_RECORDS + 24}")
        ids = {entry["id"] for entry in store.summary()}
        self.assertNotIn("r0", ids)

    def test_oversize_and_non_json_records_refused(self):
        store = gate.shared_undo_store()
        with self.assertRaises(UndoStoreError):
            store.record("big", change_class="file written",
                         before={"blob": "A" * (17 * 1024 * 1024)},
                         after={})
        with self.assertRaises(UndoStoreError):
            store.record("nj", change_class="file written",
                         before={"v": {1, 2}}, after=None)
        self.assertEqual(store.records(), [])

    def test_corrupt_store_refuses_plainly(self):
        with open(self.store_path, "w", encoding="utf-8") as handle:
            handle.write("{not json")
        result = gate.undo_last(approved=True)
        self.assertFalse(result["undone"])
        self.assertIn("unreadable", result["reason"])
        status = uc.undo_status()
        self.assertFalse(status["ok"])
        self.assertIn("unreadable", status["reason"])


class TestPartialFailure(UndoCase):
    def test_setting_write_failure_leaves_no_phantom(self):
        class Boom(dict):
            def __setitem__(self, key, value):
                raise OSError("disk full")

        result = prod.apply_setting_change(
            Boom({"k": "old"}), "k", "new")
        self.assertFalse(result["ok"])
        summary = gate.shared_undo_store().summary()
        self.assertFalse(summary[-1]["can_be_taken_back"])
        self.assertIn("itself failed", summary[-1]["reason"])
        self.assertFalse(gate.undo_last(approved=True)["undone"])

    def test_file_write_failure_leaves_no_phantom(self):
        blocker = os.path.join(self.tmp, "blocker")
        with open(blocker, "w", encoding="utf-8") as handle:
            handle.write("x")
        result = prod.write_file_with_undo(
            os.path.join(blocker, "f.txt"), "hi")
        self.assertFalse(result["ok"])
        summary = gate.shared_undo_store().summary()
        self.assertFalse(summary[-1]["can_be_taken_back"])
        self.assertFalse(gate.undo_last(approved=True)["undone"])

    def test_sandbox_write_failure_leaves_no_phantom(self):
        root = os.path.join(self.tmp, "sbx3")
        os.makedirs(root)
        sandbox = sb.FileSystemSandbox(root)
        result = uc.write_sandbox_file_with_undo(
            sandbox, "../escape.txt", "x")
        self.assertFalse(result["ok"])
        summary = gate.shared_undo_store().summary()
        self.assertFalse(summary[-1]["can_be_taken_back"])
        self.assertIn("itself failed", summary[-1]["reason"])

    def test_sandbox_priors_directory_is_not_missing(self):
        root = os.path.join(self.tmp, "sbx4")
        os.makedirs(os.path.join(root, "adir"))
        sandbox = sb.FileSystemSandbox(root)
        priors = uc.snapshot_sandbox_priors(
            sandbox, [{"kind": "write", "path": "adir"},
                      {"kind": "write", "path": "nope.txt"}])
        self.assertNotIn("adir", priors)
        self.assertEqual(priors["nope.txt"], {"missing": True})

    def test_sandbox_run_same_file_twice_one_record(self):
        root = os.path.join(self.tmp, "sbx5")
        os.makedirs(root)
        sandbox = sb.FileSystemSandbox(root)
        sandbox.write("a.txt", "v0")
        priors = uc.snapshot_sandbox_priors(
            sandbox, [{"kind": "write", "path": "a.txt"}])
        sandbox.write("a.txt", "v2")
        report = {"allowed": [{"kind": "write", "path": "a.txt"},
                              {"kind": "write", "path": "a.txt"}]}
        result = uc.record_sandbox_run(root, report, priors)
        self.assertEqual(result["recorded"], 1)
        self.assertTrue(gate.undo_last(approved=True)["undone"])
        self.assertEqual(sandbox.read("a.txt")["content"], "v0")


class TestRestorerGuards(UndoCase):
    def _file_record(self, path, stamp):
        before = {
            "path": path,
            "content_b64": base64.b64encode(b"old").decode("ascii"),
            "after_sha256": hashlib.sha256(b"new").hexdigest(),
            "recorded_at": stamp,
        }
        gate.record_undo_change(
            "e1", change_class="file written",
            before=before, after={})

    def test_file_restore_refuses_symlink(self):
        victim = os.path.join(self.tmp, "victim.txt")
        with open(victim, "w", encoding="utf-8") as handle:
            handle.write("new")
        link = os.path.join(self.tmp, "link.txt")
        os.symlink(victim, link)
        self._file_record(link, time.time())
        result = gate.undo_last(approved=True)
        self.assertFalse(result["undone"])
        self.assertIn("link", result["reason"])
        with open(victim, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "new")

    def test_file_expiry_broken_stamps_refused(self):
        for label, stamp in [("nan", float("nan")),
                             ("future", time.time() + 10 ** 9),
                             ("bool", True),
                             ("str", "yesterday")]:
            gate.reset_for_tests()
            prod.reset_producers_for_tests()
            self.store_path = os.path.join(
                self.tmp, f"undo-{label}.json")
            gate.configure_undo(self.store_path)
            uc.ensure_undo_completion_registered()
            path = os.path.join(self.tmp, f"exp-{label}.txt")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("new")
            self._file_record(path, stamp)
            result = gate.undo_last(approved=True)
            self.assertFalse(result["undone"], label)
            with open(path, encoding="utf-8") as handle:
                self.assertEqual(handle.read(), "new", label)

    def test_setting_undo_when_key_deleted_since_refuses(self):
        store = {}
        self.assertTrue(
            prod.apply_setting_change(store, "k", "v")["ok"])
        del store["k"]
        result = gate.undo_last(approved=True)
        self.assertFalse(result["undone"])
        self.assertIn("changed again", result["reason"])


class TestRecordFamilyUndo(UndoCase):
    def setUp(self):
        super().setUp()
        rf._undo_registry.clear()

    def tearDown(self):
        rf._undo_registry.clear()
        super().tearDown()

    def test_refusal_shapes_are_failures(self):
        rf.register_undo("setting:a", lambda: False)
        self.assertFalse(rf.execute_undo("setting:a")["ok"])
        rf.register_undo(
            "setting:b", lambda: {"ok": False, "reason": "no"})
        result = rf.execute_undo("setting:b")
        self.assertFalse(result["ok"])
        self.assertIn("used up", result["message"])
        rf.register_undo(
            "setting:c",
            lambda: {"status": "refused", "reason": "gate"})
        self.assertFalse(rf.execute_undo("setting:c")["ok"])

    def test_exception_consumed_and_named(self):
        def boom():
            raise RuntimeError("nope")

        rf.register_undo("setting:d", boom)
        result = rf.execute_undo("setting:d")
        self.assertFalse(result["ok"])
        self.assertIn("used up", result["message"])
        self.assertEqual(rf.pending_undos(), [])


class TestUniversalUndo(UndoCase):
    def test_cannot_class_cannot_register_restorer(self):
        undo = UniversalUndo()
        self.assertFalse(
            undo.register_class("Call placed.", lambda b: True)["ok"])
        self.assertEqual(undo.summary()["registered_classes"], [])

    def test_restorer_explicit_false_is_failure(self):
        undo = UniversalUndo()
        undo.register_class("thing", lambda b: False)
        undo.record_change("thing", 1, 2)
        self.assertFalse(undo.undo("thing")["ok"])
        self.assertEqual(undo.summary()["undone"], 0)

    def test_authorised_irreversible_recorded_non_undoable(self):
        undo = UniversalUndo()
        result = undo.record_change(
            "call placed", None, None, authorised=True)
        self.assertTrue(result["ok"])
        self.assertFalse(result["undoable"])
        self.assertEqual(undo.summary()["recorded"], 1)
        self.assertFalse(undo.undo("call placed")["ok"])


class TestSettingsVoiceUndo(UndoCase):
    def test_undo_refuses_to_clobber_newer_value(self):
        from core import settings_voice as sv

        values = {"theme": "Dark"}
        original_current = sv._as._current if hasattr(sv, "_as") \
            else None
        import core.app_settings as app_settings
        saved_current = app_settings._current
        saved_set = app_settings.set_setting
        try:
            app_settings._current = lambda key: values[key]

            def fake_set(key, value):
                values[key] = value
                return f"{key} is now {value}."

            app_settings.set_setting = fake_set
            sv._LAST_CHANGE = {
                "key": "theme", "label": "Theme",
                "old": "Light", "new": "Dark",
                "expires_at": time.monotonic() + 60,
            }
            values["theme"] = "Solarized"
            text = sv.undo_last_change()
            self.assertIn("changed again", text)
            self.assertEqual(values["theme"], "Solarized")
        finally:
            app_settings._current = saved_current
            app_settings.set_setting = saved_set
            sv._LAST_CHANGE = None


if __name__ == "__main__":
    unittest.main()
