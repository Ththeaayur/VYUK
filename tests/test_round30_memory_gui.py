import os
import pathlib
import sys
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    import PySide6  # noqa: F401
    from PySide6.QtWidgets import QApplication, QLabel
    from tests.test_chat_ui import WindowBase
    _QT = True
except Exception:
    _QT = False
    WindowBase = object


class _Store:
    def __init__(self, facts=()):
        self.facts = [dict(f) for f in facts]
        self.next_id = 100
        self.fail_delete = set()
        self.refuse_save = False
        self.pin_ok = True

    def get_all_facts(self):
        return [dict(f) for f in self.facts]

    def search_facts(self, query):
        q = query.lower()
        return [dict(f) for f in self.facts
                if q in str(f.get("key") or "").lower()
                or q in str(f.get("value") or "").lower()]

    def save_fact(self, category, key, value, source="user"):
        if self.refuse_save:
            return False
        for f in self.facts:
            if (str(f.get("category") or "").lower() == category.lower()
                    and str(f.get("key") or "").lower() == key.lower()):
                f["value"] = value
                return True
        self.next_id += 1
        self.facts.append({"id": self.next_id, "category": category,
                           "key": key, "value": value, "source": source,
                           "user_pinned": False})
        return True

    def get_fact(self, category, key):
        for f in self.facts:
            if (str(f.get("category") or "").lower() == category.lower()
                    and str(f.get("key") or "").lower() == key.lower()):
                return dict(f)
        return None

    def delete_fact(self, fact_id):
        if fact_id in self.fail_delete:
            return False
        before = len(self.facts)
        self.facts = [f for f in self.facts if f.get("id") != fact_id]
        return len(self.facts) != before

    def set_user_pinned(self, fact_id, pinned):
        if not self.pin_ok:
            return False
        for f in self.facts:
            if f.get("id") == fact_id:
                f["user_pinned"] = pinned
                return True
        return False


def _fact(fid, key, value, category="general"):
    return {"id": fid, "key": key, "value": value,
            "category": category, "source": "user",
            "user_pinned": False, "updated_at": "2026-12-18 10:00:00"}


