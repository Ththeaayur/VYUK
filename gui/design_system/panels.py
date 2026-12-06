"""HudPanel — the shared resting surface (guide §8).

A chamfered panel with a 1 px role line, bright corner ticks at the
top-left and bottom-right, and a faint top wash. It replaces the
rounded glass cards: callers put content in content_layout() exactly
as they did with a plain frame, and the frame is painted here instead
of by a stylesheet gradient. The edge colour is a role line by
default; set_edge("danger") or set_edge("amber") re-roles it. All
colours arrive as runtime token values — this file holds no literals.
"""

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import QFrame, QLabel, QVBoxLayout

from ..style import (
    ACCENT,
    AMBER,
    DANGER,
    DISPLAY_FONT_STACK,
    first_font_family,
    LINE_STRONG,
    LINE_SUBTLE,
    SURFACE_L0,
    SURFACE_L1,
    SURFACE_L2,
)
from ..style_tokens import BG
from .motion import CHAMFER_PX, TICK_PX
from .palette import lighten, luminance, qcolor, with_alpha

# Painted elevation (§3.1/§3.7): level -> (fill, top-wash lighten,
# glow?). L0 window, L1 resting card, L2 floating. The wash is
# the fill lightened 12% (L1) / 18% (L2) fading over the top 28px;
# L2 adds a 1px top edge and a painted outer glow (accent 12%
# alpha, 24px spread) drawn ONCE into a cached pixmap per
# (width, height, level, accent) and blitted on repaint — never
# a per-frame radial gradient, never a per-widget
# QGraphicsDropShadowEffect.
_LEVELS = {
    0: (SURFACE_L0, 0.0, False),
    1: (SURFACE_L1, 0.12, False),
    2: (SURFACE_L2, 0.18, True),
}
_GLOW_SPREAD_PX = 24
_GLOW_ALPHA = 31  # accent at ~12% (31/255)

_EDGES = {
    "line": LINE_STRONG,
    "subtle": LINE_SUBTLE,
    "amber": AMBER,
    "danger": DANGER,
    "accent": ACCENT,
}


def chamfered_path(rect, cut):
    """A rectangle with all four corners cut by ``cut`` pixels."""
    x, y, w, h = rect.x(), rect.y(), rect.width(), rect.height()
    # A cut larger than half the panel's width/height (tiny
    # panels) self-intersects the path — clamp it.
    cut = max(0, min(cut, min(w, h) / 2))
    path = QPainterPath()
    path.moveTo(x + cut, y)
    path.lineTo(x + w - cut, y)
    path.lineTo(x + w, y + cut)
    path.lineTo(x + w, y + h - cut)
    path.lineTo(x + w - cut, y + h)
    path.lineTo(x + cut, y + h)
    path.lineTo(x, y + h - cut)
    path.lineTo(x, y + cut)
    path.closeSubpath()
    return path


def pill_path(rect):
    """A stadium (fully rounded) path for a pill-shaped panel."""
    radius = min(rect.width(), rect.height()) // 2
    path = QPainterPath()
    path.addRoundedRect(rect, radius, radius)
    return path


