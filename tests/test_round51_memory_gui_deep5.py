import json
import os
import pathlib
import sys
import tempfile
import types
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    import PySide6  # noqa: F401
    from tests.test_chat_ui import WindowBase
    from tests.test_round30_memory_gui import _Store, _fact
    from tests.test_round44_memory_gui_deep4 import _Store4
    _QT = True
except Exception:
    _QT = False
    WindowBase = object


@unittest.skipUnless(_QT, "Qt unavailable")
class TestMemoryGuiDeep5(WindowBase):
    def _bind(self, store):
        import voice_assistant.core.gui_facade as facade
        import voice_assistant.gui.window_memory_web as wmw
        orig = (facade.memory_store, wmw.memory_store)
        facade.memory_store = store
        wmw.memory_store = store
        self.addCleanup(setattr, facade, "memory_store", orig[0])
        self.addCleanup(setattr, wmw, "memory_store", orig[1])
        self.window._show_page(2)
        self.notes = []
        self.window._notify = lambda text: self.notes.append(text)
        self.window._mem_private_on = lambda: False
        return store

    def _picker(self, fn):
        from voice_assistant.gui.design_system.dialogs import HudDialog
        orig = HudDialog.pick_file
        HudDialog.pick_file = staticmethod(fn)
        self.addCleanup(setattr, HudDialog, "pick_file", orig)

    def _facade_attr(self, name, value):
        import voice_assistant.core.gui_facade as facade
        orig = getattr(facade, name, None)
        setattr(facade, name, value)
        self.addCleanup(setattr, facade, name, orig)

    def test_private_stale_edit_pin_and_inbox_actions_refuse(self):
        store = self._bind(_Store4([_fact(1, "Drink", "tea")]))
        self.window._mem_private_on = lambda: True
        self.window._on_fact_edit(_fact(1, "Drink", "tea"))
        self.assertEqual(self.window.input_mem_k.text(), "")
        self.assertEqual(self.window.input_mem_v.text(), "")
        self.assertIsNone(
            getattr(self.window, "_mem_editing_fact", None))
        self.window._on_fact_pin(_fact(1, "Drink", "tea"))
        self.assertFalse(store.facts[0]["user_pinned"])
        self.window._on_inbox_reject({"facts": [_fact(1, "Drink", "tea")]})
        self.assertEqual(len(store.facts), 1)
        calls = []
        self._facade_attr("review_inbox", types.SimpleNamespace(
            mark_reviewed=lambda *a, **k: calls.append("mark") or ([], []),
            resolve_conflict=lambda *a, **k: calls.append("resolve") or []))
        self.window._on_inbox_approve({"facts": []})
        self.window._on_inbox_conflict({"facts": []}, "newer")
        self.assertEqual(calls, [])

    def test_documents_private_residue_and_toggle_mid_action(self):
        self._bind(_Store4())
        self.window._doc_search.setText("secret query")
        self.window._mem_private_on = lambda: True
        self.window._refresh_documents()
        self.assertEqual(self.window._doc_search.text(), "")
        self.window._mem_private_on = lambda: False
        indexed = []
        forgotten = []
        self._facade_attr("document_memory", types.SimpleNamespace(
            index_folder=lambda folder: indexed.append(folder) or "done",
            forget_documents=lambda source: forgotten.append(source)
            or {"ok": True, "passages_removed": 1},
            search_documents=lambda query, limit=20: (
                setattr(self.window, "_mem_private_on", lambda: True),
                {"results": [{"title": "Secret", "passage": "hidden"}],
                 "lanes": ["keyword"], "semantic_available": True})[1]))
        from voice_assistant.gui.design_system.dialogs import HudDialog
        orig_folder = HudDialog.pick_folder
        orig_confirm = HudDialog.confirm

        def pick_folder(*a, **k):
            self.window._mem_private_on = lambda: True
            return "/tmp/folder"

        def confirm(*a, **k):
            self.window._mem_private_on = lambda: True
            return True

        HudDialog.pick_folder = staticmethod(pick_folder)
        HudDialog.confirm = staticmethod(confirm)
        self.addCleanup(setattr, HudDialog, "pick_folder", orig_folder)
        self.addCleanup(setattr, HudDialog, "confirm", orig_confirm)
        self.window._on_doc_add_folder()
        self.assertEqual(indexed, [])
        self.window._mem_private_on = lambda: False
        self.window._doc_selected_source = "/tmp/secret.txt"
        self.window._on_doc_forget()
        self.assertEqual(forgotten, [])
        self.window._mem_private_on = lambda: False
        self.window._doc_search.setText("secret")
        self.window._on_doc_search()
        self.assertEqual(self.window._doc_list.count(), 0)
        self.assertNotIn("Secret", self.window._doc_detail.text())

    def test_export_private_mid_read_duplicates_and_shapes(self):
        store = self._bind(_Store4([
            _fact(1, "Drink", "tea"),
            _fact(2, "drink", "coffee"),
            _fact(3, "Food", "rice", category="preferences"),
            _fact(4, "Food", "dal", category="Preferences"),
        ]))
        with tempfile.TemporaryDirectory() as tmp:
            target = pathlib.Path(tmp) / "mem.json"
            self._picker(lambda *a, **k: str(target))
            self.window._export_memory()
            payload = json.loads(target.read_text(encoding="utf-8"))
            self.assertEqual(
                [(f["category"], f["key"], f["value"])
                 for f in payload["facts"]],
                [("general", "Drink", "tea"),
                 ("preferences", "Food", "rice")])
            self.assertIn("2 duplicate",
                          self.window.mem_export_label.text())
            target.unlink()
            real = store.get_all_facts

            def read_then_private():
                rows = real()
                self.window._mem_private_on = lambda: True
                return rows

            store.get_all_facts = read_then_private
            self.window._mem_private_on = lambda: False
            self.window._export_memory()
            self.assertFalse(target.exists())
            self.assertIn("Private mode",
                          self.window.mem_export_label.text())

    def test_import_duplicate_keys_and_foreign_app_refuse(self):
        store = self._bind(_Store4())
        for payload in (
                '{"facts": [{"key": "A", "value": "a"}], '
                '"facts": [{"key": "B", "value": "b"}]}',
                '{"app": "Other", "facts": '
                '[{"key": "A", "value": "a"}]}'):
            with tempfile.TemporaryDirectory() as tmp:
                path = os.path.join(tmp, "in.json")
                pathlib.Path(path).write_text(payload, encoding="utf-8")
                self._picker(lambda *a, **k: path)
                self.window._import_memory()
            self.assertEqual(store.facts, [])
            label = self.window.mem_export_label.text()
            self.assertTrue(
                "doesn't hold" in label or "Couldn't read" in label,
                label)

    def test_rename_live_category_or_pin_drift_refuses(self):
        live = _fact(1, "Drink", "tea", category="preferences")
        live["user_pinned"] = True
        store = self._bind(_Store4([live]))
        self.window._mem_editing_fact = _fact(1, "Drink", "tea")
        self.window.input_mem_k.setText("Beverage")
        self.window.input_mem_v.setText("coffee")
        self.window._add_memory_fact()
        self.assertEqual(
            [(f["key"], f["category"], f["user_pinned"])
             for f in store.facts],
            [("Drink", "preferences", True)])
        self.assertTrue(any("changed since" in n for n in self.notes),
                        self.notes)

    def test_rename_fresh_identity_mismatch_keeps_old_and_names_pin(self):
        old = _fact(1, "Drink", "tea")
        old["user_pinned"] = True
        store = self._bind(_Store4([old]))
        real_get = store.get_fact
        store.get_fact = lambda category, key: (
            _fact(99, "Other", "coffee") if key == "Beverage"
            else real_get(category, key))
        self.window._mem_editing_fact = dict(old)
        self.window.input_mem_k.setText("Beverage")
        self.window.input_mem_v.setText("coffee")
        self.window._add_memory_fact()
        keys = [f["key"] for f in store.facts]
        self.assertIn("Drink", keys)
        self.assertIn("Beverage", keys)
        label = self.window._mem_undo_label.text()
        self.assertIn("both are stored", label, label)
        self.assertIn("pin", label.lower(), label)

    def test_undo_renamed_row_identity_and_source_shapes(self):
        store = self._bind(_Store4([_fact(7, "Other", "coffee")]))
        fact = _fact(1, "Drink", "tea")
        fact["source"] = "bad\nsource\u202e" + "x" * 500
        fact["_rename_new_id"] = 7
        self.window._mem_undone_facts = [fact]
        self.window._undo_mem_forget()
        keys = sorted(f["key"] for f in store.facts)
        self.assertEqual(keys, ["Drink", "Other"])
        restored = next(f for f in store.facts if f["key"] == "Drink")
        self.assertEqual(restored["source"], "user")
        self.assertTrue(any("kept" in n for n in self.notes),
                        self.notes)

    def test_forget_snapshots_live_row_and_invalid_wording(self):
        store = self._bind(_Store4([_fact(1, "Drink", "coffee")]))
        self.window._mem_facts_by_id = {1: _fact(1, "Drink", "tea")}
        self.window._forget_memory_facts([1, "junk"])
        self.assertEqual(store.facts, [])
        self.assertEqual(
            self.window._mem_undone_facts[0]["value"], "coffee")
        self.assertIn("not a valid",
                      self.window._mem_undo_label.text())
        self.window._show_mem_undo(["junk"])
        self.assertEqual(self.window._mem_undone_facts, [])
        self.assertFalse(self.window._mem_undo_bar.isVisibleTo(
            self.window._mem_undo_bar.parentWidget())
            and not self.window._mem_undo_bar.isHidden())

    def test_add_duplicate_other_category_and_pin_shapes(self):
        store = self._bind(_Store4([
            _fact(1, "Drink", "tea", category="preferences")]))
        self.window.input_mem_k.setText("drink")
        self.window.input_mem_v.setText("coffee")
        self.window._add_memory_fact()
        self.assertEqual(len(store.facts), 1)
        self.assertTrue(any("preferences" in n for n in self.notes),
                        self.notes)
        fact = dict(store.facts[0])
        fact["user_pinned"] = "false"
        store.facts[0]["user_pinned"] = "false"
        self.window._on_fact_pin(fact)
        self.assertIs(store.facts[0]["user_pinned"], True)
        store.set_user_pinned = lambda fid, pinned: "false"
        self.notes.clear()
        self.window._on_fact_pin(dict(store.facts[0]))
        self.assertTrue(any("Could not change" in n
                            for n in self.notes), self.notes)


if __name__ == "__main__":
    unittest.main()
