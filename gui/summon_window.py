"""Wave 9 (v5.64) — floating summon window (PJ-27 choreography).

A summon surface is NOT an acting surface. This module lists tools,
recent items and screens and shows them near the cursor; it never
executes anything itself and it is never wired to an executor here.
Any dispatch that a caller builds on top of :func:`dispatch_allowed`
must still pass the failsafe gate (``core/failsafe.py`` — a tripped
watchdog refuses control until a human re-arms it) before any tool
runs. The gate lives in the caller, not in this window: this window
only reports whether dispatch would be allowed and emits a
``dispatch_requested`` signal for the caller to gate and execute.

PJ-27 choreography (pure, Qt-free, fully unit-tested):

* the window appears on the cursor's monitor, not the primary one;
* its rectangle is clamped to that monitor's *work area* (the screen
  minus taskbar/dock), never to the full screen rectangle;
* geometry is re-validated on EVERY summon — a monitor unplugged,
  a resolution change, or a moved taskbar between summons must not
  leave the window stranded off-screen. ``summon_geometry`` takes
  the current screen list as an argument for exactly this reason;
  nothing is cached across summons.

Screens are plain dicts (``{"geometry": (x, y, w, h),
"work_area": (x, y, w, h)}``) so the choreography is testable
without Qt; the Qt window class converts real ``QScreen`` objects
into that shape at summon time.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

MODULE_VERSION = "5.64.0"

# Summon window size. Small enough to fit a laptop work area; the
# clamp below, not this size, is what guarantees on-screen placement.
SUMMON_WIDTH = 360
SUMMON_HEIGHT = 420
# Gap between the cursor and the window edge, in pixels.
CURSOR_GAP = 16
# Recent items kept, most-recent first; older ones drop off.
MAX_RECENTS = 20


# ---------------------------------------------------------------------------
# Model (Qt-free)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class SummonItem:
    """One row in the summon list.

    ``kind`` is one of ``"tool"``, ``"recent"`` or ``"screen"``.
    ``action_id`` is an opaque identifier for the caller; this module
    never resolves it to a tool call.
    """

    kind: str
    title: str
    subtitle: str = ""
    action_id: str = ""


@dataclass
class SummonModel:
    """Tools + recent items + screens, most-recent first for recents."""

    tools: list[SummonItem] = field(default_factory=list)
    recents: list[SummonItem] = field(default_factory=list)
    screens: list[SummonItem] = field(default_factory=list)

    def all_items(self) -> list[SummonItem]:
        return list(self.tools) + list(self.recents) + list(self.screens)

    def filter(self, query: str) -> list[SummonItem]:
        """Case-insensitive substring filter over title and subtitle."""
        q = (query or "").strip().lower()
        if not q:
            return self.all_items()
        return [i for i in self.all_items()
                if q in i.title.lower() or q in i.subtitle.lower()]

    def push_recent(self, item: SummonItem) -> None:
        """Record a recent item at the front, de-duplicated by title."""
        if item is None:
            return
        self.recents = [r for r in self.recents if r.title != item.title]
        self.recents.insert(0, item)
        # Capped: the list used to grow for the whole session.
        del self.recents[MAX_RECENTS:]


# ---------------------------------------------------------------------------
# PJ-27 geometry (Qt-free)
# ---------------------------------------------------------------------------

Rect = tuple[int, int, int, int]  # (x, y, width, height)


def _valid_rect(rect) -> Rect | None:
    try:
        values = tuple(rect)
    except TypeError:
        return None
    if len(values) != 4:
        return None
    out = []
    for value in values:
        if isinstance(value, bool):
            return None
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError):
            return None
        if not math.isfinite(number) or not number.is_integer():
            return None
        out.append(int(number))
    if out[2] <= 0 or out[3] <= 0:
        return None
    return tuple(out)


def _valid_screens(screens: list[dict]) -> list[dict]:
    out = []
    for screen in screens or []:
        if not isinstance(screen, dict):
            continue
        geometry = _valid_rect(screen.get("geometry"))
        work_area = _valid_rect(screen.get("work_area"))
        if geometry is None or work_area is None:
            continue
        item = dict(screen)
        item["geometry"] = geometry
        item["work_area"] = work_area
        out.append(item)
    return out


def _contains(rect: Rect, px: int, py: int) -> bool:
    x, y, w, h = rect
    return x <= px < x + w and y <= py < y + h


def choose_monitor_for_cursor(cursor: tuple[int, int],
                              screens: list[dict]) -> dict | None:
    """Return the screen dict containing the cursor, else the first.

    Returns ``None`` when ``screens`` is empty (no monitor known —
    the caller must then refuse to summon rather than guess).
    """
    screens = _valid_screens(screens)
    if not screens:
        return None
    try:
        px, py = cursor
        if isinstance(px, bool) or isinstance(py, bool):
            raise ValueError("bool is not a coordinate")
        px, py = float(px), float(py)
        if not (math.isfinite(px) and math.isfinite(py)):
            raise ValueError("cursor is not finite")
        px, py = int(px), int(py)
    except (TypeError, ValueError, OverflowError):
        return screens[0]
    for screen in screens:
        if _contains(screen["geometry"], px, py):
            return screen
    return screens[0]


def clamp_rect_to_work_area(rect: Rect, work_area: Rect) -> Rect:
    """Clamp a rectangle fully inside a work area.

    If the rectangle is larger than the work area in a dimension, it
    is pinned to the work-area origin in that dimension (it cannot
    fit, but its top-left stays reachable) rather than pushed
    negative.
    """
    x, y, w, h = rect
    wx, wy, ww, wh = work_area
    if w >= ww:
        x = wx
    else:
        x = min(max(x, wx), wx + ww - w)
    if h >= wh:
        y = wy
    else:
        y = min(max(y, wy), wy + wh - h)
    return (x, y, w, h)


def summon_geometry(cursor: tuple[int, int],
                    screens: list[dict],
                    width: int = SUMMON_WIDTH,
                    height: int = SUMMON_HEIGHT) -> dict:
    """Compute where the summon window goes for one summon.

    Re-validated per summon from the *current* screen list. The
    window prefers below-right of the cursor; the clamp then pulls
    it inside the cursor monitor's work area. Returns a dict with
    ``rect`` and the chosen screen's ``work_area``; ``rect`` is
    ``None`` when no screen is known.
    """
    if (isinstance(width, bool) or isinstance(height, bool)
            or not isinstance(width, int)
            or not isinstance(height, int)
            or width <= 0 or height <= 0):
        return {"rect": None, "work_area": None,
                "reason": "invalid-size"}
    screen = choose_monitor_for_cursor(cursor, screens)
    if screen is None:
        return {"rect": None, "work_area": None,
                "reason": "no-screens-known"}
    work_area = screen["work_area"]
    try:
        cx, cy = cursor
        if isinstance(cx, bool) or isinstance(cy, bool):
            raise ValueError("bool is not a coordinate")
        cx, cy = float(cx), float(cy)
        if not (math.isfinite(cx) and math.isfinite(cy)):
            raise ValueError("cursor is not finite")
        cx, cy = int(cx), int(cy)
    except (TypeError, ValueError, OverflowError):
        cx = work_area[0] + work_area[2] // 2
        cy = work_area[1] + work_area[3] // 2
    rect = (cx + CURSOR_GAP, cy + CURSOR_GAP, width, height)
    rect = clamp_rect_to_work_area(rect, work_area)
    return {"rect": rect, "work_area": work_area, "reason": "ok"}


def screens_from_qt(app_screens: list) -> list[dict]:
    """Convert QScreen objects to the plain-dict shape above."""
    out = []
    for screen in app_screens:
        g = screen.geometry()
        w = screen.availableGeometry()
        out.append({
            "geometry": (g.x(), g.y(), g.width(), g.height()),
            "work_area": (w.x(), w.y(), w.width(), w.height()),
        })
    return out


# ---------------------------------------------------------------------------
# Failsafe gate (the acting-surface boundary)
# ---------------------------------------------------------------------------

def dispatch_allowed(failsafe_tripped: bool) -> dict:
    """Whether a dispatch request may proceed.

    ``failsafe_tripped=True`` refuses outright. This module never
    calls an executor; a caller must check this (or, preferably,
    ``core.failsafe.tripped()`` live) and only then execute.
    """
    if failsafe_tripped:
        return {"allowed": False,
                "reason": "failsafe-tripped: control refused until "
                          "a human re-arms it"}
    return {"allowed": True, "reason": "ok"}


# ---------------------------------------------------------------------------
# Qt window (only defined when Qt is importable)
# ---------------------------------------------------------------------------

try:
    from PySide6.QtCore import QEvent, QSize, Qt, Signal
    from PySide6.QtGui import QColor, QKeySequence, QShortcut
    from PySide6.QtWidgets import (QHBoxLayout, QLabel, QLineEdit,
                                   QListWidget, QListWidgetItem,
                                   QVBoxLayout, QWidget)

    from .icons import make_icon
    from .orb_mark import OrbMark
    from .style import (ACCENT, LINE_STRONG, LINE_SUBTLE, SURFACE_L1,
                        SURFACE_L2, TEXT, TEXT_MUTED)
    _QT_AVAILABLE = True
except Exception:  # pragma: no cover - Qt absent
    _QT_AVAILABLE = False


# Section headers and their kind icons (§5.7): recents first, then
# tools, then screens — the same order with a query as without one.
_SUMMON_SECTIONS = (
    ("recent", "RECENT", "clock"),
    ("tool", "TOOLS", "shapes"),
    ("screen", "SCREENS", "monitor"),
)


def _hex_rgba(hex_color: str, alpha: float) -> str:
    """``#RRGGBB`` + alpha → ``rgba(r, g, b, a)`` for QSS."""
    try:
        colour = QColor(hex_color)
        return ("rgba(%d, %d, %d, %s)"
                % (colour.red(), colour.green(), colour.blue(), alpha))
    except Exception:  # noqa: BLE001 — a bad colour never breaks chrome
        return _hex_rgba(ACCENT, alpha)  # ACCENT is a valid hex


