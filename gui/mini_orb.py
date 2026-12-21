"""
VYUK — Floating mini orb (v2.1 Presence pack; Aura-only, Premium Wave 3).

A small always-on-top orb that lives on the desktop while the main
window is hidden: it mirrors VYUK's live state and audio, drags
anywhere, restores its position between runs, and offers a
right-click menu built from the foreground app at open time
(Wave 4: context rows for Chrome / Word / games, plus Talk /
Stop / Open / Connect / Hide). Clicking it starts listening
(a tap talks; the main window stays closed); holding it is
push-to-talk; double-clicking it brings the main window back; a tap
while VYUK is speaking interrupts her, and a tap while a chain runs
stops it (the window decides which — the orb only reports gestures).
Wave 2: files dropped onto the orb are read by type (the window
reads, the orb only hands over the paths), and a drag that ends
over a different window is a pointer candidate — the window asks
"look here?" and arms the vision target only on confirm, so a
plain move can never silently arm watching.

Painting — Aura only, drawn locally (v5.45 F7, Aura-only since
2026-11-01 by owner decision). Wave 0 (V-07): ONE painter, not two.
The canvas inherits the home orb's state mixin and paint mixin, so
the palette crossfade, the energy spring, the CONNECTING swell, the
speaking rim breath, the glass, the particle sphere, the thinned
mesh, the gold ring and the listening layers are the same code the
home orb runs — the mini cannot drift again. What differs is only
the dispatch in this file: the paintEvent below, the forced-teal
palette, the 33/16 ms timer, and the 92 px geometry. The home orb
is untouched.

Palette — teal, forced (V-01): the mini resolves exactly like a
home orb locked to the house Cyan theme, through the one palette
source, regardless of the UI theme. The named-theme copy that used
to live here is deleted; the theme setters below are no-ops that
keep the window's forwarding calls working. Disconnected uses the
dim teal triple, never grey; private mode uses the grey triple and
the gold ring goes grey with it; muted keeps its dimmed palette,
slash badge and dimmed painter opacity.

State is shown the Aura way — by light and motion, not by labels:
idle breathes slowly, listening pulses with the voice, speaking
ripples brighter, thinking spins the ring faster and warms violet,
connecting runs eager, muted dims behind a small slash badge, error
warms red, and disconnected dims teal (plus the window's own 0.55
opacity, exactly as before). Mouse events are taken straight on this
window: the canvas is made transparent to the mouse so presses land
here, not on the child.
"""

import html
import math
import time
import unicodedata

from PySide6.QtCore import QEvent, QPoint, QRect, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPalette, QPen
from PySide6.QtWidgets import (
    QApplication, QHBoxLayout, QLabel, QMenu, QVBoxLayout, QWidget)

from .accessibility import announce
from .orb_palette import TEAL_TRIPLE, THEME_TRIPLES
from .orb_palette import orb_triple as _orb_triple
from .style_tokens import AMBER, ORB_TEAL_RIM
from .visualizer_paint import OrbPaintMixin
from .visualizer_state import OrbStateMixin, _rgb
from voice_assistant.core.gui_facade import qsettings_get, qsettings_set_noted

try:  # Wave 3 (H-04): the allowlist lives in core, never in the widget.
    from voice_assistant.core.mini_orb_hud import (
        HUD_AUTO_EXPAND_JOB_S as _HUD_AUTO_EXPAND_JOB_S,
    )
    from voice_assistant.core.mini_orb_hud import HUD_EXPANDED_WIDTH as _HUD_EXPANDED_WIDTH
    from voice_assistant.core.mini_orb_hud import HUD_SHOW_MS as _HUD_SHOW_MS
    from voice_assistant.core.mini_orb_hud import hud_line as _hud_line
except Exception:  # noqa: BLE001 — the orb never breaks for a missing HUD module
    try:
        from core.mini_orb_hud import (
            HUD_AUTO_EXPAND_JOB_S as _HUD_AUTO_EXPAND_JOB_S,
        )
        from core.mini_orb_hud import HUD_EXPANDED_WIDTH as _HUD_EXPANDED_WIDTH
        from core.mini_orb_hud import HUD_SHOW_MS as _HUD_SHOW_MS
        from core.mini_orb_hud import hud_line as _hud_line
    except Exception:  # noqa: BLE001
        _HUD_AUTO_EXPAND_JOB_S = 30.0
        _HUD_EXPANDED_WIDTH = 300
        _HUD_SHOW_MS = 8000

        def _hud_line(text, limit=40):
            return (str(text or "")[: max(0, limit - 1)] + "…"
                    if len(str(text or "")) > limit else str(text or ""))

# Compatibility alias (Phase B test imports THEMES from here): the
# ONE theme table, shared with the visualizer — never a local copy,
# and never used for palette resolution (V-01 forces teal).
THEMES = THEME_TRIPLES

SIZE = 92

_UNSET = object()


def _flat_text(value, limit=120):
    if not isinstance(value, str):
        return ""
    cleaned = "".join(
        " " if unicodedata.category(ch) == "Cc" else ch
        for ch in value
        if unicodedata.category(ch) not in ("Cf", "Cs"))
    text = " ".join(cleaned.split())
    if len(text) > limit:
        text = text[: max(0, limit - 1)] + "…"
    return text


