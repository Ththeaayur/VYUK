"""EmptyState — the one empty state (master plan §4.4, P4).

Replaces the four empty-state languages on one Memory page and
the old shared EmptyState (three bare labels + optional button,
no art, no headline, no sizing). Structure, vertical and centred,
max width 360px: art (a 64px Phosphor duotone icon at 24px in
TEXT_FAINT) -> headline (16px Sora 600) -> one sentence (13px
Sora, TEXT_MUTED, max 2 lines) -> one primary CTA (filled accent)
+ optional secondary text-button. Spacing: 24px art->headline,
8px headline->sentence, 24px sentence->CTA.

Copy rule: the sentence names what is missing and what to do
next, never "Nothing here" and never a bare "—". Seeded example
data is labelled EXAMPLE and disappears when real data arrives.

Backwards compatibility: the old constructor
``EmptyState(sentence=..., suggested_task=..., action_label=...,
example=...)`` still works — ``sentence`` becomes the headline
and ``suggested_task`` the sentence when no explicit ``headline``
is given. ``set_sentence`` / ``sentence_text`` / ``has_action`` /
``example_shown`` / ``action_requested`` are kept.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..icons import make_icon
from ..style import ACCENT, BG, TEXT, TEXT_FAINT, TEXT_MUTED
from .palette import luminance
from ..style_tokens import (
    SPACING_SM,
    SPACING_XL,
    TYPE_BODY,
    TYPE_SECTION,
    WHITE,
)

_ICON_NAMES = ("spark", "search", "calendar", "note", "database",
               "globe", "microphone", "shapes", "cloud", "bell",
               "check", "envelope", "clock", "house", "pulse")


class EmptyState(QWidget):
    """An honest empty state: art + headline + one line + one CTA."""

    action_requested = Signal()
    secondary_requested = Signal()

    def __init__(self, parent=None, sentence="", suggested_task="",
                 action_label="", example=False, headline=None,
                 icon="spark", secondary_label=""):
        super().__init__(parent)
        # Old callers pass the message as `sentence`; new callers
        # pass headline + sentence. Never show the same text twice.
        if headline is None:
            headline, sentence = sentence, suggested_task
        self._headline_text = headline or ""
        self._sentence_text = sentence or ""
        self._icon_name = icon
        self._apply_empty_style()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, SPACING_XL, 0, SPACING_XL)
        layout.setSpacing(0)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self._art = QLabel()
        self._art.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.set_icon(icon)
        layout.addWidget(self._art)
        layout.addSpacing(SPACING_XL)

        self._headline = QLabel(self._headline_text)
        self._headline.setObjectName("emptyHeadline")
        font = self._headline.font()
        font.setPointSizeF(TYPE_SECTION)
        font.setWeight(QFont.Weight.DemiBold)
        self._headline.setFont(font)
        self._headline.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._headline.setWordWrap(True)
        # Run #29 render-found: a centred label in a QVBoxLayout
        # gets only its sizeHint width, so the headline wrapped
        # ("No home hub connected" / "yet.") and the sentence was
        # squeezed to ~176 px and clipped its last line — the hub
        # card showed only "A hub is a Home Assistant instance on
        # your network." and lost "Set one up to see your rooms
        # and devices." Expanding lets both take the state's full
        # 360 px, so the headline fits on one line and the whole
        # sentence shows.
        self._headline.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        layout.addWidget(self._headline)
        layout.addSpacing(SPACING_SM)

        self._sentence = QLabel(self._sentence_text)
        self._sentence.setObjectName("emptySentence")
        font = self._sentence.font()
        font.setPointSizeF(TYPE_BODY)
        self._sentence.setFont(font)
        self._sentence.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._sentence.setWordWrap(True)
        self._sentence.setMaximumWidth(360)
        self._sentence.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        # No alignment here: adding the label with AlignCenter
        # pins it to its sizeHint width (~176 px) and clips the
        # text. The label's own text alignment is already
        # AlignCenter, so the words stay centred while the label
        # takes the full width.
        layout.addWidget(self._sentence)
        layout.addSpacing(SPACING_XL)

        self._tag = QLabel("EXAMPLE")
        self._tag.setObjectName("emptyTag")
        font = self._tag.font()
        font.setPointSizeF(10.5)
        font.setWeight(QFont.Weight.DemiBold)
        self._tag.setFont(font)
        self._tag.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._tag.setVisible(bool(example))
        layout.addWidget(self._tag)

        self._button = None
        if action_label:
            self._button = QPushButton(action_label)
            self._button.setObjectName("emptyAction")
            self._button.clicked.connect(self.action_requested.emit)
            layout.addWidget(self._button,
                             alignment=Qt.AlignmentFlag.AlignCenter)
        self._secondary = None
        if secondary_label:
            self._secondary = QPushButton(secondary_label)
            self._secondary.setObjectName("emptySecondary")
            self._secondary.clicked.connect(
                self.secondary_requested.emit)
            layout.addWidget(self._secondary,
                             alignment=Qt.AlignmentFlag.AlignCenter)
        self.setMaximumWidth(360)

    def _apply_empty_style(self, resolved=None) -> None:
        resolved = resolved or {}
        text = resolved.get("text", TEXT)
        muted = resolved.get("text_muted", TEXT_MUTED)
        faint = resolved.get("text_faint", TEXT_FAINT)
        accent = resolved.get("accent", ACCENT)
        bg = resolved.get("bg", BG)
        ink = WHITE if luminance(bg) > 0.5 else BG
        self.setStyleSheet(
            "QLabel#emptyHeadline { color: %s; }"
            "QLabel#emptySentence { color: %s; }"
            "QLabel#emptyTag { color: %s; }"
            "QPushButton#emptyAction { background-color: %s; color: %s;"
            " border-radius: 8px; padding: 8px 16px; font-weight: 600; }"
            "QPushButton#emptySecondary { background: transparent;"
            " border: none; color: %s; padding: 8px 16px; }"
            % (text, muted, faint, accent, ink, accent))

    def set_theme(self, resolved: dict) -> None:
        try:
            self._apply_empty_style(resolved)
            faint = (resolved or {}).get("text_faint", TEXT_FAINT)
            stem = self._icon_name if self._icon_name in _ICON_NAMES else "spark"
            pixmap = make_icon(stem, color=faint, size=24).pixmap(64, 64)
            self._art.setPixmap(pixmap)
        except Exception:
            pass

    def set_icon(self, name: str) -> None:
        """Swap the art icon (a bundled Phosphor stem, §3.5)."""
        self._icon_name = name
        stem = name if name in _ICON_NAMES else "spark"
        try:
            pixmap = make_icon(stem, color=TEXT_FAINT,
                               size=24).pixmap(64, 64)
        except Exception:  # noqa: BLE001 — art never breaks the state
            pixmap = None
        if pixmap is not None:
            self._art.setPixmap(pixmap)
            # The art label must never be shorter than its pixmap:
            # a squeezed parent used to clip the star's bottom
            # point, leaving it looking half-drawn. Pin the label
            # to the pixmap size so the whole star always shows.
            self._art.setMinimumSize(pixmap.size())
            self._art.setSizePolicy(
                QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._art.setVisible(pixmap is not None)

    def set_headline(self, text: str) -> None:
        """Replace the headline."""
        self._headline_text = text or ""
        self._headline.setText(self._headline_text)

    def set_sentence(self, text: str) -> None:
        """Replace the sentence (the catalogue's no-match state
        reuses one EmptyState across searches)."""
        self._sentence_text = text or ""
        self._sentence.setText(self._sentence_text)

    @property
    def headline_text(self):
        """The empty-state headline."""
        return self._headline_text

    @property
    def sentence_text(self):
        """The empty-state sentence."""
        return self._sentence_text

    @property
    def example_shown(self):
        """True when the EXAMPLE tag is set to show (parent need not be shown)."""
        return not self._tag.isHidden()

    @property
    def has_action(self):
        """True when a safe action button exists."""
        return self._button is not None
