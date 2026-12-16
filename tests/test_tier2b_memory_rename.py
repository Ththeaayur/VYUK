"""Tier 2 Group B — regression: renaming a memory fact must NOT
delete the old fact when the new save is refused.

gui/window_memory_web.py _add_memory_fact (rename path): a refused
new save (save_fact returns False, or raises ValueError for a
credential-shaped value) used to still call delete_fact(old id) —
data loss. The fix only deletes the old fact when the new save
returned True, and keeps the edit open so the user can fix it.

Qt only: the real MainWindow offscreen (tests.test_chat_ui
WindowBase), same harness as the E-F202/E-F204 suites. The
refresh/undo side effects are stubbed on the instance so the test
pins only the save/delete decision.
"""

import os
import pathlib
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    import PySide6  # noqa: F401 — availability probe only
    from tests.test_chat_ui import WindowBase
    _QT = True
except Exception:  # noqa: BLE001 — Qt unavailable, GUI tests skip
    _QT = False
    WindowBase = object  # type: ignore[assignment]


class _FakeStore:
    """save_fact returns False (refused) or raises, per mode."""

    def __init__(self, mode="refused"):
        self.mode = mode
        self.deleted = []
        self.saved = []

    def save_fact(self, category, key, value, source="user"):
        if self.mode == "raise":
            raise ValueError("looks like a credential")
        if self.mode == "refused":
            return False
        self.saved.append((category, key, value))
        return True

    def get_fact(self, category, key):
        if self.mode == "ok":
            return {"id": 99, "key": key}
        return None

    def set_user_pinned(self, fact_id, pinned):
        return True

    def delete_fact(self, fact_id):
        self.deleted.append(fact_id)
        return True


@unittest.skipUnless(_QT, "Qt unavailable")
class TestRenameRefusedSaveKeepsOldFact(WindowBase):
    OLD = {"id": 7, "key": "old key", "category": "general",
           "source": "user", "user_pinned": False}

    def _run_rename(self, store):
        import voice_assistant.core.gui_facade as facade
        import voice_assistant.gui.window_memory_web as wmw

        self._orig_facade_store = facade.memory_store
        self._orig_wmw_store = wmw.memory_store
        facade.memory_store = store
        wmw.memory_store = store
        self.addCleanup(setattr, facade, "memory_store",
                        self._orig_facade_store)
        self.addCleanup(setattr, wmw, "memory_store",
                        self._orig_wmw_store)
        self.window._show_page(2)
        self.window._mem_editing_fact = dict(self.OLD)
        self.window.input_mem_k.setText("new key")
        self.window.input_mem_v.setText("new value")
        self.window._undo_shown = []
        self.window._show_mem_undo = (
            lambda facts, label="": self.window._undo_shown.append(
                (facts, label)))
        self.window._refresh_memories = lambda: None
        self.window._add_memory_fact()

    def test_refused_save_keeps_old_fact(self):
        store = _FakeStore(mode="refused")
        self._run_rename(store)
        self.assertEqual(store.deleted, [],
                         "refused rename must not delete the old fact")
        self.assertEqual(self.window._mem_editing_fact, self.OLD,
                         "edit stays open after a refused rename")

    def test_raising_save_keeps_old_fact(self):
        store = _FakeStore(mode="raise")
        self._run_rename(store)  # must not raise out of the slot
        self.assertEqual(store.deleted, [],
                         "raising rename must not delete the old fact")
        self.assertEqual(self.window._mem_editing_fact, self.OLD)

    def test_successful_save_deletes_old_fact(self):
        store = _FakeStore(mode="ok")
        self._run_rename(store)
        self.assertEqual(store.deleted, [7],
                         "successful rename still deletes the old fact")
        self.assertEqual(self.window._undo_shown[0][0][0]["id"], 7)


if __name__ == "__main__":
    unittest.main()