@unittest.skipUnless(_QT, "Qt unavailable")
class TestMemoryGuiDeep(WindowBase):
    def _bind(self, store):
        import voice_assistant.core.gui_facade as facade
        import voice_assistant.gui.window_memory_web as wmw
        self._orig = (facade.memory_store, wmw.memory_store)
        facade.memory_store = store
        wmw.memory_store = store
        self.addCleanup(setattr, facade, "memory_store", self._orig[0])
        self.addCleanup(setattr, wmw, "memory_store", self._orig[1])
        self.window._show_page(2)
        self.notes = []
        self.window._notify = lambda text: self.notes.append(text)
        return store

    def _cards(self):
        from voice_assistant.gui.window_pages_memory import MemoryFactCard
        return self.window.memory_list.findChildren(MemoryFactCard)

    def test_private_mode_blanks_fact_list_and_documents(self):
        store = self._bind(_Store([_fact(1, "Secret key", "Secret value")]))
        self.window._refresh_memories()
        self.assertTrue(self._cards())
        self.window._doc_list.addItem("Private doc title")
        self.window._doc_detail.setText("Private passage")
        self.window._mem_private_on = lambda: True
        self.window._refresh_memories()
        self.window._refresh_documents()
        self.assertEqual(self._cards(), [])
        self.assertTrue(self.window._mem_list_private.isVisibleTo(
            self.window.memory_list.parentWidget())
            or not self.window._mem_list_private.isHidden())
        self.assertEqual(self.window._doc_list.count(), 0)
        self.assertNotIn("Private passage",
                         self.window._doc_detail.text())
        self.assertIn("Private mode", self.window._doc_count_label.text())
        self.assertIsNotNone(store)

    def test_private_mode_export_refused(self):
        self._bind(_Store([_fact(1, "K", "V")]))
        self.window._mem_private_on = lambda: True
        picked = []
        from voice_assistant.gui.design_system.dialogs import HudDialog
        orig = HudDialog.pick_file
        HudDialog.pick_file = staticmethod(
            lambda *a, **k: picked.append(1) or "")
        self.addCleanup(setattr, HudDialog, "pick_file", orig)
        self.window._export_memory()
        self.assertEqual(picked, [])
        self.assertIn("Private mode",
                      self.window.mem_export_label.text())

    def test_undo_timer_second_forget_survives_first_timer(self):
        self._bind(_Store())
        import voice_assistant.gui.window_shell_memoryio as mio
        callbacks = []
        orig = mio.QTimer.singleShot
        mio.QTimer.singleShot = staticmethod(
            lambda _ms, fn: callbacks.append(fn))
        self.addCleanup(setattr, mio.QTimer, "singleShot", orig)
        self.window._mem_private_on = lambda: False
        self.window._show_mem_undo([_fact(1, "First", "a")])
        self.window._show_mem_undo([_fact(2, "Second", "b")])
        callbacks[0]()
        self.assertFalse(self.window._mem_undo_bar.isHidden())
        self.assertEqual(
            [f["key"] for f in self.window._mem_undone_facts],
            ["Second"])
        callbacks[1]()
        self.assertTrue(self.window._mem_undo_bar.isHidden())

    def test_bulk_forget_partial_failure_named(self):
        store = self._bind(_Store([_fact(1, "A", "a"),
                                   _fact(2, "B", "b")]))
        store.fail_delete = {2}
        self.window._mem_private_on = lambda: False
        self.window._refresh_memories()
        self.window._forget_memory_facts([1, 2])
        label = self.window._mem_undo_label.text()
        self.assertIn("1", label)
        self.assertTrue("could not" in label or self.notes,
                        f"label={label!r} notes={self.notes!r}")
        self.assertEqual([f["key"] for f in store.facts], ["B"])

    def test_undo_does_not_overwrite_recreated_fact(self):
        store = self._bind(_Store([_fact(5, "Drink", "coffee")]))
        self.window._mem_undone_facts = [_fact(1, "Drink", "tea")]
        self.window._undo_mem_forget()
        self.assertEqual(store.get_fact("general", "Drink")["value"],
                         "coffee")
        self.assertTrue(any("kept" in n.lower() for n in self.notes),
                        self.notes)

    def test_rename_onto_existing_key_refused(self):
        store = self._bind(_Store([_fact(1, "Old", "a"),
                                   _fact(2, "Taken", "b")]))
        self.window._mem_editing_fact = _fact(1, "Old", "a")
        self.window.input_mem_k.setText("Taken")
        self.window.input_mem_v.setText("new")
        self.window._add_memory_fact()
        self.assertEqual(store.get_fact("general", "Taken")["value"], "b")
        self.assertEqual(store.get_fact("general", "Old")["value"], "a")
        self.assertIsNotNone(self.window._mem_editing_fact)
        self.assertTrue(self.notes)

    def test_add_duplicate_and_refused_feedback(self):
        store = self._bind(_Store([_fact(1, "Drink", "tea")]))
        self.window.input_mem_k.setText("Drink")
        self.window.input_mem_v.setText("coffee")
        self.window._add_memory_fact()
        self.assertTrue(any("Updated" in n for n in self.notes),
                        self.notes)
        store.refuse_save = True
        self.window.input_mem_k.setText("Other")
        self.window.input_mem_v.setText("value")
        self.window._add_memory_fact()
        self.assertEqual(self.window.input_mem_k.text(), "Other")
        self.assertTrue(any("Could not" in n or "could not" in n
                            for n in self.notes), self.notes)

    def test_edit_refused_keeps_save_changes_label(self):
        store = self._bind(_Store([_fact(1, "Old", "a")]))
        store.refuse_save = True
        self.window._on_fact_edit(_fact(1, "Old", "a"))
        self.window.input_mem_v.setText("changed")
        self.window._add_memory_fact()
        btn = self.window._mem_add_row_widgets[2]
        self.assertEqual(btn.text(), "Save changes")
        self.assertIsNotNone(self.window._mem_editing_fact)

    def test_fact_card_html_is_plain_text(self):
        self._bind(_Store([_fact(1, "<b>Key</b>",
                                 "<i>Value</i> &amp; more")]))
        self.window._refresh_memories()
        cards = self._cards()
        self.assertTrue(cards)
        from PySide6.QtCore import Qt
        self.assertEqual(cards[0].factKeyLabel.textFormat(),
                         Qt.TextFormat.PlainText)
        self.assertEqual(cards[0].factValueLabel.text(),
                         "<i>Value</i> &amp; more")

    def test_pin_failure_feedback(self):
        store = self._bind(_Store([_fact(1, "A", "a")]))
        store.pin_ok = False
        self.window._on_fact_pin(_fact(1, "A", "a"))
        self.assertTrue(self.notes)

    def test_import_overwrite_and_skip_reason(self):
        store = self._bind(_Store([_fact(1, "Drink", "tea")]))
        payload = ('{"facts": [{"category": "general", "key": "Drink",'
                   ' "value": "coffee"}, {"key": "", "value": "x"},'
                   ' {"key": "Bad", "value": ""}]}')
        with tempfile.NamedTemporaryFile(
                "w", suffix=".json", delete=False) as fh:
            fh.write(payload)
            path = fh.name
        self.addCleanup(os.unlink, path)
        from voice_assistant.gui.design_system.dialogs import HudDialog
        orig = HudDialog.pick_file
        HudDialog.pick_file = staticmethod(lambda *a, **k: path)
        self.addCleanup(setattr, HudDialog, "pick_file", orig)
        self.window._import_memory()
        note = self.window.mem_export_label.text()
        self.assertIn("replaced", note)
        self.assertIn("skipped 2", note)
        self.assertEqual(store.get_fact("general", "Drink")["value"],
                         "coffee")

    def test_empty_search_action_clears_search(self):
        self._bind(_Store([_fact(1, "Drink", "tea")]))
        self.window.mem_search.setText("zzzz")
        self.window._refresh_memories()
        self.assertFalse(self.window.mem_empty.isHidden())
        btn = self.window.mem_empty._button
        self.assertEqual(btn.text(), "Clear search")
        btn.click()
        self.assertEqual(self.window.mem_search.text(), "")


