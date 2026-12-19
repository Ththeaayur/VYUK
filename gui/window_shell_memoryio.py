# Refactor Phase 1 step 5: ShellMixin panel mixin, moved verbatim from gui/window_shell.py.
from pathlib import Path
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizeGrip,
    QSplitter,
    QSplitterHandle,
    QStackedLayout,
    QStackedWidget,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from .plain_error import plain_error_text
from .design_system.dialogs import HudDialog
from PySide6.QtCore import (
    QEvent,
    QRectF,
    QSettings,
    QSize,
    QThread,
    Qt,
    QTimer,
    Signal,
)
from voice_assistant.core.gui_facade import scheduler


def _memory_store():
    """The shared memory store, resolved at CALL time (the
    gui/memory_view._default_store shape): the facade rebinds
    memory_store under the harness shim, and a statically
    imported reference would keep the stub — so export, import,
    forget and undo would write to a store the page never reads.
    In production this returns the one singleton, unchanged."""
    from voice_assistant.core.gui_facade import memory_store

    return memory_store


class ShellMemoryIOMixin:
    def _mem_private_on(self) -> bool:
        try:
            from voice_assistant.core.gui_facade import (
                private_mode as _private_mode)
            return bool(_private_mode.private_mode_on())
        except Exception:
            return True

    def _note_mem_export(self, text: str):
        # A-19: the export label only exists after the Memory
        # page is built — a call before that must not raise.
        label = getattr(self, "mem_export_label", None)
        if label is None:
            return
        try:
            label.setText(text)
            label.setVisible(True)
        except Exception:  # noqa: BLE001 — a note never breaks export
            pass

    def _export_memory(self):
        import json as _json
        from datetime import datetime as _dt

        if self._mem_private_on():
            self._note_mem_export(
                "Private mode is on — memory export is paused "
                "until it is off.")
            return

        try:
            facts = _memory_store().get_all_facts()
        except Exception as e:  # noqa: BLE001
            self._note_mem_export(f"Couldn't read memory. {plain_error_text(e)}")
            return
        # P9: the export picker is an in-theme preamble now.
        path = HudDialog.pick_file(
            self, "Export memory",
            "Choose where to save your remembered facts as a "
            "JSON file.",
            "JSON files (*.json)", save=True,
            initial="visor-memory.json")
        if not path:
            return
        payload = {
            "app": "VYUK",
            "exported_at": _dt.now().isoformat(timespec="seconds"),
            "facts": [
                {"category": f.get("category", ""),
                 "key": f.get("key", ""), "value": f.get("value", "")}
                for f in facts
            ],
        }
        try:
            Path(path).write_text(
                _json.dumps(payload, indent=1, ensure_ascii=False),
                encoding="utf-8")
        except Exception as e:  # noqa: BLE001
            self._note_mem_export(f"Couldn't write the file. {plain_error_text(e)}")
            return
        self._note_mem_export(
            f"Saved {len(facts)} remembered facts to "
            f"{Path(path).name}.")

    # ------------------------------------------------ S12 methods
    def _remove_selected_reminder(self):
        """S12 (R1): cancel the reminder picked in the list —
        the scheduler always could; the page never asked."""
        item = (self.reminders_list.currentItem()
                if hasattr(self, "reminders_list") else None)
        label = (item.data(Qt.ItemDataRole.UserRole)
                 if item is not None else None)
        if not label:
            self._notify("Pick a reminder in the list first.")
            return
        if scheduler.cancel_reminder(str(label)):
            self._refresh_reminders()
            self._notify("Reminder removed.")
        else:
            self._refresh_reminders()
            self._notify("That reminder is already gone.")


    def _import_memory(self):
        """S12 (M3): bring facts in from an export file —
        the §7 export's missing other half."""
        import json as _json

        if self._mem_private_on():
            self._note_mem_export(
                "Private mode is on — memory import is paused "
                "until it is off.")
            return
        # P9: the import picker is an in-theme preamble now.
        path = HudDialog.pick_file(
            self, "Import memory",
            "Choose a memory export file to bring facts in from.",
            "JSON files (*.json);;All files (*)")
        if not path:
            return
        try:
            payload = _json.loads(
                Path(path).read_text(encoding="utf-8"))
        except Exception as e:  # noqa: BLE001
            self._note_mem_export(f"Couldn't read that file. {plain_error_text(e)}")
            return
        rows = payload.get("facts") if isinstance(payload, dict) \
            else payload
        if not isinstance(rows, list):
            self._note_mem_export(
                "That file doesn't hold a memory export — "
                "no facts list in it.")
            return
        saved = skipped = replaced = refused = 0
        for row in rows:
            if not isinstance(row, dict):
                skipped += 1
                continue
            key = str(row.get("key") or "").strip()
            value = str(row.get("value") or "").strip()
            if not key or not value:
                skipped += 1
                continue
            category = str(row.get("category") or "general").strip() \
                or "general"
            try:
                _before = _memory_store().get_fact(category, key)
            except Exception:  # noqa: BLE001
                _before = None
            try:
                if _memory_store().save_fact(category, key, value):
                    saved += 1
                    if isinstance(_before, dict) and str(
                            _before.get("value") or "") != value:
                        replaced += 1
                else:
                    refused += 1
            except Exception:  # noqa: BLE001
                refused += 1
        self._refresh_memories()
        note = f"Imported {saved} memor{'y' if saved == 1 else 'ies'}"
        if replaced:
            note += (f" · replaced {replaced} existing "
                     f"memor{'y' if replaced == 1 else 'ies'}")
        if skipped:
            note += f" · skipped {skipped} (no name or detail)"
        if refused:
            note += f" · refused {refused}"
        self._note_mem_export(note + ".")


    def _forget_selected_memory(self):
        """Forget the list-picked facts. One tap — the delete
        happens at once — with one-tap undo on the bar below
        (Build 6 §6.5: delete is the one action that cannot be
        taken back by re-asking, so the undo lives on the page
        for a few seconds after the delete)."""
        if not hasattr(self, "memory_list"):
            return
        fact_ids = [item.data(Qt.ItemDataRole.UserRole)
                    for item in self.memory_list.selectedItems()]
        fact_ids = [fid for fid in fact_ids if fid is not None]
        if not fact_ids:
            self._notify("Pick a memory in the list first.")
            return
        self._forget_memory_facts(fact_ids)

    def _forget_memory_fact(self, fact_id):
        """Forget one fact (a row's hover action)."""
        if fact_id is None:
            return
        self._forget_memory_facts([fact_id])

    def _forget_memory_facts(self, fact_ids):
        by_id = getattr(self, "_mem_facts_by_id", None) or {}
        gone = []
        failed = 0
        for fid in fact_ids:
            fact = by_id.get(fid)
            if fact is None:
                # The fact is not on the page (filtered out of
                # the list, or rejected from the Review Inbox):
                # read it from the store so the undo bar can
                # still restore it.
                try:
                    for row in _memory_store().get_all_facts():
                        if row.get("id") == fid:
                            fact = row
                            break
                except Exception:  # noqa: BLE001
                    fact = None
            if fact is None:
                failed += 1
                continue
            try:
                ok = bool(_memory_store().delete_fact(fid))
            except Exception:  # noqa: BLE001
                ok = False
            if ok:
                gone.append(dict(fact))
            else:
                failed += 1
        self._refresh_memories()
        if gone:
            label = None
            if failed:
                label = (
                    f"Forgot {len(gone)} "
                    f"memor{'y' if len(gone) == 1 else 'ies'} — "
                    f"{failed} could not be forgotten and "
                    f"{'is' if failed == 1 else 'are'} still stored.")
            self._show_mem_undo(gone, label=label)
        else:
            self._notify("Those memories were already gone.")

    def _show_mem_undo(self, facts, label=None):
        """The one-tap undo bar: the deleted facts, restorable
        for a few seconds. An explicit label (the rename) names
        the act instead of the fact; in private mode the bar
        never names a fact at all (M-26)."""
        self._mem_undone_facts = list(facts)
        undo_label = getattr(self, "_mem_undo_label", None)
        bar = getattr(self, "_mem_undo_bar", None)
        if undo_label is None or bar is None:
            return
        if self._mem_private_on():
            if len(facts) == 1:
                undo_label.setText("Fact forgotten")
            else:
                undo_label.setText(f"{len(facts)} facts forgotten")
        elif label is not None:
            undo_label.setText(label)
        elif len(facts) == 1:
            undo_label.setText(f"Forgot “{facts[0].get('key', '')}”.")
        else:
            undo_label.setText(f"Forgot {len(facts)} memories.")
        bar.setVisible(True)
        generation = getattr(self, "_mem_undo_generation", 0) + 1
        self._mem_undo_generation = generation
        QTimer.singleShot(
            8000,
            lambda generation=generation:
            self._hide_mem_undo(generation))

    def _hide_mem_undo(self, generation=None):
        if generation is not None and generation != getattr(
                self, "_mem_undo_generation", None):
            return
        bar = getattr(self, "_mem_undo_bar", None)
        if bar is not None:
            bar.setVisible(False)
        self._mem_undone_facts = []

    def _undo_mem_forget(self):
        """Put the just-forgotten facts back, exactly as they
        were (same category, key and value). A rename's undo
        also removes the new row the rename created (D-M3:
        forget-old + save-new together, one undo), and a pin
        the fact carried is put back on the restored row."""
        facts = list(getattr(self, "_mem_undone_facts", None) or [])
        self._hide_mem_undo()
        if not facts:
            return
        restored = 0
        leftovers = 0
        kept = 0
        failed = 0
        for fact in facts:
            category = str(fact.get("category") or "general")
            key = str(fact.get("key") or "")
            try:
                _current = _memory_store().get_fact(category, key)
            except Exception:  # noqa: BLE001
                _current = None
            if isinstance(_current, dict) and str(
                    _current.get("value") or "") != str(
                    fact.get("value") or ""):
                kept += 1
                continue
            _saved = False
            try:
                if _memory_store().save_fact(
                        category, key,
                        str(fact.get("value") or "")):
                    _saved = True
                    restored += 1
                    if fact.get("user_pinned"):
                        try:
                            fresh = _memory_store().get_fact(
                                category, key)
                            if fresh is not None:
                                _memory_store().set_user_pinned(
                                    fresh["id"], True)
                        except Exception:  # noqa: BLE001
                            pass
            except Exception:  # noqa: BLE001
                pass
            if not _saved:
                failed += 1
            new_id = fact.get("_rename_new_id")
            if new_id is not None:
                try:
                    removed = bool(
                        _memory_store().delete_fact(new_id))
                except Exception:  # noqa: BLE001
                    removed = False
                if not removed:
                    # 10b F1: the old fact was restored, but the
                    # renamed copy could not be removed — both
                    # rows are now stored; say so below instead
                    # of presenting a clean undo.
                    leftovers += 1
        self._refresh_memories()
        if restored or kept or failed:
            parts = []
            if restored:
                parts.append(
                    f"Restored {restored} memor"
                    f"{'y' if restored == 1 else 'ies'}.")
            if kept:
                parts.append(
                    f"Kept the current version of {kept} "
                    f"memor{'y' if kept == 1 else 'ies'} that "
                    "changed since — undo did not overwrite "
                    f"{'it' if kept == 1 else 'them'}.")
            if failed:
                parts.append(
                    f"{failed} memor{'y' if failed == 1 else 'ies'} "
                    "could not be restored.")
            if leftovers:
                parts.append(
                    f"{leftovers} renamed "
                    f"cop{'y' if leftovers == 1 else 'ies'} "
                    "could not be removed, so both versions "
                    "are stored.")
            self._notify(" ".join(parts))
        else:
            self._notify(
                "Couldn't restore those memories — "
                "the memory is full.")


    def _open_data_folder(self):
        """S12 (S1): open the folder her data lives in."""
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices

        from voice_assistant.core.gui_facade import DATA_DIR

        QDesktopServices.openUrl(
            QUrl.fromLocalFile(str(DATA_DIR)))
