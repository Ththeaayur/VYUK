"""ErrorState — the one error state (master plan §4.5, P4).

Replaces errors as coloured sentences and UI copy that names a
missing library ("No data — pyqtgraph unavailable, fallback
idle"). Structure: severity icon (24px Phosphor, role colour:
DANGER error / AMBER warning) -> headline (16px Sora 600, never
log-speak — "VYUK couldn't reach Google Calendar", never "FAULT"
or a library name) -> one sentence in plain words -> ONE fix
action (primary button: "Try again" / "Reconnect" / "Check
settings") + secondary "Details" toggle revealing the technical
text in mono 11.5px, collapsed by default (the HudDialog
``add_details`` pattern).

Inline variant (in a card / bubble / list): smaller icon,
headline 13px Sora 600, sentence 13px muted, fix action as a
text-button, padding 16px, L1 fill + 1px danger border — the
border is the caller's Card edge; this widget paints no fill of
its own. Full-page variant: centred, 96px icon area, headline
20px Orbitron.

No error ever ships without the fix action in place.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..icons import make_icon
from ..style import (
    ACCENT,
    AMBER,
    BG,
    DANGER,
    DISPLAY_FONT_STACK,
    first_font_family,
    MONO_FONT_STACK,
    TEXT,
    TEXT_MUTED,
)
from .palette import ink_on, luminance, readable_on
from ..style_tokens import (
    SPACING_MD,
    SPACING_SM,
    TYPE_BODY,
    TYPE_CAPTION,
    TYPE_SECTION,
    TYPE_TITLE,
    WHITE,
)


class ErrorState(QWidget):
    """Icon + headline + plain-words sentence + one fix action."""

    fix_requested = Signal()

    def __init__(self, parent=None, headline: str = "Something went wrong",
                 sentence: str = "", fix_label: str = "Try again",
                 details: str = "", severity: str = "error",
                 inline: bool = False):
        super().__init__(parent)
        self._severity = "warning" if severity == "warning" else "error"
        color = AMBER if self._severity == "warning" else DANGER
        icon_name = "cloud-lightning" if self._severity == "warning" else "x"
        icon_px = 32 if inline else 48
        self._apply_error_style()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(SPACING_SM)
        if not inline:
            layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self._icon = QLabel()
        self._icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        try:
            self._icon.setPixmap(
                make_icon(icon_name, color=color,
                          size=24).pixmap(icon_px, icon_px))
        except Exception:  # noqa: BLE001 — icon never breaks the state
            self._icon.setVisible(False)
        layout.addWidget(self._icon)

        self._headline = QLabel(headline)
        self._headline.setObjectName("errorHeadline")
        font = self._headline.font()
        if inline:
            font.setPointSizeF(TYPE_BODY)
            font.setWeight(QFont.Weight.DemiBold)
        elif severity == "error" and not inline:
            font = QFont(first_font_family(DISPLAY_FONT_STACK))
            font.setPointSizeF(TYPE_TITLE)
            font.setWeight(QFont.Weight.DemiBold)
        else:
            font.setPointSizeF(TYPE_SECTION)
            font.setWeight(QFont.Weight.DemiBold)
        self._headline.setFont(font)
        self._headline.setWordWrap(True)
        if not inline:
            self._headline.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._headline)

        self._sentence = QLabel(sentence)
        self._sentence.setObjectName("errorSentence")
        font = self._sentence.font()
        font.setPointSizeF(TYPE_BODY)
        self._sentence.setFont(font)
        self._sentence.setWordWrap(True)
        if not inline:
            self._sentence.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._sentence)
        self._sentence.setVisible(bool(sentence))

        self._fix = QPushButton(fix_label)
        self._fix.setObjectName("errorFix")
        self._fix.clicked.connect(self.fix_requested.emit)
        layout.addWidget(
            self._fix,
            alignment=(Qt.AlignmentFlag.AlignLeft if inline
                       else Qt.AlignmentFlag.AlignCenter))

        self._details_label = QLabel(details)
        self._details_label.setObjectName("errorDetails")
        font = QFont(first_font_family(MONO_FONT_STACK))
        font.setPointSizeF(TYPE_CAPTION)
        self._details_label.setFont(font)
        self._details_label.setWordWrap(True)
        self._details_label.setVisible(False)
        self._details_toggle = QPushButton("Details")
        self._details_toggle.setObjectName("errorDetailsToggle")
        self._details_toggle.setCheckable(True)
        self._details_toggle.toggled.connect(
            self._details_label.setVisible)
        if details:
            layout.addWidget(
                self._details_toggle,
                alignment=(Qt.AlignmentFlag.AlignLeft if inline
                           else Qt.AlignmentFlag.AlignCenter))
            layout.addWidget(self._details_label)
        layout.addSpacing(SPACING_MD if not inline else 0)

    def _apply_error_style(self, resolved=None) -> None:
        resolved = resolved or {}
        text = resolved.get("text", TEXT)
        muted = resolved.get("text_muted", TEXT_MUTED)
        accent = resolved.get("accent", ACCENT)
        bg = resolved.get("bg", BG)
        ink = ink_on(accent, BG, WHITE)
        accent_text = readable_on(accent, bg)
        self.setStyleSheet(
            "QLabel#errorHeadline { color: %s; }"
            "QLabel#errorSentence { color: %s; }"
            "QLabel#errorDetails { color: %s; }"
            "QPushButton#errorFix { background-color: %s; color: %s;"
            " border-radius: 8px; padding: 8px 16px; font-weight: 600; }"
            "QPushButton#errorDetailsToggle { background: transparent;"
            " border: none; color: %s; padding: 4px 0px; }"
            "ErrorState[inline='true'] QPushButton#errorFix {"
            " background: transparent; border: none; color: %s;"
            " padding: 4px 0px; font-weight: 600; text-align: left; }"
            % (text, muted, muted, accent, ink, muted, accent_text))

    def set_theme(self, resolved: dict) -> None:
        try:
            self._apply_error_style(resolved)
        except Exception:
            pass

    def set_headline(self, text: str) -> None:
        """Replace the headline."""
        self._headline.setText(text or "")

    def set_sentence(self, text: str) -> None:
        """Replace the plain-words sentence."""
        self._sentence.setText(text or "")
        self._sentence.setVisible(bool(text))

    @property
    def headline_text(self) -> str:
        """The headline currently shown."""
        return self._headline.text()

    @property
    def has_fix_action(self) -> bool:
        """True — an ErrorState always carries its fix action."""
        return self._fix is not None