@unittest.skipUnless(_QT, "Qt unavailable")
def _install_pkg_alias():
    import types
    if "voice_assistant" not in sys.modules:
        pkg = types.ModuleType("voice_assistant")
        pkg.__path__ = [str(ROOT)]
        sys.modules["voice_assistant"] = pkg
        core_pkg = types.ModuleType("voice_assistant.core")
        core_pkg.__path__ = [str(ROOT / "core")]
        sys.modules["voice_assistant.core"] = core_pkg
        gui_pkg = types.ModuleType("voice_assistant.gui")
        gui_pkg.__path__ = [str(ROOT / "gui")]
        sys.modules["voice_assistant.gui"] = gui_pkg


class TestNotesGuiDeep(unittest.TestCase):
    def setUp(self):
        _install_pkg_alias()
        self.app = QApplication.instance() or QApplication([])

    def _page(self, entries, broken=0, load_error=False):
        from voice_assistant.gui.window_pages_p5 import NotesPage

        def load():
            if load_error:
                raise RuntimeError("store gone")
            return [dict(e) for e in entries], broken

        page = NotesPage(providers={"load": load})
        self.addCleanup(page.deleteLater)
        return page

    def test_load_failure_honest(self):
        import voice_assistant.gui.window_pages_p5 as p5
        orig = p5._is_private
        p5._is_private = lambda: False
        self.addCleanup(setattr, p5, "_is_private", orig)
        broken_page = self._page([], load_error=True)
        broken_page.refresh()
        self.assertTrue(broken_page._empty.isHidden()
                        or "couldn't be read" in
                        broken_page._broken_label.text())
        self.assertIn("couldn't be read",
                      broken_page._broken_label.text())

    def test_edit_long_title_not_truncated(self):
        title = "T" * 150
        page = self._page([{"key": "n1", "title": title,
                            "text": "body", "added": "2026-12-18"}])
        page.refresh()
        page._open_edit("n1")
        from PySide6.QtWidgets import QLineEdit
        edits = page._drawer.findChildren(QLineEdit)
        self.assertTrue(edits)
        self.assertEqual(edits[0].text(), title)

    def test_refresh_updates_open_detail(self):
        entries = [{"key": "n1", "title": "Old", "text": "old body",
                    "added": "2026-12-18"}]
        page = self._page(entries)
        page.refresh()
        page._open_detail("n1")
        entries[0] = {"key": "n1", "title": "New", "text": "new body",
                      "added": "2026-12-18"}
        page._load = lambda: ([dict(entries[0])], 0)
        page.refresh()
        texts = [w.text() for w in page._drawer.findChildren(QLabel)]
        self.assertIn("new body", texts)


