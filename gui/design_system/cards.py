"""Card — the one card component (master plan §4.3, P4).

One card, built once: a ``HudPanel`` (level 1 resting card) with a
header row (title 16px Sora 600 + optional one-word state in its
role colour + optional trailing action), a body, and an optional
right-aligned action row. Hero numbers live in ``HeroCard``
(display type, Orbitron 28px). ``LegendBar`` is the one legend/key
for the graph surfaces (§7 A16i): colour dot + label per entry.
``Chip`` is a real pill (background + radius), not bare text.

All colours come from the P1 tokens — this file holds no colour
literals (the design-system guard scans it with an empty
allowlist). Spacing is the §3.4 grid (16px card padding, 8/12px
gaps); radii are the §3.3 scale.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QWidget,
)

from ..style import (
    ACCENT,
    AMBER,
    BG,
    DANGER,
    DISPLAY_FONT_STACK,
    first_font_family,
    OK,
    TEXT,
    TEXT_MUTED,
)
from ..style_tokens import (
    RADIUS_SM,
    SPACING_MD,
    SPACING_SM,
    TYPE_BODY,
    TYPE_DISPLAY,
    TYPE_SECTION,
    WHITE,
)
from .flowlayout import FlowLayout
from .palette import darken, luminance, with_alpha
from .panels import HudPanel

_STATE_COLOURS = {
    "neutral": TEXT_MUTED,
    "info": ACCENT,
    "success": OK,
    "warning": AMBER,
    "danger": DANGER,
}


def format_usd(amount) -> str:
    """Real currency formatting: 2 decimals, never a 4-decimal dump.

    ``$0.00`` for zero/unknown — the ledger's ``$0.0000`` text dumps
    are presentation, not data, and stay in the pure renderers.
    """
    try:
        value = float(amount or 0.0)
    except (TypeError, ValueError):
        return "$0.00"
    return f"${value:,.2f}"


class Chip(QLabel):
    """A real pill chip: tinted background + pill radius (§4.3/§5.5).

    The catalogue's chips used to be bare text with no pill; the
    delegate paints the same shape (see skills_catalog_widget).
    """

    def __init__(self, text: str, color: str = ACCENT, parent=None):
        super().__init__(text, parent)
        self._color = color
        self.setFixedHeight(20)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        font = self.font()
        font.setPointSizeF(11)
        font.setWeight(QFont.Weight.DemiBold)
        self.setFont(font)
        self._apply_chip_style()

    def _apply_chip_style(self) -> None:
        """The one place the pill's sheet lives (ledger)."""
        self.setStyleSheet(
            "background-color: %s; color: %s; border-radius: 10px;"
            " padding: 0px 10px;" % (with_alpha(self._color, 36),
                                     self._color))

    def set_chip_color(self, color: str) -> None:
        """Recolour the pill (role colour changes only)."""
        self._color = color
        self._apply_chip_style()


class LegendBar(QWidget):
    """The one legend/key for a graph (§7 A16i): dot + label per entry.

    ``items`` is a list of ``(label, colour)`` pairs. Semantic
    colours only — red never appears here for a neutral category
    (the palette the caller passes decides that; see
    skills_galaxy_data.GROUP_PALETTE).
    """

    def __init__(self, items=None, parent=None):
        super().__init__(parent)
        self._layout = FlowLayout(spacing=SPACING_MD)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self.setLayout(self._layout)
        self._items: list = []
        self._label_widgets: list = []
        self._theme: dict | None = None
        self._apply_legend_style()
        self.set_items(items or [])

    def _apply_legend_style(self) -> None:
        """The one place the legend's sheet lives (ledger): the
        label ink follows the theme text and the floating plate
        follows the theme bg at 175 alpha. The colour dots keep
        their own per-dot sheet (one call site, in set_items)."""
        text = (self._theme or {}).get("text", TEXT)
        bg = (self._theme or {}).get("bg", BG)
        self.setStyleSheet(
            "QLabel { color: %s; }"
            "background-color: %s; border-radius: %spx;"
            % (text, with_alpha(bg, 175), RADIUS_SM))

    def set_theme(self, resolved: dict) -> None:
        """Recolour the legend from a resolved theme (P4): the
        label ink follows ``text`` and the floating plate follows
        ``bg`` at 175 alpha, so the key never floats as a dark
        rectangle over a Light graph. The colour dots are data
        (group/category identity) and do not change."""
        try:
            self._theme = dict(resolved or {})
        except Exception:  # noqa: BLE001 - theme never breaks paint
            self._theme = None
        self._apply_legend_style()

    def set_items(self, items) -> None:
        """Replace the legend entries (same widget, new data)."""
        while self._layout.count():
            item = self._layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._items = list(items or [])
        self._label_widgets = []
        for label, color in self._items:
            entry = QWidget(self)
            row = QHBoxLayout(entry)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(4)
            dot = QLabel(entry)
            dot.setFixedSize(12, 12)
            dot.setStyleSheet(
                "background-color: %s; border-radius: 6px;" % color)
            row.addWidget(dot)
            text = QLabel(str(label), entry)
            font = text.font()
            font.setPointSizeF(TYPE_BODY)
            text.setFont(font)
            row.addWidget(text)
            self._label_widgets.append(text)
            self._layout.addWidget(entry)
        if self._theme is not None:
            self.set_theme(self._theme)

    def items(self):
        """The entries currently shown, as (label, colour) pairs."""
        return list(self._items)


