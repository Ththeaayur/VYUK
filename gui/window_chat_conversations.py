"""Conversations dialog (chat UI build, 2026-11-16; P3 §5 rebuild).

The conversation list (move 9): one row per day with the first
question that day as its title, newest first. Opening a day
loads that day's window into the transcript with a "Back to
latest" way home — no schema change, no new store table: the
days are derived from the stored log by grouping on the local
calendar date, and the title is the day's first user question
shortened to ~40 chars. A day with no user question (a day of
only VYUK replies, or only system lines) titles itself from its
first line instead, and never shows an empty title.

P3 (§5): the list is a real surface now — search filters the
rows in place, a day renames inline (Rename button, edits the
title in the row), Delete is two-tap, and Pin puts a day first.
Pins and renames live in a JSON sidecar next to the store DB
(conversations_meta.json), keyed by the day's local date — the
store itself is untouched, and no QSettings key is needed (the
spec table has no key for this).
"""

from __future__ import annotations

import datetime
import json
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
)

from voice_assistant.core.gui_facade import memory_store

_HIDDEN = {code: " " for code in
           list(range(0x00, 0x20)) + list(range(0x7F, 0xA0))
           + [0x200B, 0x200C, 0x200D, 0x200E, 0x200F, 0x202A,
              0x202B, 0x202C, 0x202D, 0x202E, 0x2066, 0x2067,
              0x2068, 0x2069, 0xFEFF]}


def _clean_text(value, cap=200):
    if not isinstance(value, str):
        return ""
    text = " ".join(value.translate(_HIDDEN).split())
    text = "".join(
        ch for ch in text if not 0xD800 <= ord(ch) <= 0xDFFF)
    return text[:cap]


def _day_key(entry) -> str | None:
    """The local calendar date (YYYY-MM-DD) of a stored row — the
    stable identity of a conversation day. Duplicates the history
    mixin's conversion: the table's timestamp is SQLite
    CURRENT_TIMESTAMP (UTC), so it is converted to local time
    before the date is taken."""
    if not isinstance(entry, dict):
        return None
    raw = entry.get("timestamp")
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        parsed = datetime.datetime.fromisoformat(raw.strip())
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=datetime.timezone.utc)
        return parsed.astimezone().date().isoformat()
    except (ValueError, OverflowError, OSError):
        return None


def _meta_path() -> Path | None:
    """The conversations meta sidecar — next to the store DB."""
    try:
        db = getattr(memory_store, "db_path", None)
        if not db:
            return None
        return Path(db).with_name("conversations_meta.json")
    except Exception:  # noqa: BLE001 — no sidecar, no meta
        return None