@unittest.skipUnless(_QT, "Qt unavailable")
class TestContactsGuiDeep(unittest.TestCase):
    def setUp(self):
        _install_pkg_alias()
        self.app = QApplication.instance() or QApplication([])

    def _stub(self):
        from PySide6.QtWidgets import QVBoxLayout, QWidget
        from voice_assistant.gui.design_system.drawer import ContextDrawer
        from voice_assistant.gui.window_pages_views import PagesViewsMixin

        class Stub(PagesViewsMixin):
            pass

        stub = Stub()
        stub._views_contacts_drawer = ContextDrawer(title="Contact")
        stub._views_contacts_main = QWidget()
        stub._views_contacts = [
            {"person": "Mum", "details": ["phone: 111"]}]
        stub._views_contact_name = "Mum"
        stub._views_private_on = lambda: False
        stub._views_drawer_clear = lambda drawer: None
        stub._views_drawer_close_row = lambda *a: QVBoxLayout()
        stub._views_contact_related = lambda *a: None
        stub.toasts = []
        stub._views_toast = lambda text: stub.toasts.append(text)
        return stub

    def test_drawer_rereads_store_not_stale_cache(self):
        import voice_assistant.core.gui_facade as facade
        stub = self._stub()
        fresh = [{"person": "Mum", "details": ["phone: 999"]}]
        orig = facade.skills_admin_schedules.list_contacts
        facade.skills_admin_schedules.list_contacts = lambda: fresh
        self.addCleanup(
            setattr, facade.skills_admin_schedules,
            "list_contacts", orig)
        stub._views_contact_drawer_form("Mum")
        texts = [w.text() for w in
                 stub._views_contacts_drawer.findChildren(QLabel)]
        self.assertIn("999", texts)
        self.assertNotIn("111", texts)

    def test_delete_last_detail_confirm_names_contact_removal(self):
        import voice_assistant.core.gui_facade as facade
        stub = self._stub()
        seen = {}
        stub._views_confirm_write = (
            lambda kind, title, text, **k: seen.update(text=text)
            or False)
        stub._views_contact_delete_detail("Mum", "phone: 111")
        self.assertIn("contact", seen["text"].lower())
        self.assertIn("removed", seen["text"].lower())

    def test_save_new_existing_name_discloses_merge(self):
        import voice_assistant.core.gui_facade as facade
        stub = self._stub()
        stub._views_close_drawer = lambda *a: None
        stub._refresh_contacts_page = lambda: None
        stub._on_views_contact_picked = lambda name: None
        mod = facade.skills_admin_schedules
        orig_list, orig_card = mod.list_contacts, mod.contact_card
        mod.list_contacts = lambda: [
            {"person": "Mum", "details": ["phone: 111"]}]
        mod.contact_card = lambda **k: "Saved Mum."
        self.addCleanup(setattr, mod, "list_contacts", orig_list)
        self.addCleanup(setattr, mod, "contact_card", orig_card)
        stub._views_contact_save_new("Mum", "email: a@b.c")
        self.assertTrue(any("already" in t for t in stub.toasts),
                        stub.toasts)


if __name__ == "__main__":
    unittest.main()
