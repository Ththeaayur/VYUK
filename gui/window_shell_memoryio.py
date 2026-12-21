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


def _clean_fact_text(value, limit):
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or len(text) > limit:
        return None
    for ch in text:
        code = ord(ch)
        if code < 32 or 127 <= code <= 159 \
                or 0x202a <= code <= 0x202e \
                or 0x2066 <= code <= 0x2069 \
                or 0xd800 <= code <= 0xdfff:
            return None
    return text


def _flat_label(value, limit=120):
    text = str(value or "")
    cleaned = "".join(
        ch if 32 <= ord(ch) < 127 or ord(ch) > 159 else " "
        for ch in text)
    cleaned = "".join(
        ch for ch in cleaned
        if not (0x202a <= ord(ch) <= 0x202e
                or 0x2066 <= ord(ch) <= 0x2069
                or 0xd800 <= ord(ch) <= 0xdfff))
    cleaned = " ".join(cleaned.split())
    return cleaned[:limit]


class ShellMemoryIOMixin:
    def _mem_private_on(self) -> bool:
        try:
            from voice_assistant.core.gui_facade import (
                private_mode as _private_mode)
            return _private_mode.private_mode_on() is not False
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
        import os as _os
        import tempfile as _tempfile
        from datetime import datetime as _dt

        if self._mem_private_on():
            self._note_mem_export(
                "Private mode is on — memory export is paused "
                "until it is off.")
            return
        path = HudDialog.pick_file(
            self, "Export memory",
            "Choose where to save your remembered facts as a "
            "JSON file.",
            "JSON files (*.json)", save=True,
            initial="vyuk-memory.json")
        if not path or not isinstance(path, str):
            return
        if self._mem_private_on():
            self._note_mem_export(
                "Private mode is on — memory export is paused "
                "until it is off. Nothing was written.")
            return
        try:
            facts = _memory_store().get_all_facts()
        except Exception as e:
            self._note_mem_export(f"Couldn't read memory. {plain_error_text(e)}")
            return
        if self._mem_private_on():
            self._note_mem_export(
                "Private mode is on — memory export is paused "
                "until it is off. Nothing was written.")
            return
        rows = []
        skipped = 0
        duplicates = 0
        seen = set()
        if isinstance(facts, (list, tuple)):
            for f in facts:
                if not isinstance(f, dict):
                    skipped += 1
                    continue
                category = _clean_fact_text(
                    f.get("category") or "general", 100)
                key = _clean_fact_text(f.get("key"), 500)
                value = _clean_fact_text(f.get("value"), 10000)
                if category is None or key is None or value is None:
                    skipped += 1
                    continue
                identity = (category.lower(), key.lower())
                if identity in seen:
                    duplicates += 1
                    continue
                seen.add(identity)
                rows.append({"category": category, "key": key,
                             "value": value})
        elif facts:
            skipped = 1
        payload = {
            "app": "VYUK",
            "exported_at": _dt.now().isoformat(timespec="seconds"),
            "facts": rows,
        }
        target = Path(path)
        replaced = target.exists() and not target.is_dir()
        tmp_name = None
        try:
            fd, tmp_name = _tempfile.mkstemp(
                dir=str(target.parent), prefix=".vyuk-memory-",
                suffix=".tmp")
            with _os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(_json.dumps(
                    payload, indent=1, ensure_ascii=False))
            if self._mem_private_on():
                Path(tmp_name).unlink(missing_ok=True)
                tmp_name = None
                self._note_mem_export(
                    "Private mode is on — memory export is paused "
                    "until it is off. Nothing was written.")
                return
            Path(tmp_name).replace(target)
            tmp_name = None
        except Exception as e:
            if tmp_name:
                try:
                    Path(tmp_name).unlink(missing_ok=True)
                except Exception:
                    pass
            self._note_mem_export(f"Couldn't write the file. {plain_error_text(e)}")
            return
        note = (f"Saved {len(rows)} remembered facts to "
                f"{_flat_label(target.name)}.")
        if replaced:
            note += " The file that was there was replaced."
        if skipped:
            note += f" {skipped} unreadable entries were skipped."
        if duplicates:
            note += (f" {duplicates} duplicate "
                     f"entr{'y was' if duplicates == 1 else 'ies were'} "
                     "skipped — the first copy was kept.")
        self._note_mem_export(note)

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
        if self._mem_private_on():
            self._note_mem_export(
                "Private mode is on — memory import is paused "
                "until it is off. Nothing was imported.")
            return
        try:
            if Path(path).stat().st_size > 10_000_000:
                self._note_mem_export(
                    "That file is too large for a memory export — "
                    "nothing was imported.")
                return
            def _no_dupes(pairs):
                obj = {}
                for _k, _v in pairs:
                    if _k in obj:
                        raise ValueError("duplicate key")
                    obj[_k] = _v
                return obj

            payload = _json.loads(
                Path(path).read_text(encoding="utf-8"),
                object_pairs_hook=_no_dupes)
        except Exception as e:  # noqa: BLE001
            self._note_mem_export(f"Couldn't read that file. {plain_error_text(e)}")
            return
        if isinstance(payload, dict) and "app" in payload \
                and payload.get("app") != "VYUK":
            self._note_mem_export(
                "That file doesn't hold a memory export — "
                "it is not a VYUK export.")
            return
        rows = payload.get("facts") if isinstance(payload, dict) \
            else payload
        if not isinstance(rows, list):
            self._note_mem_export(
                "That file doesn't hold a memory export — "
                "no facts list in it.")
            return
        saved = skipped = replaced = refused = 0
        stopped_private = False
        if len(rows) > 10000:
            skipped += len(rows) - 10000
            rows = rows[:10000]
        seen = set()
        for row in rows:
            if self._mem_private_on():
                stopped_private = True
                skipped += 1
                continue
            if not isinstance(row, dict):
                skipped += 1
                continue
            key = _clean_fact_text(row.get("key"), 500)
            value = _clean_fact_text(row.get("value"), 10000)
            category = _clean_fact_text(
                row.get("category", "general") or "general", 100)
            if key is None or value is None or category is None:
                skipped += 1
                continue
            identity = (category.lower(), key.lower())
            if identity in seen:
                skipped += 1
                continue
            seen.add(identity)
            try:
                _before = _memory_store().get_fact(category, key)
            except Exception:  # noqa: BLE001
                _before = None
            try:
                if _memory_store().save_fact(
                        category, key, value) is True:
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
            note += f" · skipped {skipped} (unreadable or empty)"
        if refused:
            note += f" · refused {refused}"
        if stopped_private:
            note += " · stopped when private mode came on"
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
        already_gone = 0
        seen_ids = set()
        unique_ids = []
        invalid = 0
        for fid in fact_ids or []:
            if isinstance(fid, bool) or not isinstance(fid, int):
                invalid += 1
                continue
            if fid in seen_ids:
                continue
            seen_ids.add(fid)
            unique_ids.append(fid)
        live_rows = None
        try:
            _rows = _memory_store().get_all_facts()
            if isinstance(_rows, (list, tuple)):
                live_rows = [r for r in _rows if isinstance(r, dict)]
        except Exception:  # noqa: BLE001
            live_rows = None
        for fid in unique_ids:
            if live_rows is None:
                failed += 1
                continue
            fact = next(
                (row for row in live_rows if row.get("id") == fid),
                None)
            if fact is None:
                already_gone += 1
                continue
            try:
                ok = _memory_store().delete_fact(fid) is True
            except Exception:  # noqa: BLE001
                ok = False
            if ok:
                gone.append(dict(fact))
            else:
                failed += 1
        self._refresh_memories()
        if gone:
            label = None
            extras = []
            if failed:
                extras.append(
                    f"{failed} could not be forgotten and "
                    f"{'is' if failed == 1 else 'are'} still stored")
            if already_gone:
                extras.append(f"{already_gone} "
                              f"{'was' if already_gone == 1 else 'were'} "
                              "already gone")
            if invalid:
                extras.append(
                    f"{invalid} selection"
                    f"{' was' if invalid == 1 else 's were'} "
                    "not a valid memory")
            if extras:
                label = (
                    f"Forgot {len(gone)} "
                    f"memor{'y' if len(gone) == 1 else 'ies'} — "
                    + "; ".join(extras) + ".")
            self._show_mem_undo(gone, label=label)
        elif invalid and not gone and not failed:
            self._notify(
                "That selection was not a valid memory, so "
                "nothing was forgotten.")
        elif failed:
            self._notify(
                f"{failed} memor{'y' if failed == 1 else 'ies'} "
                "could not be forgotten and "
                f"{'is' if failed == 1 else 'are'} still stored.")
        else:
            self._notify("Those memories were already gone.")

    def _show_mem_undo(self, facts, label=None):
        """The one-tap undo bar: the deleted facts, restorable
        for a few seconds. An explicit label (the rename) names
        the act instead of the fact; in private mode the bar
        never names a fact at all (M-26)."""
        facts = [f for f in (facts or []) if isinstance(f, dict)]
        self._mem_undone_facts = list(facts)
        if not facts:
            self._hide_mem_undo()
            return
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
            undo_label.setText(_flat_label(label, 240))
        elif len(facts) == 1:
            undo_label.setText(
                f"Forgot “{_flat_label(facts[0].get('key', ''))}”.")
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
        label = getattr(self, "_mem_undo_label", None)
        if label is not None:
            label.setText("")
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
        pin_failed = 0
        renamed_kept = 0
        for fact in facts:
            if not isinstance(fact, dict):
                failed += 1
                continue
            category = _clean_fact_text(
                fact.get("category") or "general", 100)
            key = _clean_fact_text(fact.get("key"), 500)
            value = _clean_fact_text(fact.get("value"), 10000)
            if category is None or key is None or value is None:
                failed += 1
                continue
            try:
                _current = _memory_store().get_fact(category, key)
            except Exception:
                _current = None
            if isinstance(_current, dict) and str(
                    _current.get("value") or "") != str(
                    fact.get("value") or "") and not (
                    fact.get("_rename_new_id") is not None
                    and _current.get("id") in (
                        fact.get("id"), fact.get("_rename_new_id"))):
                kept += 1
                continue
            _saved = False
            source = _clean_fact_text(fact.get("source"), 100) \
                or "user"
            try:
                if _memory_store().save_fact(
                        category, key, value,
                        source=source) is True:
                    _saved = True
                    restored += 1
                    if fact.get("user_pinned") is True:
                        try:
                            fresh = _memory_store().get_fact(
                                category, key)
                            fresh_id = fresh.get("id") \
                                if isinstance(fresh, dict) else None
                            pinned = (
                                isinstance(fresh_id, int)
                                and not isinstance(fresh_id, bool)
                                and _memory_store().set_user_pinned(
                                    fresh_id, True) is True)
                        except Exception:
                            pinned = False
                        if not pinned:
                            pin_failed += 1
            except Exception:
                pass
            if not _saved:
                failed += 1
                continue
            new_id = fact.get("_rename_new_id")
            if isinstance(new_id, bool) \
                    or not isinstance(new_id, int):
                new_id = None
            if new_id is not None and new_id != fact.get("id"):
                renamed_row = None
                try:
                    for row in _memory_store().get_all_facts():
                        if isinstance(row, dict) and row.get("id") == new_id:
                            renamed_row = row
                            break
                except Exception:
                    renamed_row = None
                expected = fact.get("_rename_new_value")
                expected_key = fact.get("_rename_new_key")
                expected_cat = fact.get("_rename_new_category")
                if renamed_row is not None and (
                        expected is None
                        or not isinstance(expected_key, str)
                        or str(renamed_row.get("value") or "")
                        != str(expected)
                        or str(renamed_row.get("key") or "").lower()
                        != expected_key.lower()
                        or (isinstance(expected_cat, str)
                            and str(renamed_row.get("category")
                                    or "").lower()
                            != expected_cat.lower())):
                    renamed_kept += 1
                    continue
                if renamed_row is None:
                    continue
                try:
                    removed = _memory_store().delete_fact(
                        new_id) is True
                except Exception:
                    removed = False
                if not removed:
                    leftovers += 1
        self._refresh_memories()
        if restored or kept or failed or pin_failed or renamed_kept:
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
            if pin_failed:
                parts.append(
                    f"The pin on {pin_failed} restored "
                    f"memor{'y' if pin_failed == 1 else 'ies'} "
                    "could not be put back.")
            if renamed_kept:
                parts.append(
                    f"{renamed_kept} renamed "
                    f"cop{'y' if renamed_kept == 1 else 'ies'} "
                    "changed since the rename and "
                    f"{'was' if renamed_kept == 1 else 'were'} "
                    "kept, so both versions are stored.")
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
