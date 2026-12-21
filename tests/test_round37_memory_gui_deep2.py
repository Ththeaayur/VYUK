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
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QLabel
    from tests.test_chat_ui import WindowBase
    from tests.test_round30_memory_gui import _Store, _fact
    _QT = True
except Exception:
    _QT = False
    WindowBase = object


class _Store2(_Store):
    def __init__(self, facts=()):
        super().__init__(facts)
        self.saved_sources = []
        self.broken = False
        self.episode_mode = "ok"

    def get_all_facts(self):
        if self.broken:
            raise RuntimeError("store gone")
        return super().get_all_facts()

    def save_fact(self, category, key, value, source="user"):
        self.saved_sources.append(source)
        return super().save_fact(category, key, value, source=source)

    def _execute(self, sql, params=(), fetch=False, fetch_one=False):
        if self.episode_mode == "raise":
            raise RuntimeError("episodes gone")
        if "COUNT(*) AS n" in sql:
            return {"n": 80}
        if "GROUP BY date" in sql:
            return [{"date": "2026-12-18", "count": 80}]
        return [{"id": i, "date": "2026-12-18", "ts": i,
                 "kind": "note", "text": "x" * 600 if i == 0 else "hi"}
                for i in range(50)]


@unittest.skipUnless(_QT, "Qt unavailable")
class TestMemoryGuiDeep2(WindowBase):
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
        self.systems = []
        self.window._notify = lambda text: self.notes.append(text)
        self.window._add_system = lambda text: self.systems.append(text)
        self.window._mem_private_on = lambda: False
        return store

    def _cards(self):
        from voice_assistant.gui.window_pages_memory import MemoryFactCard
        return self.window.memory_list.findChildren(MemoryFactCard)

    def _all_label_texts(self):
        return [w.text() for w in self.window.findChildren(QLabel)]

    def test_case_only_rename_and_its_undo(self):
        store = self._bind(_Store2([_fact(1, "Drink", "tea")]))
        self.window._mem_editing_fact = _fact(1, "Drink", "tea")
        self.window.input_mem_k.setText("drink")
        self.window.input_mem_v.setText("coffee")
        self.window._add_memory_fact()
        self.assertEqual(len(store.facts), 1)
        self.assertEqual(store.facts[0]["value"], "coffee")
        self.assertNotIn("both", self.window._mem_undo_label.text())
        self.window._undo_mem_forget()
        self.assertEqual(len(store.facts), 1)
        self.assertEqual(store.facts[0]["value"], "tea")
        self.assertFalse(any("both" in n for n in self.notes),
                         self.notes)

    def test_undo_restore_failure_keeps_renamed_copy(self):
        store = self._bind(_Store2([_fact(9, "New", "coffee")]))
        store.refuse_save = True
        old = _fact(1, "Old", "tea")
        old["_rename_new_id"] = 9
        self.window._mem_undone_facts = [old]
        self.window._undo_mem_forget()
        self.assertEqual([f["key"] for f in store.facts], ["New"])
        self.assertTrue(any("could not be restored" in n
                            for n in self.notes), self.notes)

    def test_undo_keeps_renamed_copy_changed_since(self):
        store = self._bind(_Store2([_fact(9, "New", "edited later")]))
        old = _fact(1, "Old", "tea")
        old["_rename_new_id"] = 9
        old["_rename_new_value"] = "coffee"
        self.window._mem_undone_facts = [old]
        self.window._undo_mem_forget()
        values = {f["key"]: f["value"] for f in store.facts}
        self.assertEqual(values, {"New": "edited later", "Old": "tea"})
        self.assertTrue(any("renamed" in n and "kept" in n.lower()
                            for n in self.notes), self.notes)

    def test_undo_restores_source_and_names_pin_failure(self):
        store = self._bind(_Store2())
        store.pin_ok = False
        fact = _fact(1, "Drink", "tea")
        fact["source"] = "learned"
        fact["user_pinned"] = True
        self.window._mem_undone_facts = [fact]
        self.window._undo_mem_forget()
        self.assertEqual(store.saved_sources, ["learned"])
        self.assertTrue(any("pin" in n.lower() for n in self.notes),
                        self.notes)

    def test_private_blanks_projects_undo_and_web_detail(self):
        goal = _fact(1, "goal1", json.dumps(
            {"name": "SecretGoal", "target": 10, "progress": 3}),
            category="goals")
        self._bind(_Store2([goal, _fact(2, "Drink", "tea")]))
        self.window._refresh_memories()
        self.assertTrue(any("SecretGoal" in t
                            for t in self._all_label_texts()))
        self.window._show_mem_undo([_fact(2, "Drink", "tea")])
        self.window._web_selected_fact = _fact(2, "Drink", "tea")
        self.window._populate_web_detail(_fact(2, "Drink", "tea"))
        self.window.mem_web_detail.setVisible(True)
        self.window._mem_private_on = lambda: True
        self.window._refresh_memories()
        self.assertFalse(any("SecretGoal" in t
                             for t in self._all_label_texts()),
                         self._all_label_texts())
        self.assertEqual(self.window._mem_undone_facts, [])
        self.assertNotIn("Drink", self.window._mem_undo_label.text())
        self.assertIsNone(self.window._web_selected_fact)
        self.assertTrue(self.window.mem_web_detail.isHidden())
        self.assertNotIn("tea", self.window.web_detail_value.text())

    def test_learned_forget_private_unnamed_and_failure_named(self):
        self._bind(_Store2())
        module = types.SimpleNamespace(
            forget_user_fact=lambda fid: True,
            forget_learned_fact=lambda fid: True,
            get_all_user_facts=lambda: [],
            get_learned_facts=lambda: [])
        self.window._learning_module = lambda: module
        self.window._refresh_learned_facts = lambda mark_seen=False: None
        self.window._refresh_memories = lambda: None
        self.window._mem_private_on = lambda: True
        self.window._forget_learned_fact(1, "your secret drink")
        self.assertFalse(any("secret" in s for s in self.systems),
                         self.systems)
        module.forget_user_fact = lambda fid: False
        self.window._mem_private_on = lambda: False
        self.window._forget_learned_fact(1, "your drink")
        self.assertTrue(any("could not" in n.lower()
                            for n in self.notes), self.notes)

    def test_store_read_failure_clears_stale_cards(self):
        store = self._bind(_Store2([_fact(1, "Drink", "tea")]))
        self.window._refresh_memories()
        self.assertTrue(self._cards())
        store.broken = True
        self.window._refresh_memories()
        self.assertEqual(self._cards(), [])
        self.assertIn("couldn't", self.window.mem_count_label.text()
                      .lower())

    def test_export_private_toggle_and_overwrite_named(self):
        self._bind(_Store2([_fact(1, "Drink", "tea")]))
        from voice_assistant.gui.design_system.dialogs import HudDialog
        orig = HudDialog.pick_file
        self.addCleanup(setattr, HudDialog, "pick_file", orig)
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "mem.json")
            pathlib.Path(path).write_text("old", encoding="utf-8")

            def pick(*a, **k):
                self.window._mem_private_on = lambda: True
                return path

            HudDialog.pick_file = staticmethod(pick)
            self.window._export_memory()
            self.assertEqual(pathlib.Path(path).read_text(), "old")
            self.window._mem_private_on = lambda: False
            HudDialog.pick_file = staticmethod(lambda *a, **k: path)
            self.window._export_memory()
            self.assertIn("replaced",
                          self.window.mem_export_label.text().lower())
            payload = json.loads(pathlib.Path(path).read_text())
            self.assertEqual(payload["facts"][0]["key"], "Drink")
            self.assertEqual(os.listdir(tmp), ["mem.json"])

    def test_import_shapes_skipped_not_coerced(self):
        store = self._bind(_Store2())
        payload = json.dumps({"facts": [
            {"key": "Good", "value": "yes", "category": "general"},
            {"key": "Num", "value": 123},
            {"key": "List", "value": ["x"]},
            {"key": True, "value": "x"},
            {"key": "Cat", "value": "x", "category": 5},
        ]})
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "in.json")
            pathlib.Path(path).write_text(payload, encoding="utf-8")
            from voice_assistant.gui.design_system.dialogs import (
                HudDialog)
            orig = HudDialog.pick_file
            HudDialog.pick_file = staticmethod(lambda *a, **k: path)
            self.addCleanup(setattr, HudDialog, "pick_file", orig)
            self.window._import_memory()
        self.assertEqual([f["key"] for f in store.facts], ["Good"])
        self.assertIn("skipped 4",
                      self.window.mem_export_label.text())

    def test_import_private_toggle_during_picker(self):
        store = self._bind(_Store2())
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "in.json")
            pathlib.Path(path).write_text(
                '{"facts": [{"key": "K", "value": "V"}]}',
                encoding="utf-8")
            from voice_assistant.gui.design_system.dialogs import (
                HudDialog)
            orig = HudDialog.pick_file

            def pick(*a, **k):
                self.window._mem_private_on = lambda: True
                return path

            HudDialog.pick_file = staticmethod(pick)
            self.addCleanup(setattr, HudDialog, "pick_file", orig)
            self.window._import_memory()
        self.assertEqual(store.facts, [])

    def _stub_documents(self, dm):
        import voice_assistant.core.gui_facade as facade
        orig = facade.document_memory
        facade.document_memory = dm
        self.addCleanup(setattr, facade, "document_memory", orig)

    def test_documents_failure_clears_stale_and_cap_named(self):
        self._bind(_Store2())
        files = [{"title": f"Doc{i}", "snippet": "s",
                  "source": f"/tmp/{i}"} for i in range(50)]
        state = {"fail": False}
        dm = types.SimpleNamespace(
            document_store_exists=lambda: True,
            list_documents=lambda limit=50: (
                (_ for _ in ()).throw(RuntimeError("gone"))
                if state["fail"] else
                {"files": files, "total_files": 75,
                 "total_passages": 90, "semantic_available": True}))
        self._stub_documents(dm)
        self.window._refresh_documents()
        self.assertEqual(self.window._doc_list.count(), 50)
        self.assertIn("50 of 75", self.window._doc_count_label.text())
        state["fail"] = True
        self.window._refresh_documents()
        self.assertEqual(self.window._doc_list.count(), 0)
        self.assertFalse(self.window._doc_forget_btn.isEnabled())
        self.assertIn("unavailable",
                      self.window._doc_count_label.text().lower())

    def test_document_forget_confirmation_survives_refresh(self):
        self._bind(_Store2())
        dm = types.SimpleNamespace(
            document_store_exists=lambda: True,
            list_documents=lambda limit=50: {
                "files": [], "total_files": 0, "total_passages": 0,
                "semantic_available": True},
            forget_documents=lambda source: {
                "ok": True, "passages_removed": 3})
        self._stub_documents(dm)
        from voice_assistant.gui.design_system.dialogs import HudDialog
        orig = HudDialog.confirm
        HudDialog.confirm = staticmethod(lambda *a, **k: True)
        self.addCleanup(setattr, HudDialog, "confirm", orig)
        self.window._doc_selected_source = "/tmp/doc"
        self.window._on_doc_forget()
        self.assertIn("Forgotten", self.window._doc_detail.text())
        self.assertIn("3", self.window._doc_detail.text())

    def test_inbox_failure_named_and_plain_text(self):
        self._bind(_Store2())
        import voice_assistant.core.gui_facade as facade
        row = {"kind": "new", "title": "<b>Secret</b>",
               "why": "<i>why</i>",
               "facts": [{"id": 1, "key": "<b>K</b>", "value": "V"}]}
        inbox = types.SimpleNamespace(
            collect_inbox_rows=lambda *a, **k: [row],
            mark_reviewed=lambda *a, **k: (_ for _ in ()).throw(
                RuntimeError("no")))
        orig = facade.review_inbox
        facade.review_inbox = inbox
        self.addCleanup(setattr, facade, "review_inbox", orig)
        self.window._refresh_memory_inbox(False)
        labels = [w for w in self.window._mem_inbox_rows_wrap
                  .findChildren(QLabel)]
        self.assertTrue(labels)
        self.assertTrue(all(
            w.textFormat() == Qt.TextFormat.PlainText
            for w in labels if "<" in w.text()))
        self.window._on_inbox_approve(row)
        self.assertTrue(any("could not" in n.lower()
                            for n in self.notes), self.notes)

    def test_episodes_cap_and_failure_honest(self):
        store = self._bind(_Store2())
        self.window._refresh_memory_episodes(False)
        texts = self._all_label_texts()
        self.assertTrue(any("50 of 80" in t for t in texts), texts)
        self.assertTrue(any("truncated" in t.lower() for t in texts),
                        texts)
        store.episode_mode = "raise"
        self.window._refresh_memory_episodes(False)
        self.assertIn("couldn't",
                      self.window._mem_episodes_empty.text().lower())

    def test_stat_read_failures_are_dashes_not_zero(self):
        store = self._bind(_Store2([_fact(1, "K", "V")]))
        store.episode_mode = "raise"
        module = types.SimpleNamespace(
            get_all_user_facts=lambda: (_ for _ in ()).throw(
                RuntimeError("gone")),
            get_learned_facts=lambda: [])
        self.window._learning_module = lambda: module
        self.window._refresh_memory_stat_strip(store.facts, False)
        numbers = [w.text() for w in self.window._mem_stat_numbers]
        self.assertEqual(numbers[1], "—")
        self.assertEqual(numbers[3], "—")

    def test_bulk_forget_dedupe_bool_and_failed_vs_gone(self):
        store = self._bind(_Store2([_fact(1, "A", "a"),
                                    _fact(2, "B", "b")]))
        self.window._refresh_memories()
        self.window._forget_memory_facts([1, 1, True])
        self.assertEqual([f["key"] for f in store.facts], ["B"])
        self.assertNotIn("could not",
                         self.window._mem_undo_label.text())
        store.fail_delete = {2}
        self.window._forget_memory_facts([99, 2])
        self.assertTrue(any("could not" in n.lower()
                            for n in self.notes), self.notes)
        self.assertEqual([f["key"] for f in store.facts], ["B"])

    def test_category_case_merged_and_search_cap_header(self):
        facts = [_fact(i, f"K{i}", "matchme",
                       category="General" if i % 2 else "general")
                 for i in range(250)]
        facts += [_fact(1000 + i, f"Other{i}", "zzz")
                  for i in range(50)]
        self._bind(_Store2(facts))
        self.window.mem_search.setText("matchme")
        self.window._refresh_memories()
        self.assertIn("200 of 250 matching",
                      self.window.mem_count_label.text())
        chips = [b.text() for b in self.window._mem_chip_buttons]
        self.assertEqual(
            sum(1 for c in chips if c.lower().startswith("general")),
            1, chips)
        self.assertTrue(any("(300)" in c for c in chips), chips)

    def test_edit_stale_changed_or_deleted_refused(self):
        store = self._bind(_Store2([_fact(1, "Drink", "newer")]))
        self.window._mem_editing_fact = _fact(1, "Drink", "tea")
        self.window.input_mem_k.setText("Drink")
        self.window.input_mem_v.setText("coffee")
        self.window._add_memory_fact()
        self.assertEqual(store.facts[0]["value"], "newer")
        self.assertIsNotNone(self.window._mem_editing_fact)
        self.assertTrue(any("changed" in n.lower()
                            for n in self.notes), self.notes)
        store.facts = []
        self.window._add_memory_fact()
        self.assertEqual(store.facts, [])
        self.assertTrue(any("gone" in n.lower()
                            for n in self.notes), self.notes)

    def test_pin_toggles_fresh_state_not_stale_card(self):
        fact = _fact(1, "Drink", "tea")
        fact["user_pinned"] = True
        store = self._bind(_Store2([fact]))
        stale = _fact(1, "Drink", "tea")
        stale["user_pinned"] = False
        self.window._on_fact_pin(stale)
        self.assertFalse(store.facts[0]["user_pinned"])

    def test_web_forget_arm_survives_old_timer(self):
        self._bind(_Store2([_fact(1, "A", "a"), _fact(2, "B", "b")]))
        import voice_assistant.gui.window_memory_web as wmw
        callbacks = []
        orig = wmw.QTimer.singleShot
        wmw.QTimer.singleShot = staticmethod(
            lambda _ms, fn: callbacks.append(fn))
        self.addCleanup(setattr, wmw.QTimer, "singleShot", orig)
        self.window._web_selected_fact = _fact(1, "A", "a")
        self.window._forget_web_fact()
        self.window._disarm_web_forget()
        self.window._web_selected_fact = _fact(2, "B", "b")
        self.window._forget_web_fact()
        callbacks[0]()
        self.assertTrue(self.window._web_forget_armed)
        self.assertEqual(self.window.btn_web_forget.text(),
                         "Tap again to forget")

    def test_forget_all_arm_names_scope(self):
        self._bind(_Store2())
        module = types.SimpleNamespace(
            get_learned_facts=lambda: [_fact(1, "A", "a"),
                                       _fact(2, "B", "b")],
            get_all_user_facts=lambda: [_fact(1, "A", "a")],
            forget_all_learned=lambda: 2)
        self.window._learning_module = lambda: module
        self.window._forget_all_learned()
        label = self.window.btn_forget_all_learned.text()
        self.assertIn("2", label)
        self.assertIn("hand-saved", label)


if __name__ == "__main__":
    unittest.main()
