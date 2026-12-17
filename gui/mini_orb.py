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

import time

from PySide6.QtCore import QPoint, QRect, QSize, Qt, QTimer, QUrl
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


def clamp_orb_pos(pos, rects, size=SIZE):
    if not rects:
        return pos
    px, py = int(pos[0]), int(pos[1])

    def _dist2(rect):
        x, y, w, h = rect
        dx = max(x - px, 0, px + size - (x + w))
        dy = max(y - py, 0, py + size - (y + h))
        return dx * dx + dy * dy

    x, y, w, h = min(rects, key=_dist2)
    cx = min(max(px, x), max(x, x + w - size))
    cy = min(max(py, y), max(y, y + h - size))
    return (cx, cy)


def orb_visible_fraction(pos, rects, size=SIZE):
    px, py = int(pos[0]), int(pos[1])
    pieces = []
    for x, y, w, h in rects:
        left, top = max(px, x), max(py, y)
        right = min(px + size, x + w)
        bottom = min(py + size, y + h)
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
    return min(1.0, visible / float(size * size))


_DRAG_THRESHOLD = 4  # px of movement before a press becomes a drag
_HOLD_MS = 350  # press-and-hold without move -> push-to-talk. Under
# the ~400 ms double-click interval, so two quick presses still read
# as open, never as a hold; a press held this long is a hold, never
# the first half of a double-click.
_MINI_BODY_FRAC = 0.80  # body radius as a fraction of the widget half
_MINI_TICK_S = 0.033  # the mini's nominal tick, for _tick()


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
        try:
            level = int(level)
        except (TypeError, ValueError):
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
        if dt is None:
            step = 1.0 / 60.0
        else:
            try:
                step = float(dt)
            except (TypeError, ValueError):
                step = 1.0 / 60.0
            step = max(0.001, min(0.25, step))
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
            try:
                frac = max(0.0, min(1.0, float(self.hud_progress)))
            except (TypeError, ValueError):
                frac = 0.0
            if frac > 0.0:
                pen = QPen(QColor(TEAL_TRIPLE[0]))
                pen.setWidth(2)
                painter.setPen(pen)
                r = body_r * 1.14
                painter.drawArc(
                    QRect(int(cx - r), int(cy - r), int(2 * r), int(2 * r)),
                    90 * 16, -int(frac * 360 * 16))
        if self.hud_timer_fired:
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
            try:
                frac = max(0.0, min(1.0, float(self.hud_timer_frac)))
            except (TypeError, ValueError):
                frac = 0.0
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
        if self.nudge_waiting:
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
        if self.watching:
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
        try:
            self.target_energy = max(0.0, min(1.0, float(value)))
        except (TypeError, ValueError):
            self.target_energy = 0.0

    @property
    def _breathe(self) -> float:
        """The old mini's breathe phase is the mixin's
        breathe_phase."""
        return self.breathe_phase

    @_breathe.setter
    def _breathe(self, value) -> None:
        try:
            self.breathe_phase = float(value)
        except (TypeError, ValueError):
            self.breathe_phase = 0.0

    @property
    def _energy(self) -> float:
        """The old mini's smoothed energy is the mixin's
        current_energy."""
        return self.current_energy

    @_energy.setter
    def _energy(self, value) -> None:
        try:
            self.current_energy = max(0.0, min(1.0, float(value)))
        except (TypeError, ValueError):
            self.current_energy = 0.0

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
    def set_state(self, status: str):
        """Mirror a session status: forward to the visualizer, and dim
        the whole orb while VYUK is disconnected."""
        status = str(status or "")
        self._state = status.upper()
        # SENSES v5.16 (E31): the tooltip names the state in words.
        try:
            pretty = (self._state.replace("_", " ").title()
                      if self._state else "Unknown")
            self.setToolTip(f"VYUK — {pretty}")
            self.setAccessibleName(f"VYUK mini orb — {pretty}")
        except Exception:  # noqa: BLE001
            pass
        try:
            self.visualizer.set_state(status)
        except Exception:  # noqa: BLE001
            pass
        self._apply_opacity()

    def _apply_opacity(self):
        """Wave 5 (N-04, D-ORB-11): one opacity rule — fullscreen
        dims to 0.3 (and the window stops the pulse while dimmed),
        else disconnected dims to 0.55, else fully opaque. Never
        hides: a hidden stop button is no stop button."""
        try:
            if self._fullscreen_dim:
                self.setWindowOpacity(0.3)
            else:
                self.setWindowOpacity(
                    0.55 if "DISCONNECTED" in self._state else 1.0)
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------- Wave 5: nudge + watch
    # N-01/N-03/N-04: the window drives these from its 1 s
    # refresh; the orb only paints and reports. set_nudge(False)
    # clears the pulse AND the menu's Dismiss row (one flag, so
    # the row can never offer to dismiss nothing); set_watching
    # never arms anything — it only renders the mode the
    # switchboard already holds.
    def set_nudge(self, waiting, label=""):
        """Show (or clear) the amber nudge pulse. ``label`` names
        the first waiting item in the tooltip, allowlisted by the
        caller (core/mini_orb_nudge labels already are)."""
        try:
            was_waiting = bool(getattr(self, "nudge_waiting", False))
            self.nudge_waiting = bool(waiting)
            self.visualizer.nudge_waiting = bool(waiting)
            if waiting and label:
                self.setToolTip("VYUK — something waits: %s"
                                % str(label))
                self.setAccessibleName(
                    "VYUK mini orb — something waits: %s"
                    % str(label))
            elif waiting:
                self.setToolTip("VYUK — something waits, tap to hear")
                self.setAccessibleName(
                    "VYUK mini orb — something waits")
            if waiting and not was_waiting:
                announce(
                    "VYUK: something waits"
                    + (f": {label}" if label else ""),
                    assertive=True, widget=self)
            else:
                self.set_state(self._state)
            self.visualizer.update()
        except Exception:  # noqa: BLE001 — a nudge never breaks the orb
            pass

    def set_watching(self, on):
        """Show (or clear) the watching light: a steady pale ring
        + a tooltip that names the tap meaning. The orb never
        arms watching — this only renders the switchboard state."""
        try:
            self.visualizer.watching = bool(on)
            if on:
                self.setToolTip(
                    "VYUK — watching your screen, tap to stop")
                self.setAccessibleName(
                    "VYUK mini orb — watching your screen")
            else:
                self.set_state(self._state)
            self.visualizer.update()
        except Exception:  # noqa: BLE001 — a light never breaks the orb
            pass

    def set_fullscreen_dim(self, on):
        """Dim to 0.3 for a fullscreen foreground (D-ORB-11),
        restore after. The pulse itself is stopped by the window
        (it clears the nudge while dimmed); this only dims."""
        try:
            self._fullscreen_dim = bool(on)
            self._apply_opacity()
        except Exception:  # noqa: BLE001 — a dim never breaks the orb
            pass

    def set_audio(self, level, bands=None):
        try:
            self.visualizer.update_audio_data(level, bands)
        except Exception:  # noqa: BLE001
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
    def set_hud(self, heard=None, step=None, progress=None,
                timer_label=None, timer_frac=None):
        """One HUD update. ``heard`` = last transcript (user's
        words); ``step`` = current step, one line; ``progress``
        = 0.0–1.0 for the running job, or None when no job runs;
        ``timer_label`` / ``timer_frac`` = the nearest pending
        alarm's countdown label and ring fraction, or None when
        no timer runs. Only the arguments given change — a feed
        that only knows the timer never blanks the last-heard."""
        try:
            if heard is not None:
                self._hud_heard_label.setText(
                    "“%s”" % _hud_line(heard) if _hud_line(heard) else "")
            if step is not None:
                self._hud_step_label.setText(_hud_line(step))
            if timer_label is not None:
                self._hud_timer_label.setText(_hud_line(timer_label))
            if progress is not None:
                try:
                    frac = max(0.0, min(1.0, float(progress)))
                except (TypeError, ValueError):
                    frac = None
                self.visualizer.hud_progress = frac
            else:
                self.visualizer.hud_progress = None
            if timer_frac is not None:
                try:
                    tfrac = max(0.0, min(1.0, float(timer_frac)))
                except (TypeError, ValueError):
                    tfrac = None
                self.visualizer.hud_timer_frac = tfrac
            else:
                self.visualizer.hud_timer_frac = None
            self._hud_has_content = bool(
                self._hud_heard_label.text()
                or self._hud_step_label.text()
                or self._hud_timer_label.text()
                or self.visualizer.hud_progress is not None
                or self.visualizer.hud_timer_frac is not None)
            self._hud_track_job(progress)
            if self._hud_expanded:
                # Fresh content while expanded keeps the glance
                # alive; the 8 s clock restarts from the newest
                # line, and a finished job collapses 8 s after
                # it ends (D-ORB-06/07).
                self._hud_collapse_timer.start(_HUD_SHOW_MS)
            self.visualizer.update()
        except Exception:  # noqa: BLE001 — a HUD update never breaks the orb
            pass

    def _hud_track_job(self, progress):
        """Job timing for the D-ORB-07 auto-expand: the clock
        starts at the first progress below 1.0; a job still
        running 30 s later expands the HUD on its own. A
        finished job (1.0) or a cleared one (None after a job)
        records its end — the collapse timer then counts from
        the end, not from the last paint."""
        now = time.monotonic()
        if progress is None:
            if self._hud_job_started_at is not None \
                    and self._hud_job_ended_at is None:
                self._hud_job_ended_at = now
            return
        try:
            frac = float(progress)
        except (TypeError, ValueError):
            return
        if frac < 1.0:
            if self._hud_job_started_at is None:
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
        """H-02: a timer just fired — pulse the amber ring and
        name the timer in the HUD, then clear the ring. The
        window says it aloud through its own speech path; the
        orb only shows it. The pulse clears itself after 5 s;
        the label stays until the next set_hud."""
        try:
            self.visualizer.hud_timer_frac = None
            self.visualizer.hud_timer_fired = True
            if label:
                self._hud_timer_label.setText(
                    "Timer %s — done" % _hud_line(label))
                self._hud_has_content = True
            self._hud_fired_clear_timer.start(5000)
            self.expand_hud()
            self.visualizer.update()
        except Exception:  # noqa: BLE001 — a fired pulse never breaks the orb
            pass

    def _clear_hud_timer_fired(self):
        try:
            self.visualizer.hud_timer_fired = False
            self.visualizer.update()
        except Exception:  # noqa: BLE001
            pass

    def expand_hud(self):
        """Show the HUD panel (H-01): widen to the expanded
        width, show the panel, start the 8 s collapse clock
        (D-ORB-06). Idempotent — expanding twice restarts the
        clock, never widens twice."""
        try:
            if not self._hud_expanded:
                self._hud_expanded = True
                self.setFixedSize(_HUD_EXPANDED_WIDTH, SIZE)
                self._hud_panel.show()
            self._hud_collapse_timer.start(_HUD_SHOW_MS)
            self.update()
        except Exception:  # noqa: BLE001 — expand never breaks the orb
            pass

    def collapse_hud(self):
        """Hide the HUD panel and return to 92 px. Idempotent."""
        try:
            if not self._hud_expanded:
                return
            self._hud_expanded = False
            self._hud_collapse_timer.stop()
            self._hud_panel.hide()
            self.setFixedSize(SIZE, SIZE)
            self.update()
        except Exception:  # noqa: BLE001 — collapse never breaks the orb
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
            self._hud_has_content = False
            self._hud_job_started_at = None
            self._hud_job_ended_at = None
            self.collapse_hud()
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
            self.visualizer.set_muted(muted)
        except Exception:  # noqa: BLE001
            pass

    def is_muted(self) -> bool:
        try:
            return bool(self.visualizer.is_muted())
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
            self.visualizer.set_private_mode(on)
        except Exception:  # noqa: BLE001
            pass

    def set_reduced_motion(self, reduced: bool):
        try:
            self.visualizer.set_reduced_motion(reduced)
        except Exception:  # noqa: BLE001
            pass

    def set_degrade_level(self, level: int):
        try:
            self.visualizer.set_degrade_level(level)
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------- status notes
    def flash_status_note(self, note: str, ms: int = 2500):
        """Show a one-line note in the tooltip, then restore the
        state tooltip. The stopped / nothing-running confirmations
        ride here (Wave 1, S-01/D-ORB-03): the painted state still
        follows the session, the words are transient."""
        try:
            self.setToolTip(f"VYUK — {note}")
            QTimer.singleShot(max(500, int(ms)),
                              lambda: self.set_state(self._state))
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------- Wave 2: pointer state
    def set_pointer_target(self, target):
        """Arm (or clear, with None) the vision target the window
        confirmed. The orb only stores and shows it — the window
        decides. The tooltip names what is watched."""
        self.pointer_target = dict(target) if target else None
        if self.pointer_target:
            title = self.pointer_target.get("title") or "a window"
            self.flash_status_note("Watching %s" % title)
        else:
            self.flash_status_note("No longer watching")

    def set_pointer_candidate(self, candidate):
        """Record (or clear, with None) the pending drop-over-window
        candidate awaiting the "look here?" confirm."""
        self.pointer_candidate = dict(candidate) if candidate else None

    def _window_under_centre(self):
        """The window under the orb's centre, or None. The orb's
        own rect is excluded, so the point never resolves to the
        orb itself. Never raises — a failed lookup is None, and a
        drag over an unreadable point is a plain move."""
        try:
            centre = self.pos() + QPoint(SIZE // 2, SIZE // 2)
            own = (self.pos().x(), self.pos().y(), SIZE, SIZE)
            if self.window_at_fn is not None:
                return self.window_at_fn(centre.x(), centre.y())
            from voice_assistant.core.mini_orb_pointer import (
                window_at_point as _at)
            return _at(centre.x(), centre.y(), exclude_rect=own)
        except Exception:  # noqa: BLE001
            return None

    @staticmethod
    def _same_window(a, b) -> bool:
        """True when two window dicts are the same window: same
        handle when both carry one, else same title + rect."""
        if a is None or b is None:
            return a is b
        ha, hb = a.get("handle"), b.get("handle")
        if ha is not None and hb is not None:
            return ha == hb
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
            if orb_visible_fraction(pos, rects) >= 0.5:
                return
            healed = clamp_orb_pos(pos, rects)
            self.move(QPoint(*healed))
            qsettings_set_noted("mini_orb/pos", self.pos())
        except Exception:
            pass

    def _restore_position(self):
        pos = qsettings_get("mini_orb/pos")
        if isinstance(pos, QPoint) and self._on_screen(pos):
            self.move(pos)
            return
        # Default: bottom-right of the primary screen's usable area.
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            self.move(
                avail.right() - SIZE - 24,
                avail.bottom() - SIZE - 24,
            )

    def _on_screen(self, pos: QPoint) -> bool:
        """True if a 92px orb at pos is meaningfully on some screen."""
        area = SIZE * SIZE
        visible = 0
        for screen in QGuiApplication.screens():
            geo = screen.availableGeometry()
            inter = geo.intersected(QRect(pos.x(), pos.y(), SIZE, SIZE))
            visible += inter.width() * inter.height()
        return visible >= area // 2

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
        self._press_global = None
        self._press_window_pos = None
        self._dragging = False
        self._holding = False
        self._double_click_fired = False
        self._press_window = None
        self._hold_timer.stop()
        self._tap_timer.stop()
        if was_holding:
            self._fire(self.on_ptt_release)

    def hideEvent(self, event):  # noqa: N802 (Qt naming)
        self._cancel_press()
        super().hideEvent(event)

    def mousePressEvent(self, event):  # noqa: N802 (Qt naming)
        if event.button() == Qt.MouseButton.LeftButton:
            # A press landing while a tap is pending is the second
            # press of a double-click (the synthetic / manual path
            # — real Qt delivers it as mouseDoubleClickEvent
            # instead, handled below; both funnel to
            # _fire_double_click, which fires once). No hold timer:
            # a double-click never talks.
            if self._tap_timer.isActive():
                self._tap_timer.stop()
                self._hold_timer.stop()
                self._press_global = event.globalPosition().toPoint()
                self._press_window_pos = self.pos()
                self._dragging = False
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
        if event.button() == Qt.MouseButton.LeftButton:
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
        if self._press_global is not None and not (
                event.buttons() & Qt.MouseButton.LeftButton):
            self._cancel_press()
            event.accept()
            return
        if self._press_global is not None:
            if self._holding:
                # A hold never moves the orb.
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
                # PTT release ends the turn.
                self._fire(self.on_ptt_release)
            elif was_double:
                # Open already fired on the double-click press.
                pass
            elif was_drag:
                self._heal_position()
                qsettings_set_noted("mini_orb/pos", self.pos())
                # Wave 2 (P-01): a drag that ended over a DIFFERENT
                # window than it started over is a pointer
                # candidate — reported, never armed here. A plain
                # move reports nothing.
                self._maybe_pointer_candidate()
                self._press_window = None
            else:
                # Quick press-release: a tap — unless a second
                # press lands inside the double-click interval.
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
            chain = (bool(self.chain_running_fn())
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
        fg = (model or {}).get("foreground") or {}
        rows = (model or {}).get("rows") or []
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
            action = menu.addAction(str(row.get("label") or ""))
            if not row.get("enabled", True):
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
        if self.nudge_waiting:
            act_dismiss = menu.addAction("Dismiss nudge")
            if self.on_dismiss_nudge is not None:
                act_dismiss.triggered.connect(
                    lambda: self._fire(self.on_dismiss_nudge))
            nudge_added = True
        # Wave 2 (P-01): the pending candidate gets a confirm row
        # ("Look here") and an armed target gets a clear row — the
        # mouse path to the same confirm the voice path asks for.
        # Neither row exists without a candidate/target, so the menu
        # never offers to watch nothing.
        pointer_added = False
        if self.pointer_candidate is not None:
            title = self.pointer_candidate.get("title") or "this window"
            act_look = menu.addAction("Look here: %s" % title)
            if self.on_pointer_confirm is not None:
                act_look.triggered.connect(
                    lambda: self.on_pointer_confirm())
            pointer_added = True
        elif self.pointer_target is not None:
            title = self.pointer_target.get("title") or "this window"
            act_stop = menu.addAction("Stop watching %s" % title)
            if self.on_pointer_clear is not None:
                act_stop.triggered.connect(
                    lambda: self.on_pointer_clear())
            pointer_added = True
        if (added or nudge_added or pointer_added) and standing_rows:
            menu.addSeparator()
        for row in standing_rows:
            action = menu.addAction(str(row.get("label") or ""))
            if not row.get("enabled", True):
                action.setEnabled(False)
            callback = self._menu_callback(str(row.get("id") or ""), fg)
            if callback is not None:
                action.triggered.connect(callback)
            if str(row.get("id") or "") == "connect":
                menu.addSeparator()
        return menu

    def contextMenuEvent(self, event):  # noqa: N802 (Qt naming)
        self._cancel_press()
        menu = self.build_context_menu()
        menu.exec(event.globalPos())
        menu.deleteLater()
        event.accept()

    # ------------------------------------------------------- Wave 2: drop
    # D-01: files dropped onto the orb are read by type (the window
    # does the reading — the orb only accepts the drop and hands
    # over local paths). A drop is not a drag: no press is involved,
    # the orb never moves for a drop, and no gesture fires.
    def dragEnterEvent(self, event):  # noqa: N802 (Qt naming)
        mime = event.mimeData()
        if mime is not None and mime.hasUrls():
            paths = [url.toLocalFile() for url in mime.urls()]
            if any(path for path in paths):
                event.acceptProposedAction()
                return
        super().dragEnterEvent(event)

    def dropEvent(self, event):  # noqa: N802 (Qt naming)
        mime = event.mimeData()
        paths = []
        if mime is not None and mime.hasUrls():
            for url in mime.urls():
                local = url.toLocalFile()
                if local:
                    paths.append(local)
        if paths:
            event.acceptProposedAction()
            self._fire_with(self.on_drop_files, paths)
            event.accept()
            return
        super().dropEvent(event)