class Card(HudPanel):
    """The one card (§4.3): header + body + optional action row.

    Header: title (16px Sora 600, TYPE_SECTION) + optional state
    word (13px, role colour — one word, no background) + optional
    trailing action. Body is ``content_layout()`` (HudPanel's
    layout, 16px padding, 8/12px gaps). A card never reserves
    blank space; a card with no data shows an EmptyState inside
    it, a failed card an ErrorState, a loading card skeleton bars.
    """

    def __init__(self, parent=None, title: str | None = None,
                 eyebrow: str | None = None, state_word: str | None = None,
                 state_severity: str = "neutral", edge: str = "line",
                 level: int = 1):
        super().__init__(parent, eyebrow=eyebrow, edge=edge, level=level)
        self._header_row = None
        self._title_label = None
        self._state_label = None
        self._action_row = None
        self._apply_card_style()
        if title is not None or state_word is not None:
            header = QHBoxLayout()
            header.setContentsMargins(0, 0, 0, 0)
            header.setSpacing(SPACING_SM)
            if title is not None:
                self._title_label = QLabel(title)
                self._title_label.setObjectName("cardTitle")
                font = self._title_label.font()
                font.setPointSizeF(TYPE_SECTION)
                font.setWeight(QFont.Weight.DemiBold)
                self._title_label.setFont(font)
                header.addWidget(self._title_label)
            if state_word is not None:
                self._state_label = QLabel(state_word)
                font = self._state_label.font()
                font.setPointSizeF(TYPE_BODY)
                self._state_label.setFont(font)
                self.set_state(state_word, state_severity)
                header.addWidget(self._state_label)
            header.addStretch(1)
            self._header_row = header
            self.content_layout().addLayout(header)

    def _apply_card_style(self, resolved=None) -> None:
        resolved = resolved or {}
        text = resolved.get("text", TEXT)
        muted = resolved.get("text_muted", TEXT_MUTED)
        accent = resolved.get("accent", ACCENT)
        bg = resolved.get("bg", BG)
        light = luminance(bg) > 0.5
        ok = darken(OK, 0.55) if light else OK
        amber = darken(AMBER, 0.55) if light else AMBER
        danger = darken(DANGER, 0.45) if light else DANGER
        ink = WHITE if light else BG
        self.setStyleSheet(
            "QLabel#cardTitle { color: %s; }"
            "QLabel#cardState[severity='neutral'] { color: %s; }"
            "QLabel#cardState[severity='info'] { color: %s; }"
            "QLabel#cardState[severity='success'] { color: %s; }"
            "QLabel#cardState[severity='warning'] { color: %s; }"
            "QLabel#cardState[severity='danger'] { color: %s; }"
            "QPushButton#cardPrimaryBtn { background-color: %s;"
            " color: %s; border-radius: 8px; padding: 8px 16px;"
            " font-weight: 600; }"
            "QLabel#heroValue { color: %s; }"
            "QLabel#heroSub { color: %s; }"
            "QLabel#heroNumber { color: %s; }"
            "QLabel#cardBody { color: %s; }"
            % (text, muted, accent, ok, amber, danger,
               accent, ink, text, muted, text, text))

    def set_theme(self, resolved: dict) -> None:
        super().set_theme(resolved)
        try:
            self._apply_card_style(resolved)
        except Exception:
            pass

    def set_title(self, title: str) -> None:
        """Replace the card title (creates the header if needed)."""
        if self._title_label is None:
            header = QHBoxLayout()
            header.setContentsMargins(0, 0, 0, 0)
            header.setSpacing(SPACING_SM)
            self._title_label = QLabel(title)
            self._title_label.setObjectName("cardTitle")
            font = self._title_label.font()
            font.setPointSizeF(TYPE_SECTION)
            font.setWeight(QFont.Weight.DemiBold)
            self._title_label.setFont(font)
            header.addWidget(self._title_label)
            header.addStretch(1)
            self._header_row = header
            self.content_layout().insertLayout(0, header)
        else:
            self._title_label.setText(title)

    def set_state(self, word: str, severity: str = "neutral") -> None:
        """One state word in its role colour (no background).

        The colour comes from the card sheet's severity selector
        (see __init__) — changing the property re-polishes the
        label so the sheet re-evaluates.
        """
        if self._state_label is None:
            self._state_label = QLabel(word)
            font = self._state_label.font()
            font.setPointSizeF(TYPE_BODY)
            self._state_label.setFont(font)
            self._state_label.setObjectName("cardState")
            if self._header_row is not None:
                self._header_row.insertWidget(1, self._state_label)
            else:
                self.content_layout().addWidget(self._state_label)
        self._state_label.setText(word)
        self._state_label.setProperty(
            "severity", severity if severity in _STATE_COLOURS
            else "neutral")
        self._state_label.style().unpolish(self._state_label)
        self._state_label.style().polish(self._state_label)

    def add_trailing(self, widget: QWidget) -> None:
        """A trailing action (16px icon button) at the header's end."""
        if self._header_row is None:
            self.set_title("")
        self._header_row.addWidget(widget)

    def action_row(self) -> QHBoxLayout:
        """The right-aligned action row (primary + secondary, 8px)."""
        if self._action_row is None:
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(SPACING_SM)
            row.addStretch(1)
            self._action_row = row
            self.content_layout().addLayout(row)
        return self._action_row

    def add_action(self, label: str, slot=None,
                   primary: bool = False) -> QPushButton:
        """Add a button to the action row; returns it."""
        button = QPushButton(label)
        if primary:
            button.setObjectName("cardPrimaryBtn")
        if slot is not None:
            button.clicked.connect(slot)
        self.action_row().addWidget(button)
        return button