class HudPanel(QFrame):
    """A resting surface with a chamfered role-line frame.

    Drop-in for a plain frame: content goes in content_layout().
    ``level`` is the painted elevation (§3.1): 0 = window, 1 =
    resting card (default), 2 = floating (dialogs, popovers,
    hover-raised cards). The fill follows the level; an explicit
    ``fill`` still wins for one-off surfaces, but new code must
    use ``level``.

    Glass is RETIRED (P1, §3.1): the ``glass`` argument is
    accepted and ignored (callers outside P1 scope still pass
    it); the panel always paints its opaque level fill. The
    blurred-tile path (``set_glass_tile``) is deleted — a panel
    on a backdrop page is an opaque L1 panel now, never a
    translucent tile. ``pill=True`` makes the panel a stadium
    shape (the composer and search pills).
    """

    def __init__(self, parent=None, eyebrow=None, fill=None, edge="line",
                 glass=False, pill=False, level=1):
        super().__init__(parent)
        self.setFrameStyle(QFrame.NoFrame)
        if level not in _LEVELS:
            raise ValueError(
                f"level must be 0, 1 or 2, got {level!r}")
        self.level = level
        self._level_fill, self._level_wash, self._level_glow = \
            _LEVELS[level]
        self._fill = fill or self._level_fill
        self._edge_kind = edge
        self._edge = _EDGES.get(edge, LINE_STRONG)
        # LEGACY: glass accepted, ignored (see class docstring).
        self.glass = False
        self.pill = bool(pill)
        self._glow_cache = None  # (w, h, accent) -> QPixmap
        self._glow_key = None
        # The faint top wash's colour. On dark it is the fill
        # lightened; on Light the theme's highlight token (H-28).
        self._wash_top = lighten(self._fill, self._level_wash)
        # Stage 0 features batch 5 (Light theme, render-found):
        # the corner ticks paint the house ACCENT and the eyebrow
        # the house TEXT_FAINT — both need the theme when the
        # fill follows it (see set_theme).
        self._tick = ACCENT
        self._eyebrow_label = None
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(16, 16, 16, 16)
        self._layout.setSpacing(6)
        if eyebrow:
            label = QLabel(eyebrow)
            label.setObjectName("hudEyebrow")
            font = QFont(first_font_family(DISPLAY_FONT_STACK), 11)
            font.setLetterSpacing(QFont.PercentageSpacing, 120)
            label.setFont(font)
            self._layout.addWidget(label)
            self._eyebrow_label = label

    def set_level(self, level: int) -> None:
        """Re-level the panel (0 window / 1 resting / 2 floating)."""
        if level not in _LEVELS:
            raise ValueError(
                f"level must be 0, 1 or 2, got {level!r}")
        self.level = level
        self._level_fill, self._level_wash, self._level_glow = \
            _LEVELS[level]
        self._fill = self._level_fill
        self._wash_top = lighten(self._fill, self._level_wash)
        self._glow_cache = None
        self.update()

    def set_theme(self, resolved: dict) -> None:
        """Recolour the panel from a resolved theme (batch 5).

        Accepts a ``_resolve_theme`` dict (which now carries
        ``surface_l1``/``surface_l2``) or a ``gui.theme.Theme``.
        The fill follows the panel's level (L1 resting, L2
        floating, L0 window) — never the old single surface_2
        for every level. The corner ticks follow the theme
        accent, the eyebrow the theme text_faint (via the
        #hudEyebrow QSS rule — the panel sets no stylesheet).
        The edge is NOT re-resolved here: the line / subtle
        edges are the house cyan hairline, the same language
        the window sheet's borders use on every theme, and the
        amber / danger edges are semantic role colours shared
        across themes. Called from the window's appearance
        pass (it walks every HudPanel); under Cyan the values
        are the house tokens, so nothing changes.

        The top wash (H-28): on Light (bg luminance above one
        half) it is the theme's ``highlight`` token; on dark it
        stays the fill lightened by the level's wash (12% L1,
        18% L2).
        """
        def _get(key, default):
            if isinstance(resolved, dict):
                return resolved.get(key, default)
            return getattr(resolved, key, default)

        try:
            level_key = {0: "surface_l0", 1: "surface_l1",
                         2: "surface_l2"}[self.level]
            # Legacy dicts without the v2 keys fall back to the
            # old single surface (surface_2) — the migration
            # shim, not a second source of truth.
            self._fill = _get(level_key, _get(
                "surface_2", self._level_fill))
            self._tick = _get("accent", ACCENT)
            # An accent edge follows the theme accent too.
            if getattr(self, "_edge_kind", None) == "accent":
                self._edge = self._tick
            bg = _get("bg", None)
            if bg is not None and luminance(bg) > 0.5:
                self._wash_top = _get(
                    "highlight", lighten(self._fill, self._level_wash))
            else:
                self._wash_top = lighten(self._fill, self._level_wash)
            self._glow_cache = None
        except Exception:  # noqa: BLE001 — theme never breaks paint
            pass
        self.update()

    def set_glass_tile(self, tile):
        """DELETED in P1 (glass retired, §3.1): kept as a no-op
        so callers outside P1 scope that still call it do not
        crash. The tile is ignored; the panel paints opaque."""
        return None

    def set_glass_enabled(self, enabled):
        """DELETED in P1 (glass retired): no-op, kept for callers."""
        return None

    def set_profile(self, profile_name):
        """Degrade by profile: Minimal used to turn glass off;
        with glass retired this is a no-op, kept for callers."""
        return None

    def content_layout(self):
        """The layout callers add content to."""
        return self._layout

    def set_edge(self, kind):
        """Re-role the frame line: line, subtle, amber, danger or
        accent (the accent edge follows the theme accent — it is
        re-resolved by set_theme, so a profile/theme change keeps
        the live rail host on the theme accent)."""
        self._edge_kind = kind
        if kind == "accent":
            self._edge = getattr(self, "_tick", ACCENT)
        else:
            self._edge = _EDGES.get(kind, LINE_STRONG)
        self.update()

    def _glow_pixmap(self, width: int, height: int):
        """The L2 outer glow, painted once per (size, accent) and
        cached (§3.7). Radial gradient, accent 12% alpha at the
        frame falling to 0 at +24px. Subsequent paints blit the
        pixmap; the cache is invalidated only on resize / theme
        change (set_theme clears it), never per frame."""
        from PySide6.QtGui import QPixmap, QRadialGradient

        key = (width, height, self._tick)
        if self._glow_cache is not None and self._glow_key == key:
            return self._glow_cache
        spread = _GLOW_SPREAD_PX
        pix = QPixmap(width + spread * 2, height + spread * 2)
        pix.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pix)
        painter.setRenderHint(QPainter.Antialiasing)
        grad = QRadialGradient(
            pix.width() / 2.0, pix.height() / 2.0,
            max(pix.width(), pix.height()) / 2.0)
        accent = qcolor(self._tick)
        accent.setAlpha(_GLOW_ALPHA)
        grad.setColorAt(0.0, accent)
        grad.setColorAt(1.0, Qt.GlobalColor.transparent)
        painter.fillRect(pix.rect(), grad)
        painter.end()
        self._glow_cache = pix
        self._glow_key = key
        return pix

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        rect = self.rect().adjusted(1, 1, -1, -1)
        path = (pill_path(rect) if self.pill
                else chamfered_path(rect, CHAMFER_PX))
        if self._level_glow:
            # Painted outer glow: one blit of the cached pixmap.
            glow = self._glow_pixmap(rect.width(), rect.height())
            painter.drawPixmap(
                rect.x() - _GLOW_SPREAD_PX, rect.y() - _GLOW_SPREAD_PX,
                glow)
        painter.fillPath(path, QBrush(qcolor(self._fill)))
        # Faint top wash: the wash colour at the top edge,
        # fading back to the fill over the top strip.
        wash = QLinearGradient(0, rect.top(), 0, rect.top() + 28)
        wash.setColorAt(0.0, qcolor(self._wash_top))
        wash.setColorAt(1.0, qcolor(self._fill))
        painter.save()
        painter.setClipPath(path)
        painter.fillRect(rect.x(), rect.top(), rect.width(), 28, wash)
        painter.restore()
        if self.level == 2:
            # L2's 1px top edge (white 88 alpha) — the floating
            # surface's extra highlight, over the wash.
            painter.setPen(QPen(QColor(255, 255, 255, 88), 1))
            painter.drawLine(rect.x() + CHAMFER_PX, rect.top(),
                             rect.x() + rect.width() - CHAMFER_PX,
                             rect.top())
        painter.setPen(QPen(qcolor(self._edge), 1))
        painter.drawPath(path)
        # Bright corner ticks, top-left and bottom-right.
        # Batch 5: the tick colour follows the theme (set_theme);
        # under Cyan it is the house ACCENT, so nothing changes.
        tick_pen = QPen(qcolor(getattr(self, "_tick", ACCENT)), 2)
        painter.setPen(tick_pen)
        x, y, w, h = rect.x(), rect.y(), rect.width(), rect.height()
        painter.drawPolyline(
            [QPoint(x, y + TICK_PX), QPoint(x, y), QPoint(x + TICK_PX, y)]
        )
        painter.drawPolyline(
            [
                QPoint(x + w - TICK_PX, y + h),
                QPoint(x + w, y + h),
                QPoint(x + w, y + h - TICK_PX),
            ]
        )
        painter.end()