class ConversationsDialog(QDialog):
    """One row per day, newest first, pinned days first.
    ``days`` is a list of dicts with keys ``label`` (e.g.
    "Tue 16 Nov"), ``title`` (the day's first question),
    ``count`` (messages that day), and ``rows`` (the stored rows
    for that day, in time order). ``on_open`` is called with the
    chosen day's rows."""

    def __init__(self, parent, days, on_open):
        super().__init__(parent)
        self.setWindowTitle("Conversations")
        self.setModal(True)
        self._on_open = on_open
        self._meta = self._load_meta()
        self._days = self._prepare_days(list(days or []))
        self._updating = False
        self._delete_armed = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)
        hint = QLabel(
            "Pick a day to read it back. Rename edits the title "
            "in place; Pin puts a day first.")
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        self._hint = hint
        layout.addWidget(hint)

        self._search = QLineEdit()
        self._search.setPlaceholderText("Search conversations…")
        self._search.setClearButtonEnabled(True)
        self._search.setAccessibleName("Search conversations")
        self._search.textChanged.connect(self._apply_search)
        layout.addWidget(self._search)

        self._list = QListWidget()
        self._list.setAccessibleName("Conversations")
        self._list.setObjectName("conversationsList")
        # Double-click opens the day, so it must not also start
        # an edit — edits start only from the Rename button
        # (editItem), which works regardless of the triggers.
        self._list.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers)
        self._list.itemDoubleClicked.connect(self._open_selected)
        self._list.itemChanged.connect(self._on_item_changed)
        self._list.currentRowChanged.connect(self._refresh_buttons)
        layout.addWidget(self._list, 1)

        row = QHBoxLayout()
        self._pin_btn = QPushButton("Pin")
        self._pin_btn.setObjectName("chipBtn")
        self._pin_btn.setAccessibleName("Pin or unpin the day")
        self._pin_btn.clicked.connect(self._toggle_pin_selected)
        row.addWidget(self._pin_btn)
        self._rename_btn = QPushButton("Rename")
        self._rename_btn.setObjectName("chipBtn")
        self._rename_btn.setAccessibleName(
            "Rename the day's title in place")
        self._rename_btn.clicked.connect(self._rename_selected)
        row.addWidget(self._rename_btn)
        self._delete_btn = QPushButton("Delete")
        self._delete_btn.setObjectName("chipBtn")
        self._delete_btn.setAccessibleName("Delete the day")
        self._delete_btn.clicked.connect(self._delete_selected)
        row.addWidget(self._delete_btn)
        row.addStretch()
        close_btn = QPushButton("Close")
        close_btn.setObjectName("chipBtn")
        close_btn.clicked.connect(self.reject)
        row.addWidget(close_btn)
        open_btn = QPushButton("Open")
        open_btn.setObjectName("chipBtn")
        open_btn.setDefault(True)
        open_btn.clicked.connect(self._open_selected)
        row.addWidget(open_btn)
        layout.addLayout(row)

        self._rebuild_list()
        if self._list.count():
            self._list.setCurrentRow(0)
        self.resize(480, 420)

    # -- meta ---------------------------------------------------
    def _load_meta(self):
        """Pins + renames by day key, {} when the sidecar is
        missing or unreadable."""
        path = _meta_path()
        if path is None:
            return {}
        try:
            if path.is_file():
                with open(path, "rb") as handle:
                    blob = handle.read(1024 * 1024 + 1)
                if len(blob) > 1024 * 1024:
                    return {}
                def _no_dupes(pairs):
                    seen = {}
                    for k, v in pairs:
                        if k in seen:
                            raise ValueError("duplicate key")
                        seen[k] = v
                    return seen

                data = json.loads(blob.decode("utf-8"),
                                  object_pairs_hook=_no_dupes)
                if not isinstance(data, dict):
                    return {}
                out = {}
                for key, value in list(data.items())[:5000]:
                    if not isinstance(key, str) or len(key) != 10:
                        continue
                    try:
                        datetime.date.fromisoformat(key)
                    except ValueError:
                        continue
                    if not isinstance(value, dict):
                        continue
                    out[key] = {
                        "pinned": value.get("pinned") is True,
                        "title": _clean_text(value.get("title")),
                    }
                return out
        except Exception:
            pass
        return {}

    def _save_meta(self):
        path = _meta_path()
        if path is None:
            return
        try:
            if path.exists():
                try:
                    with open(path, "rb") as handle:
                        blob = handle.read(1024 * 1024 + 1)
                    usable = len(blob) <= 1024 * 1024 and isinstance(
                        json.loads(blob.decode("utf-8")), dict)
                except Exception:
                    usable = False
                if not usable:
                    import os as _os
                    stamp = datetime.datetime.now().strftime(
                        "%Y%m%d-%H%M%S")
                    target = path.with_name(
                        f"{path.name}.corrupt-{stamp}")
                    n = 2
                    while target.exists():
                        target = path.with_name(
                            f"{path.name}.corrupt-{stamp}-{n}")
                        n += 1
                    _os.replace(path, target)
            from voice_assistant.core.gui_facade import store_base

            clean = {}
            meta = self._meta if isinstance(self._meta, dict) else {}
            for key, value in list(meta.items())[:5000]:
                if not isinstance(key, str) or len(key) != 10 \
                        or not isinstance(value, dict):
                    continue
                try:
                    datetime.date.fromisoformat(key)
                except ValueError:
                    continue
                title = _clean_text(value.get("title"))
                pinned = value.get("pinned") is True
                if pinned or title:
                    clean[key] = {"pinned": pinned, "title": title}
            self._meta = clean
            store_base.atomic_write(
                path,
                json.dumps(clean, indent=2, sort_keys=True))
        except Exception:  # noqa: BLE001 — meta loss is not fatal
            pass

    def _is_pinned(self, day):
        if not isinstance(day, dict):
            return False
        key = day.get("_key") or ""
        meta = self._meta if isinstance(self._meta, dict) else {}
        entry = meta.get(key)
        return isinstance(entry, dict) \
            and entry.get("pinned") is True

    def _effective_title(self, day):
        """The custom title when one was saved, else the day's
        first question."""
        if not isinstance(day, dict):
            return ""
        key = day.get("_key") or ""
        meta = self._meta if isinstance(self._meta, dict) else {}
        entry = meta.get(key)
        custom = _clean_text(
            entry.get("title")) if isinstance(entry, dict) else ""
        if custom:
            return custom
        return _clean_text(day.get("title"))

    # -- days ---------------------------------------------------
    def _prepare_days(self, days):
        """Attach each day's stable key (local date of its first
        row) and sort pinned-first, newest first within each
        group. The input already arrives newest-first; the
        original position is kept as the tiebreak, so unpinning
        a day returns it to its recency place instead of leaving
        it stranded at the top (a stable sort alone would keep
        the pinned order)."""
        prepared = []
        if not isinstance(days, (list, tuple)):
            days = []
        for order, day in enumerate(days[:5000]):
            if not isinstance(day, dict):
                continue
            day = dict(day)
            rows = day.get("rows")
            day["rows"] = [row for row in rows
                           if isinstance(row, dict)] \
                if isinstance(rows, (list, tuple)) else []
            key = None
            for row in day["rows"]:
                key = _day_key(row)
                if key:
                    break
            day["_key"] = key
            day["_order"] = order
            prepared.append(day)
        return sorted(prepared, key=self._sort_key)

    def _sort_key(self, day):
        """Pinned first, then the input's newest-first order."""
        return (0 if self._is_pinned(day) else 1,
                day.get("_order", 0))

    def _row_text(self, day):
        title = self._effective_title(day)
        if len(title) > 60:
            title = title[:57] + "…"
        label = _clean_text(day.get("label"), 80)
        text = f"{label} — {title}" if title else label
        if self._is_pinned(day):
            text = "[Pinned] " + text
        return text

    def _rebuild_list(self, select_key=None):
        """Rebuild the rows from self._days, keeping the
        selection on the same day when it is still there.
        ``select_key`` overrides the captured selection — the
        caller passes it when it re-sorted first (the list
        items' stored indexes refer to the pre-sort order, so
        capturing the selection after a sort would pick the
        wrong day)."""
        if select_key is None:
            current = self._selected_day()
            if current is not None:
                select_key = current.get("_key")
        self._updating = True
        try:
            self._list.clear()
            for idx, day in enumerate(self._days):
                item = QListWidgetItem(self._row_text(day))
                if day.get("_key"):
                    item.setFlags(
                        item.flags() | Qt.ItemFlag.ItemIsEditable)
                count = day.get("count")
                if isinstance(count, bool) \
                        or not isinstance(count, int) or count < 0:
                    count = len(day.get("rows") or [])
                count = min(count, 999999)
                item.setToolTip(
                    f"{count} message{'s' if count != 1 else ''} "
                    f"on {_clean_text(day.get('label'), 80)}")
                item.setData(Qt.ItemDataRole.UserRole, idx)
                self._list.addItem(item)
        finally:
            self._updating = False
        if select_key is not None:
            for i, day in enumerate(self._days):
                if day.get("_key") == select_key:
                    self._list.setCurrentRow(i)
                    break
        self._apply_search()
        self._refresh_buttons()

    def _resort(self):
        """Re-sort pinned-first and rebuild, keeping the
        selection on the same day — captured BEFORE the sort,
        for the reason _rebuild_list documents."""
        current = self._selected_day()
        key = current.get("_key") if current is not None else None
        self._days = sorted(self._days, key=self._sort_key)
        self._rebuild_list(select_key=key)

    # -- selection ----------------------------------------------
    def _selected_day(self):
        idx = self._list.currentRow()
        if idx < 0:
            return None
        item = self._list.item(idx)
        if item is None:
            return None
        data = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(data, bool) or not isinstance(data, int) \
                or not 0 <= data < len(self._days):
            return None
        return self._days[data]

    def _refresh_buttons(self):
        """Pin/Rename/Delete follow the selection; changing the
        selection disarms a pending delete."""
        day = self._selected_day()
        has_key = day is not None and bool(day.get("_key"))
        self._pin_btn.setEnabled(has_key)
        self._pin_btn.setText(
            "Unpin" if (day is not None and self._is_pinned(day))
            else "Pin")
        self._rename_btn.setEnabled(has_key)
        self._delete_btn.setEnabled(day is not None)
        if self._delete_armed:
            self._disarm_delete()

    # -- search -------------------------------------------------
    def _apply_search(self):
        """Filter the rows in place (hidden, not removed) —
        the match is against the day label + its title."""
        query = _clean_text(self._search.text(), 200).lower()
        for i in range(self._list.count()):
            item = self._list.item(i)
            if not query:
                item.setHidden(False)
                continue
            data = item.data(Qt.ItemDataRole.UserRole)
            if isinstance(data, bool) \
                    or not isinstance(data, int) \
                    or not 0 <= data < len(self._days):
                item.setHidden(True)
                continue
            day = self._days[data]
            hay = (f"{_clean_text(day.get('label'), 80)} "
                   f"{self._effective_title(day)}").lower()
            item.setHidden(query not in hay)

    # -- rename ---------------------------------------------------
    def _rename_selected(self):
        """Start the inline edit on the selected row's title."""
        item = self._list.currentItem()
        if item is not None:
            self._list.editItem(item)

    def _parse_renamed(self, day, text):
        """The edited row text back to a bare title: strip the
        "[Pinned] " prefix and the "Label — " prefix when the
        user left them in place."""
        title = _clean_text(text)
        if title.startswith("[Pinned] "):
            title = title[len("[Pinned] "):]
        label = _clean_text(
            day.get("label"), 80) if isinstance(day, dict) else ""
        if label and title.startswith(label + " — "):
            title = title[len(label) + 3:]
        return _clean_text(title)

    def _on_item_changed(self, item):
        """An inline edit finished: save the new title (empty
        clears the custom title back to the first question) and
        re-render the row in its canonical form. Programmatic
        setText calls are guarded by _updating."""
        if self._updating:
            return
        idx = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(idx, bool) or not isinstance(idx, int) \
                or not 0 <= idx < len(self._days):
            return
        day = self._days[idx]
        key = day.get("_key")
        if not key:
            return
        new_title = self._parse_renamed(day, item.text())
        entry = self._meta.setdefault(key, {})
        if new_title:
            entry["title"] = new_title
        else:
            entry.pop("title", None)
            if not entry:
                self._meta.pop(key, None)
        self._save_meta()
        self._rebuild_list()

    # -- pin ----------------------------------------------------
    def _toggle_pin_selected(self):
        day = self._selected_day()
        if day is None or not day.get("_key"):
            return
        key = day["_key"]
        entry = self._meta.setdefault(key, {})
        entry["pinned"] = entry.get("pinned") is not True
        if not entry["pinned"] and not entry.get("title"):
            self._meta.pop(key, None)
        self._save_meta()
        self._resort()

    # -- delete ---------------------------------------------------
    def _delete_selected(self):
        """Two-tap delete (the offline-pack pattern): the first
        tap arms, a second within ~4 s deletes the day's stored
        rows and drops the day (and its meta). No modal dialog —
        the dialog itself is the confirmation surface."""
        day = self._selected_day()
        if day is None:
            return
        if self._delete_armed is not True:
            self._delete_armed = True
            self._delete_btn.setText("Click again to delete")
            QTimer.singleShot(4000, self._disarm_delete)
            return
        self._delete_armed = False
        self._delete_btn.setText("Delete")
        rows = day.get("rows")
        rows = rows if isinstance(rows, (list, tuple)) else []
        ids = []
        for r in rows:
            if not isinstance(r, dict):
                continue
            rid = r.get("id")
            if isinstance(rid, int) and not isinstance(rid, bool) \
                    and rid > 0 and rid not in ids:
                ids.append(rid)
        if rows and not ids:
            self._delete_btn.setText(
                "Delete failed - try again")
            return
        if ids:
            try:
                # The store has no dedicated clear for a day;
                # the deletion goes through the store's own
                # connection helper — the same one every store
                # write uses — rather than a second sqlite
                # connection from the GUI.
                placeholders = ",".join("?" * len(ids))
                memory_store._execute(
                    "DELETE FROM conversation_logs "
                    f"WHERE id IN ({placeholders})",
                    tuple(ids))
            except Exception:  # noqa: BLE001 — keep the row, say so
                self._delete_btn.setText(
                    "Delete failed - try again")
                return
        key = day.get("_key")
        if key:
            self._meta.pop(key, None)
            self._save_meta()
        self._days = [d for d in self._days if d is not day]
        self._rebuild_list()

    def _disarm_delete(self):
        self._delete_armed = False
        if hasattr(self, "_delete_btn"):
            self._delete_btn.setText("Delete")

    # -- open ---------------------------------------------------
    def _open_selected(self, *_args):
        day = self._selected_day()
        if day is None:
            return
        rows = day.get("rows")
        rows = list(rows) if isinstance(rows, (list, tuple)) else []
        if self._on_open is None:
            self.accept()
            return
        try:
            self._on_open(rows)
        except Exception:
            hint = getattr(self, "_hint", None)
            if hint is not None:
                hint.setText(
                    "That day could not be opened - "
                    "try again.")
            return
        self.accept()
