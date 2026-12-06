"""P2 — the orb mark: the brand lockup as a static orb disc.

One mark, two sizes (30 px sidebar, 20 px titlebar), replacing the
typed ``QLabel("V")`` in both places (plan §5.1 — "one mark, three
sizes": orb mark in chrome, orb in chat as assistant avatar,
mini-orb in header).

A *mark*, not a live orb: no timers, no animation, no state. It
paints a radial-gradient disc from the ONE orb triple source
(``gui/orb_palette.orb_triple``, P1 §3.8 — the orb follows the
theme, teal as the Cyan triple, so the default look is unchanged)
and re-resolves the theme on every paint from the nearest ancestor
window's ``_resolved_theme``. A stylesheet re-application repaints
every widget, so the mark follows a theme change with no refresh
hook anywhere. ``set_theme(resolved)`` is an explicit override for
call sites that already hold the resolved theme.

Note: the ``QLabel#brandMark`` rule in ``gui/style_sheet.py``
(solid accent "V") was dead — it styled a QLabel that no longer
exists (this mark is a QWidget, so the QLabel selector never
matched it). Deleted in the P9 sweep (2026-12-06).
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPainter, QRadialGradient
from PySide6.QtWidgets import QWidget

try:  # The ONE orb triple source (P1, §3.8).
    from .orb_palette import orb_triple as _orb_triple
except Exception:  # noqa: BLE001 — palette copy, kept in sync
    _orb_triple = None


def _fallback_triple() -> tuple[str, str, str]:
    """House accent triple, used only if orb_palette is unimportable."""
    from .style_tokens import ACCENT, ACCENT_2

    return (ACCENT, ACCENT, ACCENT_2)


class OrbMark(QWidget):
    """A static orb disc of a fixed size, for the brand lockup."""

    def __init__(self, size: int = 30, parent=None):
        super().__init__(parent)
        self.setObjectName("brandMark")
        self.setFixedSize(size, size)
        self.setAccessibleName("VYUK")
        self._theme = None

    def set_theme(self, resolved: dict | None) -> None:
        """Explicit resolved-theme override (None clears it)."""
        self._theme = dict(resolved) if resolved else None
        self.update()

    def _resolved_theme(self):
        """Nearest ancestor window's resolved theme, if any."""
        if self._theme is not None:
            return self._theme
        widget = self.parent()
        while widget is not None:
            resolved = getattr(widget, "_resolved_theme", None)
            if isinstance(resolved, dict) and resolved:
                return resolved
            widget = widget.parent()
        return None

    def paintEvent(self, event):  # noqa: N802 (Qt naming)
        try:
            triple = (_orb_triple(self._resolved_theme())
                      if _orb_triple is not None
                      else _fallback_triple())
        except Exception:  # noqa: BLE001 — a mark never breaks chrome
            triple = _fallback_triple()
        highlight, mid, edge = triple
        size = min(self.width(), self.height())
        radius = size / 2.0 - 1.0
        cx, cy = self.width() / 2.0, self.height() / 2.0
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        gradient = QRadialGradient(cx - radius * 0.3, cy - radius * 0.35,
                                   radius * 1.15)
        gradient.setColorAt(0.0, QColor(highlight))
        gradient.setColorAt(0.55, QColor(mid))
        gradient.setColorAt(1.0, QColor(edge))
        painter.setBrush(gradient)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(int(cx - radius), int(cy - radius),
                            int(radius * 2), int(radius * 2))
        # Thin rim in the edge colour, so the disc reads on any surface.
        rim = QColor(edge)
        rim.setAlpha(110)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(rim)
        painter.drawEllipse(int(cx - radius), int(cy - radius),
                            int(radius * 2), int(radius * 2))
        painter.end()
