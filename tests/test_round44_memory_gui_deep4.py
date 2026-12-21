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
    from PySide6.QtWidgets import QLabel
    from tests.test_chat_ui import WindowBase
    from tests.test_round30_memory_gui import _Store, _fact
    _QT = True
except Exception:
    _QT = False
    WindowBase = object


class _Store4(_Store):
    def __init__(self, facts=()):
        super().__init__(facts)
        self.delete_result = None
        self.save_result = None
        self.broken_read = False
        self.pin_calls = []

    def get_all_facts(self):
        if self.broken_read:
            raise RuntimeError("store gone")
        return super().get_all_facts()

    def save_fact(self, category, key, value, source="user"):
        if self.save_result is not None:
            return self.save_result
        return super().save_fact(category, key, value, source=source)

    def delete_fact(self, fact_id):
        if self.delete_result is not None:
            return self.delete_result
        return super().delete_fact(fact_id)

    def set_user_pinned(self, fact_id, pinned):
        self.pin_calls.append((fact_id, pinned))
        return super().set_user_pinned(fact_id, pinned)


@unittest.skipUnless(_QT, "Qt unavailable")
class TestMemoryGuiDeep4(WindowBase):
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

    def test_private_refresh_clears_edit_search_and_detail_links(self):
        self._bind(_Store4([_fact(1, "Drink", "tea")]))
        self.window._refresh_memories()
        self.window._mem_editing_fact = _fact(1, "Drink", "tea")
        self.window.input_mem_k.setText("Drink")
        self.window.input_mem_v.setText("tea")
        self.window.mem_search.blockSignals(True)
        self.window.mem_search.setText("Drink")
        self.window.mem_search.blockSignals(False)
        self.window.web_detail_chip.setText("general")
        link = QLabel("Linked to Drink")
        self.window.web_detail_links.addWidget(link)
        self.window.mem_export_label.setText("Saved Drink")
        self.window._mem_private_on = lambda: True
        self.window._refresh_memories()
        self.assertIsNone(self.window._mem_editing_fact)
        self.assertEqual(self.window.input_mem_k.text(), "")
        self.assertEqual(self.window.input_mem_v.text(), "")
        self.assertEqual(self.window.mem_search.text(), "")
        self.assertEqual(self.window.web_detail_chip.text(), "")
        self.assertEqual(self.window.web_detail_links.count(), 0)
        self.assertNotIn("Drink", self.window.mem_export_label.text())
        self.assertEqual(self.window._mem_facts_by_id, {})

    def test_private_flag_garbled_shapes_fail_closed(self):
        self._bind(_Store4())
        import voice_assistant.core.gui_facade as facade
        orig = facade.private_mode
        self.addCleanup(setattr, facade, "private_mode", orig)
        del self.window._mem_private_on
        for shape in (None, 0, "false", 1, "yes"):
            facade.private_mode = types.SimpleNamespace(
                private_mode_on=lambda shape=shape: shape)
            self.assertTrue(self.window._mem_private_on(), shape)
        facade.private_mode = types.SimpleNamespace(
            private_mode_on=lambda: False)
        self.assertFalse(self.window._mem_private_on())

    def test_export_tmp_symlink_shapes_and_fresh_read(self):
        store = self._bind(_Store4([
            _fact(1, "Drink", "tea"),
            {"id": 2, "category": "general", "key": "Num",
             "value": 123},
            {"id": 3, "category": "general", "key": "Bad\u202eKey",
             "value": "x"},
            {"id": 4, "category": "general", "key": "",
             "value": "x"},
        ]))
        with tempfile.TemporaryDirectory() as tmp:
            target = pathlib.Path(tmp) / "mem.json"
            victim = pathlib.Path(tmp) / "victim.txt"
            victim.write_text("keep", encoding="utf-8")
            os.symlink(victim, str(target) + ".tmp")

            def pick(*a, **k):
                store.facts.append(_fact(5, "Late", "added"))
                return str(target)

            self._picker(pick)
            self.window._export_memory()
            self.assertEqual(victim.read_text(), "keep")
            payload = json.loads(target.read_text(encoding="utf-8"))
            keys = [f["key"] for f in payload["facts"]]
            self.assertEqual(keys, ["Drink", "Late"], keys)
            self.assertIn("3 unreadable entries were skipped",
                          self.window.mem_export_label.text())

    def test_import_bounds_bidi_dupes_and_save_shapes(self):
        store = self._bind(_Store4())
        payload = json.dumps({"facts": [
            {"key": "Good", "value": "yes"},
            {"key": "good", "value": "changed"},
            {"key": "Long", "value": "x" * 20000},
            {"key": "Bad\u202e", "value": "x"},
            {"key": "Ctrl", "value": "a\x00b"},
        ]})
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "in.json")
            pathlib.Path(path).write_text(payload, encoding="utf-8")
            self._picker(lambda *a, **k: path)
            self.window._import_memory()
        self.assertEqual([f["key"] for f in store.facts], ["Good"])
        self.assertEqual(store.facts[0]["value"], "yes")
        label = self.window.mem_export_label.text()
        self.assertIn("Imported 1", label, label)
        self.assertIn("skipped 4", label, label)
        store.save_result = "false"
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "in.json")
            pathlib.Path(path).write_text(
                '{"facts": [{"key": "K", "value": "V"}]}',
                encoding="utf-8")
            self._picker(lambda *a, **k: path)
            self.window._import_memory()
        self.assertIn("refused 1",
                      self.window.mem_export_label.text())

    def test_import_private_toggle_mid_loop_stops(self):
        store = self._bind(_Store4())
        real_save = store.save_fact
        calls = {"n": 0}

        def save(category, key, value, source="user"):
            calls["n"] += 1
            if calls["n"] == 1:
                self.window._mem_private_on = lambda: True
            return real_save(category, key, value, source=source)

        store.save_fact = save
        payload = json.dumps({"facts": [
            {"key": "A", "value": "a"},
            {"key": "B", "value": "b"},
        ]})
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "in.json")
            pathlib.Path(path).write_text(payload, encoding="utf-8")
            self._picker(lambda *a, **k: path)
            self.window._import_memory()
        self.assertEqual([f["key"] for f in store.facts], ["A"])
        self.assertIn("private",
                      self.window.mem_export_label.text().lower())

    def test_forget_truthiness_and_invalid_ids(self):
        store = self._bind(_Store4([_fact(1, "A", "a")]))
        self.window._refresh_memories()
        store.delete_result = "false"
        self.window._forget_memory_facts([1])
        self.assertEqual([f["key"] for f in store.facts], ["A"])
        self.assertTrue(any("could not" in n for n in self.notes),
                        self.notes)
        self.notes.clear()
        store.delete_result = None
        self.window._forget_memory_facts([1.0, "1", True])
        self.assertEqual([f["key"] for f in store.facts], ["A"])
        self.assertTrue(any("not a valid" in n for n in self.notes),
                        self.notes)

    def test_undo_shapes_pin_and_rename_id(self):
        store = self._bind(_Store4([_fact(1, "Keep", "safe")]))
        fact = _fact(2, "Drink", "tea")
        fact["user_pinned"] = "false"
        fact["_rename_new_id"] = True
        fact["_rename_new_value"] = "coffee"
        self.window._mem_undone_facts = [fact, "junk",
                                         _fact(3, "", "x"),
                                         {"id": 4, "key": "List",
                                          "value": ["x"],
                                          "category": "general"}]
        self.window._undo_mem_forget()
        keys = [f["key"] for f in store.facts]
        self.assertIn("Keep", keys)
        self.assertIn("Drink", keys)
        self.assertNotIn("List", keys)
        self.assertEqual(store.pin_calls, [])
        self.assertTrue(any("could not be restored" in n
                            for n in self.notes), self.notes)

    def test_rename_read_failure_refuses_and_save_shape(self):
        store = self._bind(_Store4([_fact(1, "Drink", "tea"),
                                    _fact(2, "Food", "rice")]))
        store.broken_read = True
        self.window._mem_editing_fact = _fact(1, "Drink", "tea")
        self.window.input_mem_k.setText("Food")
        self.window.input_mem_v.setText("coffee")
        self.window._add_memory_fact()
        values = {f["key"]: f["value"] for f in store.facts}
        self.assertEqual(values, {"Drink": "tea", "Food": "rice"})
        self.assertIsNotNone(self.window._mem_editing_fact)
        store.broken_read = False
        store.save_result = "false"
        self.window.input_mem_k.setText("Beverage")
        self.window._add_memory_fact()
        values = {f["key"]: f["value"] for f in store.facts}
        self.assertEqual(values, {"Drink": "tea", "Food": "rice"})
        self.assertIsNotNone(self.window._mem_editing_fact)

    def test_add_bounds_bidi_and_identical_update_wording(self):
        store = self._bind(_Store4([_fact(1, "Drink", "tea")]))
        self.window.input_mem_k.setText("Bad\u202eKey")
        self.window.input_mem_v.setText("x")
        self.window._add_memory_fact()
        self.assertEqual(len(store.facts), 1)
        self.window.input_mem_k.setText("Long")
        self.window.input_mem_v.setText("x" * 20000)
        self.window._add_memory_fact()
        self.assertEqual(len(store.facts), 1)
        self.window.input_mem_k.setText("Drink")
        self.window.input_mem_v.setText("tea")
        self.window._add_memory_fact()
        self.assertFalse(any("replaced" in n for n in self.notes),
                         self.notes)

    def test_show_undo_label_shapes_flattened(self):
        self._bind(_Store4())
        self.window._show_mem_undo(
            [_fact(1, "A\nForged: yes\u202e", "a")])
        label = self.window._mem_undo_label.text()
        self.assertNotIn("\n", label)
        self.assertNotIn("\u202e", label)
        self.window._show_mem_undo(["junk"])
        self.assertNotIn("junk", self.window._mem_undo_label.text())


if __name__ == "__main__":
    unittest.main()