def _valid_frac(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    frac = float(value)
    if not math.isfinite(frac):
        return None
    return max(0.0, min(1.0, frac))


def _valid_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _valid_rects(rects):
    out = []
    if not isinstance(rects, (list, tuple)):
        return out
    for rect in rects:
        if not isinstance(rect, (list, tuple)) or len(rect) != 4:
            continue
        values = [_valid_number(v) for v in rect]
        if any(v is None for v in values):
            continue
        x, y, w, h = (int(v) for v in values)
        if w > 0 and h > 0:
            out.append((x, y, w, h))
    return out


def _clamp_pos_rect(pos, rects, width, height):
    rects = _valid_rects(rects)
    px = _valid_number(pos[0]) if isinstance(pos, (list, tuple)) \
        and len(pos) == 2 else None
    py = _valid_number(pos[1]) if isinstance(pos, (list, tuple)) \
        and len(pos) == 2 else None
    px = int(px) if px is not None else 0
    py = int(py) if py is not None else 0
    if not rects:
        return (px, py)

    def _dist2(rect):
        x, y, w, h = rect
        dx = max(x - px, 0, px + width - (x + w))
        dy = max(y - py, 0, py + height - (y + h))
        return dx * dx + dy * dy

    x, y, w, h = min(rects, key=_dist2)
    cx = min(max(px, x), max(x, x + w - width))
    cy = min(max(py, y), max(y, y + h - height))
    return (cx, cy)


def clamp_orb_pos(pos, rects, size=SIZE):
    side = _valid_number(size)
    side = int(side) if side is not None and side > 0 else SIZE
    return _clamp_pos_rect(pos, rects, side, side)


def _visible_fraction_rect(pos, rects, width, height):
    if width <= 0 or height <= 0:
        return 0.0
    if not isinstance(pos, (list, tuple)) or len(pos) != 2:
        return 0.0
    px = _valid_number(pos[0])
    py = _valid_number(pos[1])
    if px is None or py is None:
        return 0.0
    px, py = int(px), int(py)
    pieces = []
    for x, y, w, h in _valid_rects(rects):
        left, top = max(px, x), max(py, y)
        right = min(px + width, x + w)
        bottom = min(py + height, y + h)
        if right > left and bottom > top:
            pieces.append((left, top, right, bottom))
    xs = sorted({v for piece in pieces for v in (piece[0], piece[2])})
    ys = sorted({v for piece in pieces for v in (piece[1], piece[3])})
    visible = 0
    for left, right in zip(xs, xs[1:]):
        for top, bottom in zip(ys, ys[1:]):
            if any(pl <= left and pr >= right and pt <= top
                   and pb >= bottom for pl, pt, pr, pb in pieces):
                visible += (right - left) * (bottom - top)
    return min(1.0, visible / float(width * height))


def orb_visible_fraction(pos, rects, size=SIZE):
    side = _valid_number(size)
    if side is None or side <= 0:
        return 0.0
    return _visible_fraction_rect(pos, rects, int(side), int(side))


_DRAG_THRESHOLD = 4  # px of movement before a press becomes a drag
_HOLD_MS = 350  # press-and-hold without move -> push-to-talk. Under
# the ~400 ms double-click interval, so two quick presses still read
# as open, never as a hold; a press held this long is a hold, never
# the first half of a double-click.
_MINI_BODY_FRAC = 0.80  # body radius as a fraction of the widget half
_MINI_TICK_S = 0.033  # the mini's nominal tick, for _tick()
_VALID_STATES = frozenset({
    "IDLE", "LISTENING", "SPEAKING", "THINKING", "CONNECTING",
    "DISCONNECTED", "ERROR"})


class _AuraMiniCanvas(OrbStateMixin, OrbPaintMixin, QWidget):
    """The 92 px mini orb — the home orb's Aura paint path at mini scale.

    State, motion and paint all arrive from the shared mixins
    (visualizer_state / visualizer_paint): the canvas starts IDLE
    like the home orb (MiniOrb sets DISCONNECTED right after
    construction, as before), the timer starts in __init__ like
    home and pauses on hideEvent, and the palette crossfades from
    the teal triple. The overrides below are the whole mini: the
    forced-teal palette, the 33/16 ms timer, the mini paint
    dispatch, the 92 px listening-layer geometry, and the
    mini-only ripple spawn. Everything else is the home orb.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        # The mixin sizes the home orb (220 px minimum); the mini
        # is a fixed 92 px widget — the minimum must be 1 px here
        # (MiniOrb sets the same), or resize(92, 92) clamps to
        # 220 and the "92 px" orb paints at 220.
        self.setMinimumSize(1, 1)
        # Wave 3 (H-01/H-02): the HUD rings. Fractions, not
        # pixels — the window feeds them through MiniOrb.set_hud
        # and they paint as arcs over the faint rings (progress
        # at 1.14x body radius, timer at 1.22x). None = no ring.
        # hud_timer_fired pulses the amber ring until cleared.
        self.hud_progress = None
        self.hud_timer_frac = None
        self.hud_timer_fired = False
        # Wave 5 (N-01/N-03): the nudge pulse and the watching
        # light. nudge_waiting pulses a full amber ring at 1.14x
        # (the progress arc's radius, but a FULL ring — a partial
        # arc is progress, a full pulsing ring is "something
        # waits"); watching draws a STEADY pale ring at 1.22x
        # (the timer arc's radius, but steady and pale — a
        # pulsing amber arc there is a fired timer). The two
        # radii are shared with the HUD rings, the two looks are
        # not: pulse vs steady, amber vs pale.
        self.nudge_waiting = False
        self.watching = False

    # ------------------------------------------------------------- timing
    def _desired_interval_ms(self) -> int:
        """Wave 0 (V-06): 33 ms idle / 16 ms live — 30 fps idle,
        60 fps live, dt-driven like home. Home idles at 50 ms;
        the mini runs the 30 fps idle rate the wave specifies.
        The motion character is identical either way: every
        accumulator below is driven by the elapsed dt, never by
        a raw frame count."""
        return 33 if self._is("IDLE", "DISCONNECTED") else 16

    # ------------------------------------------------------------ palette
    def _target_palette(self):
        """The palette target, forced teal (V-01): exactly the home
        orb's resolution with the theme locked to the house Cyan
        theme — the same single source, the same state blends, the
        same glow targets. A custom triple never applies here:
        set_custom_theme below is a no-op. Private first, then
        muted, like home."""
        if getattr(self, "_private", False):
            hi, mid, edge = _orb_triple(None, "PRIVATE")
            return _rgb(hi), _rgb(mid), _rgb(edge), 16.0
        if self._muted:
            hi, mid, edge = _orb_triple(None, "MUTED")
            return _rgb(hi), _rgb(mid), _rgb(edge), 16.0
        if self._is("ERROR"):
            hi, mid, edge = _orb_triple(None, "ERROR")
            return _rgb(hi), _rgb(mid), _rgb(edge), 40.0
        if self._is("DISCONNECTED"):
            hi, mid, edge = _orb_triple(None, "DISCONNECTED")
            return _rgb(hi), _rgb(mid), _rgb(edge), 22.0
        hi, mid, edge = _orb_triple("Cyan", self.state)
        return (_rgb(hi), _rgb(mid), _rgb(edge),
                65.0 if self._is("THINKING") else 60.0)

    def set_theme(self, theme_name: str):
        """V-01: the mini ignores named themes — the palette is
        forced teal. The call is accepted so the window's
        forwarding (which copies the main orb's theme here) keeps
        working; the theme name stays Cyan and the palette never
        moves."""
        return None

    def set_custom_theme(self, hi: str, mid: str, edge: str):
        """V-01: the mini ignores custom triples, like named
        themes — the palette is forced teal. Accepted so the
        window's forwarding keeps working; nothing is stored."""
        return None

    def canvas_family(self) -> str:
        """Always 'aura': Aura is the only orb style (owner decision
        2026-11-01). Kept as a method so callers need no change."""
        return "aura"

    def sizeHint(self):  # noqa: N802 (Qt naming)
        """92 px, always: the mini orb is a fixed-size widget; the
        home orb's 320 px hint must never size it."""
        return QSize(SIZE, SIZE)

    # ------------------------------------------------------------- degrade
    def set_degrade_level(self, level: int):
        """Adopt the main orb's watchdog level, pushed by the
        window (P7 section 7 A8 — one ladder, applied
        everywhere). The level goes into this canvas's own
        watchdog, and the glow scale and the timer rate follow
        from it, exactly like the home orb's own level changes."""
        if isinstance(level, bool) or not isinstance(level, int):
            return
        level = max(0, min(3, level))
        self._watchdog.set_level(level)
        self._note_degrade_level(level)
        self._apply_timer_rate()
        self.update()

    # --------------------------------------------------- 92 px geometry
    def _painted_min(self) -> float:
        """Wave 0 (V-05): the listening layers anchor to the raw
        short side, not the home orb's margin-inset side. The
        home margin leaves 52 px at mini scale — entirely inside
        the body — so the ripples and the spectrum ring would be
        painted but invisible, a silent omission. Anchored to the
        widget edge they live in the margin between the body and
        the widget edge: the same rule, at mini scale."""
        return float(min(self.width(), self.height()))

    # -------------------------------------------------------------- frame
    def _animate_frame(self, dt=None):
        """The shared frame step, plus the mini's listening
        ripples (V-05). Home's ripple paint path exists but
        nothing ever spawns a ripple — the list is always empty
        on home too — so there is no spawn rule to share. The
        spawn lives here, mini-only, so the home orb is
        untouched: while LISTENING (and not frozen) a ring is
        shed at a rate set by the mic level, and rings age out
        over about a second whether or not VYUK is still
        listening."""
        super()._animate_frame(dt)
        step = _valid_number(dt)
        step = 1.0 / 60.0 if step is None else max(0.001, min(0.25, step))
        if self._is("LISTENING") and not self._ambient_frozen():
            energy = max(0.0, min(1.0, self.current_energy))
            self._ripple_clock += step
            if self._ripple_clock >= 0.90 - 0.65 * energy:
                self._ripple_clock = 0.0
                self._ripples.append([0.0, 0.35 + 0.65 * energy])
        if self._ripples:
            for ripple in self._ripples:
                ripple[0] += step / 1.1
            self._ripples = [r for r in self._ripples if r[0] < 1.0]

    # -------------------------------------------------------------- paint
    def paintEvent(self, event):  # noqa: N802 (Qt naming)
        """Mini dispatch (V-02–V-05): the full Aura at 92 px — no
        compact collapse, no paint margin. Ripples and the
        spectrum ring sit under the body while LISTENING; the
        shared Aura paints the body, currents, particle sphere,
        thinned mesh, living core, rim and glass; the gold ring
        rides outside it; the muted badge sits over a dimmed
        canvas. The body radius is 0.80 of the widget half, so
        the gold ring (1.06x) and the two faint rings (1.14x /
        1.22x) stay inside the widget."""
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        cx, cy = w / 2.0, h / 2.0
        half = min(w, h) / 2.0
        highlight, mid, edge = self._colors()
        # The ack flare rides on top as a brief energy lift,
        # local to this paint pass — exactly like home.
        energy = min(1.0, self.current_energy + 0.45 * self._ack_pulse)
        if self._muted:
            painter.setOpacity(0.55)
        scale = self._paint_scale(energy)
        if self._ripples:
            self._paint_ripples(painter, cx, cy, scale, mid)
        if self._is("LISTENING"):
            self._paint_spectrum_ring(painter, cx, cy, highlight, mid)
        body_r = half * _MINI_BODY_FRAC * scale
        self._paint_aura(painter, cx, cy, body_r, highlight, mid,
                         edge, energy, lod=2, mesh_thin=True)
        # Wave 3 (H-01/H-02): the HUD rings, painted over the
        # faint rings at the same radii — a progress arc (pale
        # teal) and a timer arc (amber), both sweeping clockwise
        # from the top. A fired timer pulses a full amber ring
        # instead of an arc, until the window clears it.
        try:
            self._paint_hud_rings(painter, cx, cy, body_r)
        except Exception:  # noqa: BLE001 — rings never break the orb
            pass
        # Wave 5 (N-01/N-03): the nudge pulse + watching light.
        try:
            self._paint_nudge_watch_rings(painter, cx, cy, body_r)
        except Exception:  # noqa: BLE001 — rings never break the orb
            pass
        if self._muted:
            self._paint_muted_badge(painter, cx, cy)

    def _paint_hud_rings(self, painter, cx, cy, body_r):
        """Progress + timer arcs (Wave 3). Fractions only; a
        missing fraction paints nothing, so a HUD-less orb is
        pixel-identical to Wave 2."""
        import math
        if self.hud_progress is not None:
            frac = _valid_frac(self.hud_progress) or 0.0
            if frac > 0.0:
                pen = QPen(QColor(TEAL_TRIPLE[0]))
                pen.setWidth(2)
                painter.setPen(pen)
                r = body_r * 1.14
                painter.drawArc(
                    QRect(int(cx - r), int(cy - r), int(2 * r), int(2 * r)),
                    90 * 16, -int(frac * 360 * 16))
        if self.hud_timer_fired is True:
            # Pulse with the breathe phase: 90–220 alpha.
            alpha = int(90 + 130 * (0.5 + 0.5 * math.sin(
                getattr(self, "breathe_phase", 0.0))))
            _fired_col = QColor(AMBER)
            _fired_col.setAlpha(max(0, min(255, alpha)))
            pen = QPen(_fired_col)
            pen.setWidth(3)
            painter.setPen(pen)
            r = body_r * 1.22
            painter.drawArc(
                QRect(int(cx - r), int(cy - r), int(2 * r), int(2 * r)),
                0, 360 * 16)
        elif self.hud_timer_frac is not None:
            frac = _valid_frac(self.hud_timer_frac) or 0.0
            if frac > 0.0:
                pen = QPen(QColor(AMBER))
                pen.setWidth(2)
                painter.setPen(pen)
                r = body_r * 1.22
                painter.drawArc(
                    QRect(int(cx - r), int(cy - r), int(2 * r), int(2 * r)),
                    90 * 16, -int(frac * 360 * 16))

    def _paint_nudge_watch_rings(self, painter, cx, cy, body_r):
        """Wave 5 (N-01/N-03): the amber nudge pulse and the
        steady watching ring. A nudge waiting pulses a FULL
        amber ring at 1.14x (alpha 90–220 on the breathe phase,
        the same pulse shape as the fired-timer ring); watching
        draws a STEADY pale ring at 1.22x, width 2 — steady on
        purpose, so it can never be mistaken for a pulse. A
        HUD-less orb with neither flag paints nothing extra, so
        it is pixel-identical to Wave 4."""
        import math
        if self.nudge_waiting is True:
            alpha = int(90 + 130 * (0.5 + 0.5 * math.sin(
                getattr(self, "breathe_phase", 0.0))))
            _nudge_col = QColor(AMBER)
            _nudge_col.setAlpha(max(0, min(255, alpha)))
            pen = QPen(_nudge_col)
            pen.setWidth(3)
            painter.setPen(pen)
            r = body_r * 1.14
            painter.drawArc(
                QRect(int(cx - r), int(cy - r), int(2 * r), int(2 * r)),
                0, 360 * 16)
        if self.watching is True:
            pen = QPen(QColor(TEAL_TRIPLE[0]))
            pen.setWidth(2)
            painter.setPen(pen)
            r = body_r * 1.22
            painter.drawArc(
                QRect(int(cx - r), int(cy - r), int(2 * r), int(2 * r)),
                0, 360 * 16)

    # ------------------------------------------- compatibility seams
    # The old mini kept its own timer / energy / breathe names and
    # its own _tick / _palette. The mixins own those now under the
    # home orb's names; these seams keep the old names working so
    # the suites that pin them need no rewrite. They carry no
    # state of their own — each one reads or writes the mixin's.
    def _palette(self):
        """The resolved palette target as colours — the same
        immediate resolution the old mini's _palette did (the
        suites compare it to the home orb's _target_palette
        straight after a state change, with no frames eased in
        between). The paint pass itself reads the crossfaded
        _colors(), exactly like home; this seam only exposes the
        target. The old local resolver is gone (V-01); this only
        exposes what the shared palette resolved."""
        hi, mid, edge, _glow = self._target_palette()
        return (QColor(int(hi[0]), int(hi[1]), int(hi[2])),
                QColor(int(mid[0]), int(mid[1]), int(mid[2])),
                QColor(int(edge[0]), int(edge[1]), int(edge[2])))

    @property
    def _timer(self):
        """The old mini kept its timer as _timer; the mixin owns
        it as timer."""
        return self.timer

    @property
    def _target_energy(self) -> float:
        return self.target_energy

    @_target_energy.setter
    def _target_energy(self, value) -> None:
        frac = _valid_frac(value)
        self.target_energy = frac if frac is not None else 0.0

    @property
    def _breathe(self) -> float:
        """The old mini's breathe phase is the mixin's
        breathe_phase."""
        return self.breathe_phase

    @_breathe.setter
    def _breathe(self, value) -> None:
        number = _valid_number(value)
        self.breathe_phase = number if number is not None else 0.0

    @property
    def _energy(self) -> float:
        """The old mini's smoothed energy is the mixin's
        current_energy."""
        return self.current_energy

    @_energy.setter
    def _energy(self, value) -> None:
        frac = _valid_frac(value)
        self.current_energy = frac if frac is not None else 0.0

    def _tick(self):
        """One nominal 33 ms frame — the mini's old tick. Direct
        _animate_frame calls keep the tuned motion (the suites'
        pattern); the live timer feeds measured dt through
        _on_timer_tick instead."""
        self._animate_frame(dt=_MINI_TICK_S)


class MiniOrb(QWidget):
    """Frameless, always-on-top floating orb. See module docstring."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool  # no taskbar entry
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFixedSize(SIZE, SIZE)
        self.setObjectName("miniOrb")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        # Wave 3 (H-01): the HUD panel sits to the right of the
        # orb and is hidden while collapsed, so the collapsed orb
        # is exactly the Wave 2 widget (92 px, same layout, same
        # drag/click behaviour). Expanded, the window widens to
        # _HUD_EXPANDED_WIDTH and the panel shows one glance only:
        # last-heard, current step, timer label. No chat history,
        # no full window.
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self.visualizer = _AuraMiniCanvas(self)
        # The canvas must not fight the mini's fixed 92px.
        self.visualizer.setMinimumSize(1, 1)
        self.visualizer.setFixedSize(SIZE, SIZE)
        self.visualizer.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        layout.addWidget(self.visualizer)
        self._hud_panel = QWidget(self)
        self._hud_panel.setObjectName("miniOrbHud")
        # Wave 0 (V-08) left this file literal-free — the panel
        # takes its colours from the token sources only (the
        # teal triple, the rim token, the amber token) and its
        # background from a QPalette colour, never a literal.
        _hud_pal = self._hud_panel.palette()
        _hud_pal.setColor(QPalette.ColorRole.Window,
                          QColor(8, 18, 22, 220))
        self._hud_panel.setAutoFillBackground(True)
        _hud_layout = QVBoxLayout(self._hud_panel)
        _hud_layout.setContentsMargins(10, 8, 10, 8)
        _hud_layout.setSpacing(2)
        self._hud_heard_label = QLabel(self._hud_panel)
        self._hud_heard_label.setTextFormat(Qt.TextFormat.PlainText)
        self._hud_heard_label.setObjectName("miniOrbHudHeard")
        _heard_pal = self._hud_heard_label.palette()
        _heard_pal.setColor(QPalette.ColorRole.WindowText,
                            QColor(TEAL_TRIPLE[0]))
        self._hud_heard_label.setPalette(_heard_pal)
        _heard_font = self._hud_heard_label.font()
        _heard_font.setPointSize(12)
        self._hud_heard_label.setFont(_heard_font)
        self._hud_heard_label.setWordWrap(True)
        self._hud_step_label = QLabel(self._hud_panel)
        self._hud_step_label.setTextFormat(Qt.TextFormat.PlainText)
        self._hud_step_label.setObjectName("miniOrbHudStep")
        _step_pal = self._hud_step_label.palette()
        _step_pal.setColor(QPalette.ColorRole.WindowText,
                           QColor(ORB_TEAL_RIM))
        self._hud_step_label.setPalette(_step_pal)
        _step_font = self._hud_step_label.font()
        _step_font.setPointSize(11)
        self._hud_step_label.setFont(_step_font)
        self._hud_step_label.setWordWrap(True)
        self._hud_timer_label = QLabel(self._hud_panel)
        self._hud_timer_label.setTextFormat(Qt.TextFormat.PlainText)
        self._hud_timer_label.setObjectName("miniOrbHudTimer")
        _timer_pal = self._hud_timer_label.palette()
        _timer_pal.setColor(QPalette.ColorRole.WindowText, QColor(AMBER))
        self._hud_timer_label.setPalette(_timer_pal)
        _timer_font = self._hud_timer_label.font()
        _timer_font.setPointSize(11)
        self._hud_timer_label.setFont(_timer_font)
        _hud_layout.addWidget(self._hud_heard_label)
        _hud_layout.addWidget(self._hud_step_label)
        _hud_layout.addWidget(self._hud_timer_label)
        layout.addWidget(self._hud_panel, 1)
        self._hud_panel.hide()
        self._hud_expanded = False
        self._hud_has_content = False
        self._hud_pre_expand_pos = None
        self._hud_fit_pending = False
        self._hud_restore_pending = False
        self._hud_fired_label = None
        self._watching = False
        self._nudge_label = ""
        self._flash_gen = 0
        self._flash_active = False
        self._hud_job_started_at = None  # monotonic, first progress < 1
        self._hud_job_ended_at = None
        self._hud_collapse_timer = QTimer(self)
        self._hud_collapse_timer.setSingleShot(True)
        self._hud_collapse_timer.timeout.connect(self.collapse_hud)
        self._hud_fired_clear_timer = QTimer(self)
        self._hud_fired_clear_timer.setSingleShot(True)
        self._hud_fired_clear_timer.timeout.connect(
            self._clear_hud_timer_fired)

        # Callbacks (plain attributes, wired by the main window):
        #   on_click()         — one resolved tap (not a drag, not a
        #                        hold, not a double-click). Fires after
        #                        the double-click interval, so a second
        #                        press can still claim it as open.
        #   on_double_click()  — two quick presses: open the main window
        #   on_ptt_press()     — press held past _HOLD_MS: mic open
        #   on_ptt_release()   — release after a hold: turn ends
        #   on_open_main()     — "Open VYUK" menu item
        #   on_toggle_connect()— "Connect/Disconnect" menu item
        #   on_hide()          — "Hide mini orb" menu item (parent persists)
        #   on_drop_files(paths) — files dropped onto the orb (Wave 2,
        #                        D-01): local paths, read by the window.
        #   on_pointer_candidate(win) — a drag ended over a DIFFERENT
        #                        window than the press started over
        #                        (Wave 2, P-01): the window dict; the
        #                        window asks "look here?" and arms only
        #                        on confirm — never silent.
        #   on_pointer_confirm() — the menu's "Look here" row for a
        #                        pending candidate.
        #   on_pointer_clear() — the menu's "Stop watching" row for
        #                        an armed target.
        #   on_talk()          — the menu's "Talk to VYUK" row
        #                        (Wave 4, C-03): start listening now,
        #                        like a tap that only talks — the
        #                        window decides (disconnected opens +
        #                        connect prompt, never a fake listen).
        #   on_stop_chain()    — the menu's "Stop" row (Wave 4,
        #                        C-03): stop the running chain, the
        #                        same local stop as a tap (S-01).
        #   on_context_action(action_id, foreground) — a context
        #                        row (Wave 4, C-02): "summarise-page",
        #                        "save-document", "read-aloud",
        #                        "reflex-start", "reflex-stop". The
        #                        window runs it; the orb only reports
        #                        which row and what was in front.
        #   on_dismiss_nudge() — the menu's "Dismiss nudge" row
        #                        (Wave 5, N-02): clear today's nudge,
        #                        recorded via claim_nudge_day — the
        #                        always-available dismiss path (the
        #                        second-tap dismiss only applies in
        #                        the narrow idle case; see
        #                        core/mini_orb_nudge.py).
        self.on_click = None
        self.on_double_click = None
        self.on_ptt_press = None
        self.on_ptt_release = None
        self.on_open_main = None
        self.on_toggle_connect = None
        self.on_hide = None
        self.on_drop_files = None
        self.on_pointer_candidate = None
        self.on_pointer_confirm = None
        self.on_pointer_clear = None
        self.on_talk = None
        self.on_stop_chain = None
        self.on_context_action = None
        self.on_dismiss_nudge = None

        # Wave 2 (D-01/P-01): the orb accepts file drops, and the
        # window-at-point seam (injectable: tests pass a fake that
        # names windows; production reads the real window list).
        # pointer_target is the ARMED target dict (rect/title/handle)
        # or None; pointer_candidate is the PENDING drop-over-window
        # dict awaiting the "look here?" confirm, or None.
        self.setAcceptDrops(True)
        self.window_at_fn = None
        self.pointer_target = None
        self.pointer_candidate = None
        # Wave 4 (C-01): the foreground seam (injectable: tests pass
        # a fake returning (process, title); production reads the
        # real foreground probe at menu-open time, never cached).
        # chain_running_fn reports whether a chain is running (the
        # window owns that truth); reflex_state_fn reports the
        # reflex loop as (running, game) for the game row.
        self.foreground_fn = None
        self.chain_running_fn = None
        self.reflex_state_fn = None

        self._state = "DISCONNECTED"
        # Wave 5 (N-01/N-03/N-04): the nudge / watching / dim
        # flags the window drives. nudge_waiting is the visible
        # truth the menu's Dismiss row reads; _fullscreen_dim
        # composes with the disconnected dim in _apply_opacity
        # (fullscreen 0.3 wins over disconnected 0.55 — D-ORB-11).
        self.nudge_waiting = False
        self._fullscreen_dim = False
        self._press_global: QPoint | None = None
        self._press_window_pos: QPoint | None = None
        # Wave 2 (P-01): the window under the orb at press time —
        # the drag's "from" side. A drag that ends over the same
        # window (or no window) is a plain move; a drag that ends
        # over a DIFFERENT window is a pointer candidate.
        self._press_window = None
        self._dragging = False
        self._holding = False
        self._key_press = False
        self._key_id = None
        self._pointer_candidate_at = None
        self._double_click_fired = False
        # Wave 1 (T-05): the two timers that disambiguate the press.
        # _hold_timer fires _HOLD_MS after a press that neither moved
        # nor released (push-to-talk); _tap_timer fires one
        # double-click interval after a quick release (one tap). Both
        # are single-shot and parented here, so they die with the orb.
        self._hold_timer = QTimer(self)
        self._hold_timer.setSingleShot(True)
        self._hold_timer.timeout.connect(self._on_hold_timeout)
        self._tap_timer = QTimer(self)
        self._tap_timer.setSingleShot(True)
        self._tap_timer.timeout.connect(self._on_tap_timeout)

        self._restore_position()
        try:
            app = QGuiApplication.instance()
            if app is not None:
                app.screenRemoved.connect(
                    lambda *_: QTimer.singleShot(0, self._heal_position))
                app.screenAdded.connect(
                    lambda *_: QTimer.singleShot(0, self._heal_position))
                app.primaryScreenChanged.connect(
                    lambda *_: QTimer.singleShot(0, self._heal_position))
        except Exception:
            pass
        self.set_state("DISCONNECTED")

    # ------------------------------------------------------------------ API
    def _refresh_status_text(self):
        try:
            pretty = (self._state.replace("_", " ").title()
                      if self._state and self._state != "UNKNOWN"
                      else "Unknown")
            tip_parts = []
            name_parts = []
            if getattr(self, "_watching", False) is True:
                tip_parts.append("watching your screen, tap to stop")
                name_parts.append("watching your screen")
            if getattr(self, "nudge_waiting", False) is True:
                label = getattr(self, "_nudge_label", "")
                if label:
                    tip_parts.append("something waits: %s" % label)
                    name_parts.append("something waits: %s" % label)
                else:
                    tip_parts.append("something waits, tap to hear")
                    name_parts.append("something waits")
            if not tip_parts:
                tip_parts.append(pretty)
                name_parts.append(pretty)
            visualizer = getattr(self, "visualizer", None)
            if visualizer is not None and visualizer.is_muted() is True:
                tip_parts.append("muted")
                name_parts.append("muted")
            if visualizer is not None \
                    and getattr(visualizer, "_private", False) is True:
                tip_parts.append("private mode")
                name_parts.append("private mode")
            if not getattr(self, "_flash_active", False):
                self.setToolTip(html.escape(
                    "VYUK \u2014 " + "; ".join(tip_parts)))
            self.setAccessibleName(
                "VYUK mini orb \u2014 " + "; ".join(name_parts))
            desc_parts = []
            for attr, prefix in (("_hud_heard_label", "Heard"),
                                 ("_hud_step_label", "Step"),
                                 ("_hud_timer_label", "Timer")):
                label = getattr(self, attr, None)
                text = _flat_text(label.text(), 160) \
                    if label is not None else ""
                if text:
                    desc_parts.append("%s: %s" % (prefix, text))
            desc_parts.append(
                "Hold Space to talk. Arrow keys move the orb. "
                "Menu key opens actions. Escape cancels.")
            self.setAccessibleDescription(" ".join(desc_parts))
        except Exception:
            pass

    def set_state(self, status: str):
        if isinstance(status, str):
            normalised = "_".join(
                status.strip().upper().replace("-", " ").split())
        else:
            normalised = ""
        self._state = normalised if normalised in _VALID_STATES \
            else "UNKNOWN"
        try:
            self.visualizer.set_state(
                "DISCONNECTED" if self._state == "UNKNOWN"
                else self._state)
        except Exception:
            self._state = "UNKNOWN"
            try:
                self.visualizer.state = "DISCONNECTED"
                self.visualizer._apply_timer_rate()
            except Exception:
                pass
        self._refresh_status_text()
        self._apply_opacity()

    def _apply_opacity(self):
        try:
            if getattr(self, "_fullscreen_dim", False) is True:
                self.setWindowOpacity(0.3)
            else:
                self.setWindowOpacity(
                    0.55 if self._state in ("DISCONNECTED", "UNKNOWN")
                    else 1.0)
        except Exception:
            pass

    def set_nudge(self, waiting, label=""):
        try:
            was_waiting = getattr(self, "nudge_waiting", False) is True
            self.nudge_waiting = waiting is True
            self.visualizer.nudge_waiting = self.nudge_waiting
            self._nudge_label = (
                _flat_text(label, 80) if self.nudge_waiting else "")
            if self.nudge_waiting and (
                    not was_waiting
                    or self._nudge_label != getattr(
                        self, "_announced_nudge_label", None)):
                self._announced_nudge_label = self._nudge_label
                announce(
                    "VYUK: something waits"
                    + (": %s" % self._nudge_label
                       if self._nudge_label else ""),
                    assertive=True, widget=self)
            self._refresh_status_text()
            self.visualizer.update()
        except Exception:
            pass

    def set_watching(self, on):
        try:
            was = getattr(self, "_watching", False) is True
            self._watching = on is True
            self.visualizer.watching = self._watching
            if self._watching != was:
                announce(
                    "VYUK is watching your screen" if self._watching
                    else "VYUK stopped watching your screen",
                    widget=self)
            self._refresh_status_text()
            self.visualizer.update()
        except Exception:
            pass

    def set_fullscreen_dim(self, on):
        try:
            self._fullscreen_dim = on is True
            self._apply_opacity()
        except Exception:
            pass

    def set_audio(self, level, bands=None):
        try:
            number = _valid_number(level)
            if number is None:
                return
            clean_bands = None
            if isinstance(bands, (list, tuple)) and len(bands) >= 16:
                values = [_valid_number(b) for b in bands[:16]]
                if all(v is not None for v in values):
                    clean_bands = [max(0.0, min(1.0, v)) for v in values]
            self.visualizer.update_audio_data(
                max(0.0, min(1.0, number)), clean_bands)
        except Exception:
            pass

    # ------------------------------------------------------- Wave 3: HUD
    # H-01/H-02/H-04: the live mini-HUD. The window feeds plain
    # values (already read on the GUI thread — see
    # core/mini_orb_hud.py for the seams); this widget only
    # presents them. Every text line passes through _hud_line
    # (sanitise THEN truncate, H-04) at this boundary too, so no
    # caller — present or future — can paint a code or password
    # here by skipping the core module. A call with all Nones is
    # a no-op, never a clear: clearing is explicit (clear_hud).
    def set_hud(self, heard=_UNSET, step=_UNSET, progress=None,
                timer_label=_UNSET, timer_frac=None):
        try:
            if heard is not _UNSET:
                line = _hud_line(heard) if isinstance(heard, str) else ""
                self._hud_heard_label.setText(
                    "\u201c%s\u201d" % line if line else "")
            if step is not _UNSET:
                self._hud_step_label.setText(
                    _hud_line(step) if isinstance(step, str) else "")
            if timer_label is not _UNSET:
                self._hud_timer_label.setText(
                    _hud_line(timer_label)
                    if isinstance(timer_label, str) else "")
            frac = _valid_frac(progress)
            self.visualizer.hud_progress = frac
            self.visualizer.hud_timer_frac = _valid_frac(timer_frac)
            if self.visualizer.hud_timer_frac is not None or (
                    isinstance(timer_label, str)
                    and _flat_text(timer_label)):
                self.visualizer.hud_timer_fired = False
                self._hud_fired_label = None
                self._hud_fired_clear_timer.stop()
            self._hud_has_content = bool(
                self._hud_heard_label.text()
                or self._hud_step_label.text()
                or self._hud_timer_label.text()
                or self.visualizer.hud_progress is not None
                or self.visualizer.hud_timer_frac is not None)
            signature = (
                self._hud_heard_label.text(),
                self._hud_step_label.text(),
                self._hud_timer_label.text(),
                self.visualizer.hud_progress,
                self.visualizer.hud_timer_frac)
            changed = signature != getattr(self, "_hud_signature", None)
            self._hud_signature = signature
            if progress is None or _valid_frac(progress) is not None:
                self._hud_track_job(frac)
            if self._hud_expanded and not self._hud_has_content:
                self.collapse_hud()
            elif self._hud_expanded and changed:
                self._hud_collapse_timer.start(_HUD_SHOW_MS)
            self._refresh_status_text()
            self.visualizer.update()
        except Exception:
            pass

    def _hud_track_job(self, frac):
        now = time.monotonic()
        if frac is None:
            if self._hud_job_started_at is not None \
                    and self._hud_job_ended_at is None:
                self._hud_job_ended_at = now
            return
        if frac < 1.0:
            if self._hud_job_started_at is None \
                    or self._hud_job_ended_at is not None:
                self._hud_job_started_at = now
                self._hud_job_ended_at = None
            elif (not self._hud_expanded
                    and now - self._hud_job_started_at
                    >= _HUD_AUTO_EXPAND_JOB_S):
                self.expand_hud()
        else:
            self._hud_job_ended_at = now
            self._hud_job_started_at = None

    def set_hud_timer_fired(self, label=""):
        try:
            line = _hud_line(label) if isinstance(label, str) else ""
            line = _flat_text(line, 80)
            already = self.visualizer.hud_timer_fired is True and \
                getattr(self, "_hud_fired_label", None) == line
            self.visualizer.hud_timer_frac = None
            self.visualizer.hud_timer_fired = True
            self._hud_fired_label = line
            if line:
                self._hud_timer_label.setText(
                    "Timer %s \u2014 done" % line)
                self._hud_has_content = True
                self._hud_signature = None
            if not already:
                self._hud_fired_clear_timer.start(5000)
                announce(
                    "VYUK: Timer %s done" % line if line
                    else "VYUK: Timer done",
                    assertive=True, widget=self)
            if line or self._hud_has_content:
                self.expand_hud()
            self._refresh_status_text()
            self.visualizer.update()
        except Exception:
            pass

    def _clear_hud_timer_fired(self):
        try:
            self.visualizer.hud_timer_fired = False
            self._hud_fired_label = None
            self.visualizer.update()
        except Exception:
            pass

    def expand_hud(self):
        try:
            if not self._hud_expanded and not self._hud_has_content:
                return
            if not self._hud_expanded:
                self._hud_expanded = True
                self._hud_restore_pending = False
                if getattr(self, "_press_global", None) is not None:
                    self._hud_fit_pending = True
                else:
                    rects = self._screen_rects()
                    fitted = _clamp_pos_rect(
                        (self.pos().x(), self.pos().y()), rects,
                        _HUD_EXPANDED_WIDTH, SIZE)
                    if fitted != (self.pos().x(), self.pos().y()):
                        self._hud_pre_expand_pos = self.pos()
                        self.move(QPoint(*fitted))
                self.setFixedSize(_HUD_EXPANDED_WIDTH, SIZE)
                self._hud_panel.show()
            self._hud_collapse_timer.start(_HUD_SHOW_MS)
            self.update()
        except Exception:
            pass

    def collapse_hud(self):
        try:
            if not self._hud_expanded:
                return
            self._hud_expanded = False
            self._hud_collapse_timer.stop()
            self._hud_panel.hide()
            self.setFixedSize(SIZE, SIZE)
            self._hud_fit_pending = False
            if getattr(self, "_press_global", None) is not None:
                if self._hud_pre_expand_pos is not None:
                    self._hud_restore_pending = True
            elif self._hud_pre_expand_pos is not None:
                self.move(self._hud_pre_expand_pos)
                self._hud_pre_expand_pos = None
                self._heal_position()
            else:
                self._heal_position()
            self.update()
        except Exception:
            pass

    def _apply_hud_pending_position(self):
        try:
            if getattr(self, "_hud_restore_pending", False):
                self._hud_restore_pending = False
                if self._hud_pre_expand_pos is not None:
                    self.move(self._hud_pre_expand_pos)
                    self._hud_pre_expand_pos = None
                self._heal_position()
            elif getattr(self, "_hud_fit_pending", False):
                self._hud_fit_pending = False
                before = self.pos()
                self._heal_position()
                if self.pos() != before \
                        and self._hud_pre_expand_pos is None:
                    self._hud_pre_expand_pos = before
        except Exception:
            pass

    def is_hud_expanded(self) -> bool:
        return bool(self._hud_expanded)

    def has_hud_content(self) -> bool:
        """True when the HUD has anything to show — the tap rule
        (window _mini_orb_tap) expands only then; a tap with
        nothing to show talks, as before."""
        return bool(self._hud_has_content)

    def clear_hud(self):
        """Explicit clear (job done and read, or a fresh session):
        blank the lines, drop the rings, collapse."""
        try:
            self._hud_heard_label.setText("")
            self._hud_step_label.setText("")
            self._hud_timer_label.setText("")
            self.visualizer.hud_progress = None
            self.visualizer.hud_timer_frac = None
            self.visualizer.hud_timer_fired = False
            self._hud_fired_label = None
            self._hud_fired_clear_timer.stop()
            self._hud_has_content = False
            self._hud_signature = None
            self._hud_job_started_at = None
            self._hud_job_ended_at = None
            self.collapse_hud()
            self._refresh_status_text()
        except Exception:  # noqa: BLE001
            pass

    def enterEvent(self, event):  # noqa: N802 (Qt naming)
        """H-01 / D-ORB-07: hover expands the HUD — but only
        when there is something to show. Hovering a content-less
        orb does nothing (no empty panel)."""
        try:
            if self.has_hud_content():
                self.expand_hud()
        except Exception:  # noqa: BLE001
            pass
        super().enterEvent(event)

    def set_theme(self, name: str):
        try:
            self.visualizer.set_theme(name)
        except Exception:  # noqa: BLE001
            pass

    def set_custom_theme(self, hi: str, mid: str, edge: str):
        try:
            self.visualizer.set_custom_theme(hi, mid, edge)
        except Exception:  # noqa: BLE001
            pass

    def set_muted(self, muted: bool):
        """Forward to the canvas (same contract as the main
        visualizer's set_muted): while muted the mini orb dims,
        stills, and draws its slash badge."""
        try:
            self.visualizer.set_muted(muted is True)
        except Exception:
            pass
        self._refresh_status_text()

    def is_muted(self) -> bool:
        try:
            return self.visualizer.is_muted() is True
        except Exception:  # noqa: BLE001
            return False

    def set_orb_style(self, name: str):
        # Aura-only: the canvas normalises any name to Aura.
        try:
            self.visualizer.set_orb_style(name)
        except Exception:  # noqa: BLE001
            pass

    # P7 (§7 A7/A8): forward the presentation flags and the
    # degrade level to the canvas, mirroring the main orb's
    # contract. The window wiring that calls these on the main
    # orb must call them here too, or the two orbs disagree.
    def set_private_mode(self, on: bool):
        try:
            self.visualizer.set_private_mode(on is True)
        except Exception:
            pass
        self._refresh_status_text()

    def set_reduced_motion(self, reduced: bool):
        try:
            self.visualizer.set_reduced_motion(reduced is True)
        except Exception:
            pass

    def set_degrade_level(self, level: int):
        try:
            self.visualizer.set_degrade_level(level)
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------- status notes
    def flash_status_note(self, note: str, ms: int = 2500):
        try:
            text = _flat_text(note, 160)
            if not text:
                return
            number = _valid_number(ms)
            delay = 2500 if number is None else int(
                max(500, min(30000, number)))
            self._flash_gen = getattr(self, "_flash_gen", 0) + 1
            generation = self._flash_gen
            self._flash_active = True
            self.setToolTip(html.escape("VYUK \u2014 " + text))
            announce("VYUK: " + text, widget=self)

            def _restore(gen=generation):
                if getattr(self, "_flash_gen", None) != gen:
                    return
                self._flash_active = False
                self._refresh_status_text()

            QTimer.singleShot(delay, _restore)
        except Exception:
            pass

    def set_pointer_target(self, target):
        old = getattr(self, "pointer_target", None)
        if target is not None and not isinstance(target, dict):
            target = None
        self.pointer_target = dict(target) if target else None
        if self.pointer_target:
            if self.pointer_target != old:
                title = _flat_text(
                    self.pointer_target.get("title"), 80) or "a window"
                self.flash_status_note("Watching %s" % title)
        elif old:
            self.flash_status_note("No longer watching")

    def set_pointer_candidate(self, candidate):
        if candidate is not None and not isinstance(candidate, dict):
            candidate = None
        self.pointer_candidate = dict(candidate) if candidate else None
        self._pointer_candidate_at = (
            time.monotonic() if self.pointer_candidate else None)

    def _window_under_centre(self):
        """The window under the orb's centre, or None. The orb's
        own rect is excluded, so the point never resolves to the
        orb itself. Never raises — a failed lookup is None, and a
        drag over an unreadable point is a plain move."""
        try:
            centre = self.pos() + QPoint(SIZE // 2, SIZE // 2)
            own = (self.pos().x(), self.pos().y(), SIZE, SIZE)
            if self.window_at_fn is not None:
                found = self.window_at_fn(centre.x(), centre.y())
            else:
                from voice_assistant.core.mini_orb_pointer import (
                    window_at_point as _at)
                found = _at(centre.x(), centre.y(), exclude_rect=own)
            return found if isinstance(found, dict) and found else None
        except Exception:  # noqa: BLE001
            return None

    @staticmethod
    def _same_window(a, b) -> bool:
        """True when two window dicts are the same window: same
        handle when both carry one, else same title + rect."""
        if a is None or b is None:
            return a is b
        if not isinstance(a, dict) or not isinstance(b, dict):
            return False
        ha, hb = a.get("handle"), b.get("handle")

        def _valid_handle(value):
            return (isinstance(value, int)
                    and not isinstance(value, bool) and value != 0) \
                or (isinstance(value, str) and bool(value.strip()))

        if _valid_handle(ha) and _valid_handle(hb):
            return type(ha) is type(hb) and ha == hb
        return (str(a.get("title") or "") == str(b.get("title") or "")
                and (a.get("left"), a.get("top"), a.get("width"),
                     a.get("height"))
                == (b.get("left"), b.get("top"), b.get("width"),
                    b.get("height")))

    def _maybe_pointer_candidate(self):
        """After a drag ends: if the drop landed over a DIFFERENT
        window than the press started over, that is a pointer
        candidate — report it, do NOT arm it. A drop over the same
        window, over the desktop, or over an unreadable point is a
        plain move and reports nothing."""
        try:
            drop_window = self._window_under_centre()
        except Exception:  # noqa: BLE001
            return
        if drop_window is None:
            return
        if self._same_window(self._press_window, drop_window):
            return
        self.set_pointer_candidate(drop_window)
        self._fire_with(self.on_pointer_candidate, drop_window)

    def _fire_with(self, callback, *args):
        """Call one callback with args, if wired — same no-silent-
        failure rule as _fire."""
        if callback is None:
            return
        try:
            callback(*args)
        except Exception as exc:  # noqa: BLE001
            print(f"[MiniOrb] gesture callback failed: {exc!r}")

    # ------------------------------------------------------------- position
    def _screen_rects(self):
        rects = []
        for screen in QGuiApplication.screens():
            geo = screen.availableGeometry()
            rects.append((geo.x(), geo.y(), geo.width(), geo.height()))
        return rects

    def _heal_position(self, *_args):
        try:
            rects = self._screen_rects()
            if not rects:
                return
            pos = (self.pos().x(), self.pos().y())
            width = self.width() if callable(
                getattr(self, "width", None)) else SIZE
            height = self.height() if callable(
                getattr(self, "height", None)) else SIZE
            fraction = _visible_fraction_rect(pos, rects, width, height)
            if fraction >= 0.5 and not (
                    getattr(self, "_hud_expanded", False)
                    and fraction < 1.0):
                return
            healed = _clamp_pos_rect(pos, rects, width, height)
            if healed != pos:
                self.move(QPoint(*healed))
                qsettings_set_noted("mini_orb/pos", self.pos())
        except Exception:
            pass

    def _restore_position(self):
        try:
            self._restore_position_inner()
        except Exception:
            try:
                screen = QGuiApplication.primaryScreen()
                if screen is not None:
                    avail = screen.availableGeometry()
                    self.move(avail.right() - SIZE - 24,
                              avail.bottom() - SIZE - 24)
            except Exception:
                pass

    def _restore_position_inner(self):
        pos = qsettings_get("mini_orb/pos")
        point = None
        if isinstance(pos, QPoint):
            point = pos
        elif hasattr(pos, "x") and hasattr(pos, "y"):
            x = _valid_number(pos.x())
            y = _valid_number(pos.y())
            if x is not None and y is not None:
                point = QPoint(int(x), int(y))
        elif isinstance(pos, (list, tuple)) and len(pos) == 2:
            x = _valid_number(pos[0])
            y = _valid_number(pos[1])
            if x is not None and y is not None:
                point = QPoint(int(x), int(y))
        elif isinstance(pos, dict):
            x = _valid_number(pos.get("x"))
            y = _valid_number(pos.get("y"))
            if x is not None and y is not None:
                point = QPoint(int(x), int(y))
        elif isinstance(pos, str):
            parts = pos.replace(";", ",").split(",")
            if len(parts) == 2:
                try:
                    x = _valid_number(float(parts[0].strip()))
                    y = _valid_number(float(parts[1].strip()))
                except ValueError:
                    x = y = None
                if x is not None and y is not None:
                    point = QPoint(int(x), int(y))
        if point is not None and (
                abs(point.x()) > 100000 or abs(point.y()) > 100000):
            point = None
        if point is not None and self._on_screen(point):
            self.move(point)
            return
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            self.move(
                avail.right() - SIZE - 24,
                avail.bottom() - SIZE - 24,
            )

    def _on_screen(self, pos: QPoint) -> bool:
        try:
            point = (pos.x(), pos.y())
        except Exception:
            return False
        return orb_visible_fraction(
            point, self._screen_rects()) >= 0.5

    # ---------------------------------------------------------------- input
    # Wave 1 (T-05) — one press, four meanings, disambiguated here so
    # no meaning can fire twice: a move past 4 px is a drag (position
    # persists, nothing else fires); a hold past _HOLD_MS without a
    # move is push-to-talk (the orb never moves mid-hold); a quick
    # press-release is a tap, fired only after the double-click
    # interval proves no second press is coming; two quick presses
    # are open, fired on the second press, never as two taps.
    def _fire(self, callback):
        """Call one gesture callback, if wired. A failed action is
        noted, never silent — and never breaks the orb's own event
        handling (a tap whose handler throws must not wedge the
        widget)."""
        if callback is None:
            return
        try:
            callback()
        except Exception as exc:  # noqa: BLE001
            print(f"[MiniOrb] gesture callback failed: {exc!r}")

    def _on_hold_timeout(self):
        """The press outlived _HOLD_MS without moving or releasing:
        push-to-talk. A drag cancels the timer before it fires
        (mouseMoveEvent), so a hold never moves the orb and a drag
        never talks."""
        if (self._press_global is None or self._dragging
                or self._holding or self._double_click_fired):
            return
        self._holding = True
        self._fire(self.on_ptt_press)

    def _on_tap_timeout(self):
        """No second press landed inside the double-click interval:
        the press-release was one tap — talk (or interrupt / stop,
        which the window decides)."""
        self._fire(self.on_click)

    def _fire_double_click(self):
        """Two quick presses: open the main window, once per
        double-click. The tap timer is already stopped by the
        caller, so no talk turn follows."""
        if self._double_click_fired:
            return
        self._double_click_fired = True
        self._fire(self.on_double_click)

    def _cancel_press(self):
        if not hasattr(self, "_hold_timer"):
            return
        was_holding = self._holding
        was_dragging = self._dragging
        self._press_global = None
        self._press_window_pos = None
        self._dragging = False
        self._holding = False
        self._key_press = False
        self._key_id = None
        self._double_click_fired = False
        self._press_window = None
        self._hold_timer.stop()
        self._tap_timer.stop()
        if was_dragging:
            self._hud_pre_expand_pos = None
            self._hud_fit_pending = False
            self._hud_restore_pending = False
            before = self.pos()
            self._heal_position()
            if self.pos() == before:
                qsettings_set_noted("mini_orb/pos", self.pos())
        if was_holding:
            self._fire(self.on_ptt_release)
        if not was_dragging:
            self._apply_hud_pending_position()

    def hideEvent(self, event):  # noqa: N802 (Qt naming)
        self._cancel_press()
        super().hideEvent(event)

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self.update()

    def focusOutEvent(self, event):  # noqa: N802 (Qt naming)
        self._cancel_press()
        super().focusOutEvent(event)
        self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.hasFocus():
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            pen = QPen(QColor(TEAL_TRIPLE[0]))
            pen.setWidth(2)
            painter.setPen(pen)
            painter.drawRoundedRect(
                self.rect().adjusted(1, 1, -2, -2), 14, 14)

    def changeEvent(self, event):  # noqa: N802 (Qt naming)
        super().changeEvent(event)
        try:
            if event.type() == QEvent.Type.ActivationChange \
                    and not self.isActiveWindow():
                self._cancel_press()
        except Exception:
            pass

    def mousePressEvent(self, event):  # noqa: N802 (Qt naming)
        if event.button() == Qt.MouseButton.LeftButton \
                and getattr(self, "_key_press", False):
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            # A press landing while a tap is pending is the second
            # press of a double-click (the synthetic / manual path
            # — real Qt delivers it as mouseDoubleClickEvent
            # instead, handled below; both funnel to
            # _fire_double_click, which fires once). No hold timer:
            # a double-click never talks.
            if self._holding or self._dragging:
                self._cancel_press()
            if self._tap_timer.isActive():
                self._tap_timer.stop()
                self._hold_timer.stop()
                self._press_global = event.globalPosition().toPoint()
                self._press_window_pos = self.pos()
                self._dragging = False
                self._holding = False
                self._key_press = False
                self._key_id = None
                self._double_click_fired = False
                self._fire_double_click()
                event.accept()
                return
            self._press_global = event.globalPosition().toPoint()
            self._press_window_pos = self.pos()
            self._dragging = False
            self._holding = False
            self._double_click_fired = False
            # Wave 2 (P-01): the window under the orb at press time
            # is the drag's "from" side (a failed lookup is None,
            # and the drag is then a plain move).
            self._press_window = self._window_under_centre()
            self._hold_timer.start(_HOLD_MS)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):  # noqa: N802 (Qt naming)
        if event.button() == Qt.MouseButton.LeftButton \
                and getattr(self, "_key_press", False):
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            if self._holding or self._dragging:
                self._cancel_press()
            # Qt delivers the second press of a double-click here,
            # INSTEAD of mousePressEvent. Cancel the pending tap
            # (no talk turn) and the hold timer (no PTT), open the
            # main window now; the release that follows is a no-op.
            self._tap_timer.stop()
            self._hold_timer.stop()
            self._press_global = event.globalPosition().toPoint()
            self._press_window_pos = self.pos()
            self._dragging = False
            self._fire_double_click()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def mouseMoveEvent(self, event):  # noqa: N802 (Qt naming)
        if getattr(self, "_key_press", False):
            event.accept()
            return
        if self._press_global is not None and not (
                event.buttons() & Qt.MouseButton.LeftButton):
            self._cancel_press()
            event.accept()
            return
        if self._press_global is not None:
            if self._holding or self._double_click_fired:
                event.accept()
                return
            delta = event.globalPosition().toPoint() - self._press_global
            if delta.manhattanLength() > _DRAG_THRESHOLD:
                self._dragging = True
                self._hold_timer.stop()
            if self._dragging and self._press_window_pos is not None:
                self.move(self._press_window_pos + delta)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):  # noqa: N802 (Qt naming)
        if getattr(self, "_key_press", False):
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton and self._press_global is not None:
            was_drag = self._dragging
            was_holding = self._holding
            was_double = self._double_click_fired
            self._press_global = None
            self._press_window_pos = None
            self._dragging = False
            self._holding = False
            self._double_click_fired = False
            self._hold_timer.stop()
            event.accept()
            if was_holding:
                self._fire(self.on_ptt_release)
                self._apply_hud_pending_position()
            elif was_double:
                self._apply_hud_pending_position()
            elif was_drag:
                self._hud_pre_expand_pos = None
                self._hud_fit_pending = False
                self._hud_restore_pending = False
                self._heal_position()
                qsettings_set_noted("mini_orb/pos", self.pos())
                # Wave 2 (P-01): a drag that ended over a DIFFERENT
                # window than it started over is a pointer
                # candidate — reported, never armed here. A plain
                # move reports nothing.
                self._maybe_pointer_candidate()
                self._press_window = None
            else:
                self._apply_hud_pending_position()
                self._tap_timer.start(
                    QApplication.doubleClickInterval())
            return
        super().mouseReleaseEvent(event)

    # ------------------------------------------------ Wave 4: context menu
    # C-01–C-03: the right-click menu is built from the real
    # foreground app, read at menu-open time (never cached), with
    # the context rows above the standing rows, plus "Stop" while
    # a chain runs. Unknown app → the generic rows only, never a
    # guessed action. The model lives in core/mini_orb_context
    # (pure); this widget only renders it and fires callbacks.
    # build_context_menu() returns the QMenu WITHOUT exec'ing it,
    # so tests can inspect rows and trigger actions offscreen;
    # contextMenuEvent execs the same menu for real.
    _CONTEXT_ROW_IDS = ("summarise-page", "save-document",
                        "read-aloud", "reflex-start", "reflex-stop",
                        "reflex-status")

    def _menu_model(self):
        """{"foreground", "rows"} for the menu right now — one
        foreground read, one reflex read, one chain read. Never
        raises: a failed read is the generic menu, not a crash
        and not a guessed action."""
        try:
            from voice_assistant.core.mini_orb_context import (
                build_menu as _build, detect_foreground as _detect,
                reflex_state as _reflex_state)
        except Exception:  # noqa: BLE001 — dual-import trap
            try:
                from core.mini_orb_context import (
                    build_menu as _build, detect_foreground as _detect,
                    reflex_state as _reflex_state)
            except Exception:  # noqa: BLE001 — no context module:
                return None  # the caller renders the generic menu
        try:
            fg = _detect(self.foreground_fn)
        except Exception:  # noqa: BLE001 — unreadable is unknown
            fg = {"kind": "unknown", "process": None, "title": "",
                  "game": "", "app": ""}
        try:
            state = _reflex_state(state_fn=self.reflex_state_fn)
        except Exception:  # noqa: BLE001 — unreadable is not running
            state = {"running": False, "game": None}
        try:
            chain = (self.chain_running_fn() is True
                     if self.chain_running_fn is not None else False)
        except Exception:  # noqa: BLE001 — unreadable is not running
            chain = False
        try:
            return _build(chain_running=chain, reflex=state,
                          foreground=fg)
        except Exception:  # noqa: BLE001 — generic menu, not a crash
            return None

    def _menu_callback(self, row_id, foreground):
        """The callback for one menu row id, or None when the row
        is a read-only status row (reflex-status) or has no owner
        yet. Bound late (lambda default args) so each QAction
        keeps its own row."""
        if row_id in self._CONTEXT_ROW_IDS:
            if row_id == "reflex-status" or self.on_context_action is None:
                return None
            return lambda _checked=False, _r=row_id, _f=foreground: (
                self._fire_with(self.on_context_action, _r, _f))
        if row_id == "stop-chain":
            if self.on_stop_chain is None:
                return None
            return lambda _checked=False: self._fire(self.on_stop_chain)
        if row_id == "talk":
            if self.on_talk is None:
                return None
            return lambda _checked=False: self._fire(self.on_talk)
        if row_id == "open":
            if self.on_open_main is None:
                return None
            return lambda _checked=False: self._fire(self.on_open_main)
        if row_id == "connect":
            if self.on_toggle_connect is None:
                return None
            return lambda _checked=False: (
                self._fire(self.on_toggle_connect))
        if row_id == "hide":
            if self.on_hide is None:
                return None
            return lambda _checked=False: self._fire(self.on_hide)
        return None

    def build_context_menu(self):
        """Build the right-click menu from the foreground app at
        open time (C-01/C-03). Order: context rows, Dismiss nudge
        (Wave 5 — only while a nudge waits), pointer rows
        (Wave 2 — "Look here" / "Stop watching"), Stop (only
        while a chain runs), Talk, Open, Connect/Disconnect,
        Hide. A row with no owner still appears (except the
        pointer rows, which need a candidate/target) — a menu row
        that silently does nothing would be worse than one whose
        owner is missing, and the standing rows have always
        behaved that way."""
        menu = QMenu(self)
        model = self._menu_model()
        if not isinstance(model, dict):
            model = {}
        fg = model.get("foreground")
        if not isinstance(fg, dict):
            fg = {}
        rows = model.get("rows")
        if not isinstance(rows, (list, tuple)):
            rows = []
        rows = [r for r in rows if isinstance(r, dict)]
        if not rows:  # no context module: the generic menu, verbatim
            rows = [{"id": "talk", "label": "Talk to VYUK",
                     "enabled": True},
                    {"id": "open", "label": "Open VYUK",
                     "enabled": True},
                    {"id": "connect", "label": "Connect/Disconnect",
                     "enabled": True},
                    {"id": "hide", "label": "Hide mini orb",
                     "enabled": True}]
        context_rows = [r for r in rows
                        if r.get("id") in self._CONTEXT_ROW_IDS]
        standing_rows = [r for r in rows
                         if r.get("id") not in self._CONTEXT_ROW_IDS]
        added = False
        for row in context_rows:
            action = menu.addAction(
                _flat_text(row.get("label"), 120).replace("&", "&&"))
            if row.get("enabled", True) is not True:
                action.setEnabled(False)
            callback = self._menu_callback(str(row.get("id") or ""), fg)
            if callback is not None:
                action.triggered.connect(callback)
            added = True
        # Wave 5 (N-02): the Dismiss row — only while a nudge
        # waits, so the menu never offers to dismiss nothing.
        # It fires on_dismiss_nudge directly (not through
        # _menu_callback): dismiss is a nudge action, not a
        # context/standing row, and its owner is the window.
        nudge_added = False
        if self.nudge_waiting is True:
            act_dismiss = menu.addAction("Dismiss nudge")
            if self.on_dismiss_nudge is not None:
                act_dismiss.triggered.connect(
                    lambda _checked=False: self._fire(
                        self.on_dismiss_nudge))
            nudge_added = True
        # Wave 2 (P-01): the pending candidate gets a confirm row
        # ("Look here") and an armed target gets a clear row — the
        # mouse path to the same confirm the voice path asks for.
        # Neither row exists without a candidate/target, so the menu
        # never offers to watch nothing.
        pointer_added = False
        candidate_at = getattr(self, "_pointer_candidate_at", None)
        if isinstance(self.pointer_candidate, dict) \
                and self.pointer_candidate \
                and candidate_at is not None \
                and not 0.0 <= time.monotonic() - candidate_at <= 30.0:
            self.pointer_candidate = None
            self._pointer_candidate_at = None
        if isinstance(self.pointer_candidate, dict) \
                and self.pointer_candidate:
            title = _flat_text(
                self.pointer_candidate.get("title"), 80) or "this window"
            act_look = menu.addAction(
                "Look here: %s" % title.replace("&", "&&"))
            if self.on_pointer_confirm is not None:
                act_look.triggered.connect(
                    lambda _checked=False: self._fire(
                        self.on_pointer_confirm))
            pointer_added = True
        if isinstance(self.pointer_target, dict) \
                and self.pointer_target:
            title = _flat_text(
                self.pointer_target.get("title"), 80) or "this window"
            act_stop = menu.addAction(
                "Stop watching %s" % title.replace("&", "&&"))
            if self.on_pointer_clear is not None:
                act_stop.triggered.connect(
                    lambda _checked=False: self._fire(
                        self.on_pointer_clear))
            pointer_added = True
        if (added or nudge_added or pointer_added) and standing_rows:
            menu.addSeparator()
        for row in standing_rows:
            action = menu.addAction(
                _flat_text(row.get("label"), 120).replace("&", "&&"))
            if row.get("enabled", True) is not True:
                action.setEnabled(False)
            callback = self._menu_callback(str(row.get("id") or ""), fg)
            if callback is not None:
                action.triggered.connect(callback)
            if str(row.get("id") or "") == "connect":
                menu.addSeparator()
        return menu

    def _open_context_menu(self, global_pos):
        had_focus = self.hasFocus()
        self._cancel_press()
        menu = self.build_context_menu()
        menu.exec(global_pos)
        menu.deleteLater()
        if had_focus and self.isVisible():
            self.setFocus()

    def contextMenuEvent(self, event):  # noqa: N802 (Qt naming)
        self._open_context_menu(event.globalPos())
        event.accept()

    # ------------------------------------------------------- Wave 2: drop
    # D-01: files dropped onto the orb are read by type (the window
    # does the reading — the orb only accepts the drop and hands
    # over local paths). A drop is not a drag: no press is involved,
    # the orb never moves for a drop, and no gesture fires.
    def _drop_paths(self, event):
        mime = event.mimeData()
        paths = []
        seen = set()
        if mime is not None and mime.hasUrls():
            for url in mime.urls():
                local = url.toLocalFile()
                if local and local not in seen:
                    seen.add(local)
                    paths.append(local)
        return paths

    def dragEnterEvent(self, event):
        if getattr(self, "_press_global", None) is not None:
            event.ignore()
            return
        if callable(self.on_drop_files) and self._drop_paths(event):
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dropEvent(self, event):
        if getattr(self, "_press_global", None) is not None:
            event.ignore()
            return
        paths = self._drop_paths(event)
        if paths and callable(self.on_drop_files):
            self._tap_timer.stop()
            event.acceptProposedAction()
            if len(paths) > 50:
                self.flash_status_note(
                    "Reading the first 50 of %d dropped files"
                    % len(paths))
                paths = paths[:50]
            self._fire_with(self.on_drop_files, paths)
            event.accept()
            return
        super().dropEvent(event)

    def keyPressEvent(self, event):  # noqa: N802 (Qt naming)
        arrows = {
            Qt.Key.Key_Left: (-1, 0), Qt.Key.Key_Right: (1, 0),
            Qt.Key.Key_Up: (0, -1), Qt.Key.Key_Down: (0, 1)}
        if event.isAutoRepeat() and event.key() not in arrows:
            event.accept()
            return
        modifiers = event.modifiers()
        plain = not modifiers & (
            Qt.KeyboardModifier.ControlModifier
            | Qt.KeyboardModifier.AltModifier
            | Qt.KeyboardModifier.MetaModifier)
        if event.key() == Qt.Key.Key_Escape and plain:
            self._cancel_press()
            event.accept()
            return
        if not plain:
            super().keyPressEvent(event)
            return
        if event.key() == Qt.Key.Key_Menu or (
                event.key() == Qt.Key.Key_F10
                and modifiers & Qt.KeyboardModifier.ShiftModifier):
            self._open_context_menu(
                self.mapToGlobal(QPoint(SIZE // 2, SIZE // 2)))
            event.accept()
            return
        if event.key() in arrows:
            if self._press_global is None:
                self._tap_timer.stop()
                step = 50 if modifiers & \
                    Qt.KeyboardModifier.ShiftModifier else 10
                dx, dy = arrows[event.key()]
                self._hud_pre_expand_pos = None
                self._hud_fit_pending = False
                self._hud_restore_pending = False
                self.move(self.pos() + QPoint(dx * step, dy * step))
                self._heal_position()
                qsettings_set_noted("mini_orb/pos", self.pos())
            event.accept()
            return
        if event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return,
                           Qt.Key.Key_Enter) and not modifiers & \
                Qt.KeyboardModifier.ShiftModifier:
            if self._press_global is None:
                self._tap_timer.stop()
                self._press_global = self.mapToGlobal(
                    QPoint(SIZE // 2, SIZE // 2))
                self._press_window_pos = self.pos()
                self._dragging = False
                self._holding = False
                self._key_press = True
                self._key_id = event.key()
                self._double_click_fired = False
                self._press_window = self._window_under_centre()
                self._hold_timer.start(_HOLD_MS)
            event.accept()
            return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event):  # noqa: N802 (Qt naming)
        if event.isAutoRepeat():
            event.accept()
            return
        if event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return,
                           Qt.Key.Key_Enter) \
                and getattr(self, "_key_press", False) \
                and event.key() == getattr(self, "_key_id", None):
            was_holding = self._holding
            self._press_global = None
            self._press_window_pos = None
            self._dragging = False
            self._holding = False
            self._key_press = False
            self._key_id = None
            self._double_click_fired = False
            self._press_window = None
            self._hold_timer.stop()
            event.accept()
            self._fire(
                self.on_ptt_release if was_holding else self.on_click)
            self._apply_hud_pending_position()
            return
        super().keyReleaseEvent(event)

    def showEvent(self, event):
        super().showEvent(event)
        try:
            self.raise_()
        except Exception:
            pass