if _QT_AVAILABLE:
    class SummonWindow(QWidget):
        """Frameless floating summon window.

        ``dispatch_requested`` carries a :class:`SummonItem`; the
        owner must gate it through :func:`dispatch_allowed` /
        ``core.failsafe`` before executing anything. ``rejected``
        fires when a dispatch was asked for while tripped.

        P2 (§5.7): the surface is styled — L2 floating chrome
        with the orb mark left of the input, one pill input with
        a visible hint, results as icon + title + one-line
        description grouped under RECENT / TOOLS / SCREENS
        section headers, and a keyboard hint footer. Geometry,
        the model, and the failsafe gate are untouched.
        """

        dispatch_requested = Signal(object)
        rejected = Signal(object, str)

        def __init__(self, model: SummonModel | None = None,
                     parent=None):
            super().__init__(parent)
            self.model = model or SummonModel()
            self.failsafe_tripped = False
            self.setWindowFlags(Qt.WindowType.Tool
                                | Qt.WindowType.FramelessWindowHint
                                | Qt.WindowType.WindowStaysOnTopHint)
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
            self.setObjectName("summonWindow")
            self.setFixedSize(SUMMON_WIDTH, SUMMON_HEIGHT)
            layout = QVBoxLayout(self)
            layout.setContentsMargins(12, 12, 12, 8)
            layout.setSpacing(8)
            search_row = QHBoxLayout()
            search_row.setContentsMargins(0, 0, 0, 0)
            search_row.setSpacing(8)
            search_row.addWidget(OrbMark(24))
            self.search = QLineEdit(self)
            self.search.setObjectName("summonSearch")
            self.search.setAccessibleName("Ask VYUK")
            self.search.setFixedHeight(36)
            self.search.setPlaceholderText(
                "Ask VYUK…  ↑↓ to choose · Enter to ask · Esc to close")
            self.search.textChanged.connect(self._refresh)
            self.search.installEventFilter(self)
            search_row.addWidget(self.search, stretch=1)
            layout.addLayout(search_row)
            self.list_widget = QListWidget(self)
            self.list_widget.setAccessibleName("Matching commands")
            self.list_widget.setObjectName("summonList")
            self.list_widget.setFrameShape(QListWidget.Shape.NoFrame)
            self.list_widget.setSpacing(2)
            self.list_widget.itemActivated.connect(self._on_activated)
            layout.addWidget(self.list_widget, stretch=1)
            hint = QLabel("↑↓ to choose · Enter to ask · Esc to close")
            hint.setObjectName("summonHint")
            layout.addWidget(hint)
            self._apply_theme()
            self._refresh("")
            # UI P6: Ctrl+K works here too — one palette
            # everywhere. The summon hides and the main
            # window's palette opens; the summon's own
            # surface (P2-styled) is untouched.
            try:
                self._palette_shortcut = QShortcut(
                    QKeySequence("Ctrl+K"), self)
                self._palette_shortcut.activated.connect(
                    self._open_command_palette)
            except Exception:  # noqa: BLE001 — shortcut is a nicety
                self._palette_shortcut = None

        def _open_command_palette(self):
            """UI P6: open the main window's command palette from
            the summon window (Ctrl+K everywhere). The summon
            hides first so the palette is the one surface on
            screen. A parent that cannot open a palette just
            leaves the summon where it is."""
            try:
                parent = self.parent()
                show = getattr(parent, "_show_command_palette", None)
                if not callable(show):
                    return
                self.hide()
                show()
            except Exception:  # noqa: BLE001 — shortcut never breaks
                pass

        def _resolved_theme(self) -> dict:
            """Nearest ancestor window's resolved theme, if any."""
            widget = self.parent()
            while widget is not None:
                resolved = getattr(widget, "_resolved_theme", None)
                if isinstance(resolved, dict) and resolved:
                    return resolved
                widget = widget.parent()
            return {}

        def _apply_theme(self) -> None:
            """Style the window from the resolved theme (P1 tokens
            as the fallback when the window is standalone)."""
            th = self._resolved_theme()
            surface_l2 = th.get("surface_l2", SURFACE_L2)
            surface_l1 = th.get("surface_l1", SURFACE_L1)
            text = th.get("text", TEXT)
            muted = th.get("text_muted", TEXT_MUTED)
            accent = th.get("accent", ACCENT)
            line_strong = th.get("line_strong", LINE_STRONG)
            line_subtle = th.get("line_subtle", LINE_SUBTLE)
            self.setStyleSheet(
                "QWidget#summonWindow { background: %s;"
                " border: 1px solid %s; border-radius: 16px; }"
                " QLineEdit#summonSearch { background: %s; color: %s;"
                " border: 1px solid %s; border-radius: 18px;"
                " padding: 0 12px; font-size: 13px; }"
                " QListWidget#summonList { background: transparent;"
                " border: none; outline: none; }"
                " QListWidget#summonList::item { border-radius: 8px;"
                " padding: 2px 8px; color: %s; }"
                " QListWidget#summonList::item:selected {"
                " background: %s; color: %s; }"
                " QLabel#summonHint { color: %s; font-size: 11px; }"
                % (surface_l2, line_strong, surface_l1, text,
                   line_subtle, text, _hex_rgba(accent, 0.14), text,
                   muted))

        def _refresh(self, query: str) -> None:
            self.list_widget.clear()
            matches = self.model.filter(query)
            for kind, header, icon_name in _SUMMON_SECTIONS:
                group = [i for i in matches if i.kind == kind]
                if not group:
                    continue
                head = QListWidgetItem(header)
                head.setFlags(Qt.ItemFlag.NoItemFlags)
                head.setSizeHint(QSize(0, 22))
                try:
                    head.setForeground(QColor(
                        self._resolved_theme().get(
                            "text_muted", TEXT_MUTED)))
                except Exception:  # noqa: BLE001 — header still renders
                    pass
                self.list_widget.addItem(head)
                for item in group:
                    row = QListWidgetItem(
                        f"{item.title}\n{item.subtitle}"
                        if item.subtitle else item.title)
                    row.setData(Qt.ItemDataRole.UserRole, item)
                    row.setSizeHint(QSize(0, 44))
                    try:
                        row.setIcon(make_icon(
                            icon_name,
                            self._resolved_theme().get(
                                "text_muted", TEXT_MUTED), 16))
                    except Exception:  # noqa: BLE001 - text still works
                        pass
                    self.list_widget.addItem(row)
            if not matches:
                empty = QListWidgetItem(
                    "No matches — try another word.")
                empty.setFlags(Qt.ItemFlag.NoItemFlags)
                self.list_widget.addItem(empty)
            if self.list_widget.count():
                first = self.list_widget.item(0)
                self.list_widget.setCurrentRow(
                    1 if first is not None and not first.flags()
                    and self.list_widget.count() > 1 else 0)

        def _on_activated(self, row) -> None:
            item = row.data(Qt.ItemDataRole.UserRole)
            if item is None:  # section headers carry no item
                return
            self.request_dispatch(item)

        def _move_selection(self, delta):
            count = self.list_widget.count()
            if not count:
                return
            row = self.list_widget.currentRow()
            for _step in range(count):
                row = (row + delta) % count
                item = self.list_widget.item(row)
                if item is not None and item.data(
                        Qt.ItemDataRole.UserRole) is not None:
                    self.list_widget.setCurrentRow(row)
                    return

        def eventFilter(self, watched, event):
            if watched is self.search and event.type() == \
                    QEvent.Type.KeyPress:
                if event.key() == Qt.Key.Key_Down:
                    self._move_selection(1)
                    return True
                if event.key() == Qt.Key.Key_Up:
                    self._move_selection(-1)
                    return True
                if event.key() in (Qt.Key.Key_Return,
                                   Qt.Key.Key_Enter):
                    row = self.list_widget.currentItem()
                    if row is not None:
                        self._on_activated(row)
                    return True
                if event.key() == Qt.Key.Key_Escape:
                    self.hide()
                    return True
            return super().eventFilter(watched, event)

        def keyPressEvent(self, event):  # noqa: N802 (Qt naming)
            if event.key() == Qt.Key.Key_Escape:
                self.hide()
                return
            super().keyPressEvent(event)

        def request_dispatch(self, item: SummonItem) -> bool:
            """Ask to dispatch ``item``; returns False when refused.

            Refusal happens here, before any signal the owner could
            act on, when the failsafe is tripped. When allowed, the
            owner still gates execution itself — this window never
            executes.
            """
            if item is None:
                return False
            gate = dispatch_allowed(self.failsafe_tripped)
            if not gate["allowed"]:
                self.rejected.emit(item, gate["reason"])
                return False
            self.dispatch_requested.emit(item)
            return True

        def summon_at(self, cursor: tuple[int, int],
                      screens: list[dict]) -> dict:
            """Re-validate geometry from current screens and show.

            Returns the :func:`summon_geometry` result; when no
            screen is known the window is NOT shown.
            """
            result = summon_geometry(cursor, screens)
            if result["rect"] is None:
                return result
            x, y, _w, _h = result["rect"]
            self.move(x, y)
            self._apply_theme()
            self.show()
            self.raise_()
            self.search.setFocus()
            self.search.selectAll()
            return result
else:  # pragma: no cover - Qt absent
    class SummonWindow:  # type: ignore[no-redef]
        """Placeholder raised on use when Qt is unavailable."""

        def __init__(self, *args, **kwargs):
            raise RuntimeError("PySide6 is required for SummonWindow")