class HeroCard(Card):
    """A dashboard hero: one big number/status + a label + a sub-line.

    The value is display type (Orbitron 28px, TYPE_DISPLAY); the
    label is a section heading; the sub-line is muted body text.
    Every dashboard opens with one of these (§5.5).
    """

    def __init__(self, parent=None, value: str = "", label: str = "",
                 sub: str = "", state_word: str | None = None,
                 state_severity: str = "neutral", edge: str = "line"):
        super().__init__(parent, title=label or None,
                         state_word=state_word,
                         state_severity=state_severity, edge=edge,
                         level=1)
        self._value_label = QLabel(value)
        self._value_label.setObjectName("heroValue")
        font = QFont(first_font_family(DISPLAY_FONT_STACK))
        font.setPointSizeF(TYPE_DISPLAY)
        font.setWeight(QFont.Weight.DemiBold)
        self._value_label.setFont(font)
        self._value_label.setWordWrap(True)
        self.content_layout().addWidget(self._value_label)
        self._sub_label = QLabel(sub)
        self._sub_label.setObjectName("heroSub")
        font = self._sub_label.font()
        font.setPointSizeF(TYPE_BODY)
        self._sub_label.setFont(font)
        self._sub_label.setWordWrap(True)
        self.content_layout().addWidget(self._sub_label)

    def set_value(self, value: str) -> None:
        """Replace the hero number/status."""
        self._value_label.setText(value)

    def set_sub(self, sub: str) -> None:
        """Replace the hero sub-line."""
        self._sub_label.setText(sub)

    @property
    def value_text(self) -> str:
        """The hero number/status currently shown."""
        return self._value_label.text()
