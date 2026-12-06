"""Wave 10 (v5.65) Leaf 2 — PF-6 changelog presentation.

Renders the pending changelog entries from ``core/changelog.py``.

P4: the widget is now a real card surface — the one Card with a
"What's new" hero title, one nested card per entry (version as
the card title, the entry text as its body), and the shared
EmptyState ("You're up to date") when there is nothing pending.
It is still not mounted in a live window: Settings → Advanced
"What's new" renders the same entries as text through
``format_entries`` (gui/window_settings_advcards.py, outside the
P4 file scope), and the widget itself waits for a mount point —
but it is a real surface now, not a staged bare list.

Qt degradation: when PySide6 is unavailable (e.g. system-python
tests), this module still imports cleanly, ``QT_AVAILABLE`` is
False, ``ChangelogWidget`` is None, and the pure helpers
(``format_entries`` / ``pending_text``) still work. It never fails
on import for want of Qt.
"""

from __future__ import annotations

try:
    from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

    QT_AVAILABLE = True
except Exception:  # noqa: BLE001 — Qt absent is a supported state
    QT_AVAILABLE = False
    QLabel = QVBoxLayout = QWidget = None  # type: ignore[assignment]

try:
    from ..core.gui_facade import changelog as _changelog
except Exception:  # noqa: BLE001 — direct-module import fallback
    _changelog = None  # type: ignore[assignment]


def format_entries(entries) -> str:
    """Plain-text rendering of pending entries, one per line."""
    lines = []
    for entry in entries or []:
        version = entry.get("version", "?") if isinstance(entry, dict) else "?"
        text = entry.get("text", "") if isinstance(entry, dict) else str(entry)
        lines.append(f"What's new in {version}: {text}")
    return "\n\n".join(lines)


def pending_text(last_seen_version) -> str:
    """Text of exactly the entries newer than ``last_seen_version``."""
    if _changelog is None:
        return ""
    return format_entries(_changelog.pending_entries(last_seen_version))


if QT_AVAILABLE:
    from .design_system.cards import Card
    from .design_system.empty import EmptyState
    from .style import TEXT
    from .style_tokens import TYPE_BODY

    class ChangelogWidget(Card):
        """Read-only "What's new" card: one nested card per pending
        entry, or the shared EmptyState when up to date.

        Construct with the pending entries (list of {"version","text"}
        dicts, as returned by ``changelog.pending_entries``).
        The widget never marks anything seen — the coordinator does
        that explicitly after the user has had a chance to read.
        ``heading_label`` is the card's title label and
        ``body_label`` the text of the first entry (kept so the old
        two-label callers still read something true); prefer
        ``entries`` / ``entry_cards`` for the real content.
        """

        def __init__(self, entries=None, parent=None):
            super().__init__(parent, title="What's new")
            self.entries = list(entries or [])
            # The Card header is the hero title; keep the old
            # attribute name pointing at it.
            self.heading_label = self._title_label
            self.entry_cards: list = []
            self.body_label = QLabel("")
            self.body_label.setWordWrap(True)
            # P4 (ledger): the entry bodies share one sheet on
            # this widget (descendant selector) — no per-entry
            # sheet call. The body_label keeps no sheet:
            # it is a compat attribute, not a displayed widget.
            # Appended to the Card sheet, never replacing it.
            self.setStyleSheet(self.styleSheet() +
                "QLabel#changelogBody { color: %s; font-size: %spx; }"
                % (TEXT, TYPE_BODY))
            self._empty = EmptyState(
                headline="You're up to date",
                sentence="Nothing new since you last checked.",
                icon="check")
            # The entries live in their own container below the
            # Card header — _rebuild clears ONLY this layout, so
            # the "What's new" title is never touched.
            self._body = QWidget()
            self._body_layout = QVBoxLayout(self._body)
            self._body_layout.setContentsMargins(0, 0, 0, 0)
            self.content_layout().addWidget(self._body)
            self._rebuild()

        def _rebuild(self):
            layout = self._body_layout
            while layout.count():
                item = layout.takeAt(0)
                widget = item.widget()
                if widget is not None:
                    widget.setParent(None)
            self.entry_cards = []
            if not self.entries:
                layout.addWidget(self._empty)
                self.body_label.setText(
                    "You're up to date — nothing new to show.")
                return
            self._empty.setParent(None)
            for entry in self.entries:
                version = entry.get("version", "?") \
                    if isinstance(entry, dict) else "?"
                text = entry.get("text", "") \
                    if isinstance(entry, dict) else str(entry)
                card = Card(parent=self, title=f"What's new in {version}",
                            level=0)
                body = QLabel(text)
                body.setObjectName("changelogBody")
                body.setWordWrap(True)
                card.content_layout().addWidget(body)
                layout.addWidget(card)
                self.entry_cards.append(card)
            first = self.entries[0]
            self.body_label.setText(
                first.get("text", "") if isinstance(first, dict)
                else str(first))

        def refresh(self, entries=None):
            """Replace the shown entries (still no side effects)."""
            if entries is not None:
                self.entries = list(entries)
            self._rebuild()
else:
    ChangelogWidget = None  # type: ignore[assignment]
