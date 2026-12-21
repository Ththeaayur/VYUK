"""OrbVisualizer state mixin: state/theme/timer/spring/palette.

Split from gui/visualizer.py (GUI split #7, move only). Holds the
widget's state: construction, theme/palette, timers, springs, the
animation frame, and the colour helpers. Paint lives in
visualizer_paint.py; the composed class lives in visualizer.py.
"""

import logging
import math
import random
import time

logger = logging.getLogger(__name__)

from PySide6.QtCore import QTimer
from PySide6.QtGui import QColor

from .style_tokens import (
    ORB_GREY_HI,
    ORB_GREY_LO,
    ORB_GREY_MID,
    ORB_TEAL_BODY,
    ORB_TEAL_CORE,
    ORB_TEAL_DIM_CORE,
    ORB_TEAL_DIM_EDGE,
    ORB_TEAL_DIM_MID,
    ORB_TEAL_RIM,
)
from .motion import (
    ACK_FLARE_DECAY,
    MOTION_CROSSFADE,
    PALETTE_CROSSFADE,
    RIM_BREATH_ATTACK,
    RIM_BREATH_RELEASE,
    SPECTRUM_ATTACK,
    SPECTRUM_RELEASE,
    SPRING_ENERGY_ATTACK,
    SPRING_ENERGY_ATTACK_PAIR,
    SPRING_ENERGY_RELEASE,
    SPRING_ENERGY_RELEASE_PAIR,
    SWELL_DECAY,
    FrameWatchdog,
    orb_state_motion,
)
from .orb_sphere import SphereState
from .visualizer_glass import GlassState


# theme name -> (highlight, mid, edge)
THEMES: dict[str, tuple[str, str, str]] = {
    "Cyan": ("#E6FBFF", "#35D6FF", "#3D8BFF"),
    "Sunset": ("#FFE8D6", "#FF9A7A", "#FF7EB6"),
    "Violet": ("#EFE9FF", "#A78BFA", "#7C8CFF"),
    "Mono": ("#FFFFFF", "#C9CED6", "#8A919C"),
    "Amber": ("#FFF1D6", "#FFB020", "#FF6A00"),
    "Crimson": ("#FFE3E6", "#FF5468", "#FD465A"),
}


def _rgb(hex_color: str) -> list[float]:
    c = QColor(hex_color)
    return [float(c.red()), float(c.green()), float(c.blue())]


# UI Phase 1 — teal orb (ruling 2026-11-24, Aayur; supersedes
# the Aura lock). The orb is teal regardless of the UI theme:
# highlight is the logo's near-white cyan core (239,255,255),
# mid is the reference's measured rim bright cyan-teal
# (ORB_TEAL_RIM), edge is the reference's measured body deep
# teal (ORB_TEAL_BODY). The theme triple still drives the UI
# accent; only the orb wears teal. accent_color() (the mid) is
# what the room glow reads, so the shell wash turns teal with it.
# Phase 10b item 26a: the triples live in style_tokens now.
_TEAL_TRIPLE: tuple[str, str, str] = (
    ORB_TEAL_CORE, ORB_TEAL_RIM, ORB_TEAL_BODY)
# Disconnected keeps a dim teal core (never grey — the grey ball
# reads as dead), the same shape as the old dim-blue triple.
_TEAL_DISCONNECTED: tuple[str, str, str] = (
    ORB_TEAL_DIM_CORE, ORB_TEAL_DIM_MID, ORB_TEAL_DIM_EDGE)


# UI Phase 1 (R5): the private-mode palette — a grey triple, so
# the orb's accents mute and the gold ring goes grey. All three
# channels equal (spread 0): the quiet is total, not a tint.
_PRIVATE_GREY: tuple[list[float], list[float], list[float]] = (
    _rgb(ORB_GREY_HI),
    _rgb(ORB_GREY_MID),
    _rgb(ORB_GREY_LO),
)


class OrbStateMixin:
    """State half of OrbVisualizer (GUI split #7).

    Construction, theme/palette, timers, springs, animation.
    """
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(220, 220)

        self.state = "IDLE"
        self.theme_name = "Cyan"
        # Custom palette override (v5.17): a (highlight, mid, edge)
        # hex triple installed by set_custom_theme(). While set, it
        # replaces THEMES[self.theme_name] at the single palette
        # resolution point (_target_palette); set_theme() clears it.
        self._custom_theme: tuple[str, str, str] | None = None
        self.orb_style = "Aura"

        # ---- v5.43 face: muted + reduced motion --------------------
        # _muted is a presentation flag only: it never rewrites
        # self.state or the stored audio feed, so clearing it
        # restores exactly the behaviour the orb had before.
        # _reduced_motion mirrors ambience.ParticleField's contract
        # (a stored flag, pushed by the main window): it freezes
        # the ambient accumulators in _animate_frame.
        self._muted = False
        self._reduced_motion = False
        # UI Phase 1 (R5): private mode goes quiet — the orb's
        # accents mute to a grey triple (the gold ring goes grey
        # with them). A presentation flag like _muted: it never
        # rewrites self.state, so leaving private mode restores
        # exactly the behaviour the orb had before.
        self._private = False
        # UI Phase 1 §5 (ruling 2026-11-24, Aayur — screenshot
        # sizes): the orb's body diameter in px, set by the
        # window from 19.5% of the window width. 0.0 means
        # unset — the paint falls back to the legacy
        # paint_min * 0.34 body (standalone / mini-orb use).
        self._orb_diameter = 0.0

        # Travelling-dot phase (degrees) for the compact mark's orbit
        # ring, shared with the big orb so state speeds feel identical.
        # Advanced in _animate_frame.
        self._orbit = 0.0


        self.target_energy = 0.0
        self.current_energy = 0.0
        # ---- v5.51 E-1: instant-ack flare ----------------------------
        # An ADDITIVE transient, not a state: ack_flare() sets it to
        # 1.0 and _animate_frame decays it to exactly 0 at
        # ACK_FLARE_DECAY (~the ack wav's 0.20 s). The paint pass
        # reads it as a brief energy/rim lift riding ON TOP of
        # whatever the F6 state machine is doing — the base state,
        # its springs and the stored audio feed are never touched,
        # so state signatures are undisturbed and the flare always
        # fully decays away.
        self._ack_pulse = 0.0
        self.spectrum_bands: list[float] = [0.0] * 16
        self.display_bands: list[float] = [0.0] * 16
        # Shared analyser smoothing: per-bar smoothed amplitudes
        # (always the canonical 48 bars). Bars attack fast and release
        # slowly in _animate_frame — a real analyser feel, no snapping
        # when telemetry delivers fresh band values.
        self._bar_values: list[float] = [0.0] * 48

        # ---- Orb v5.17 Aura state ------------------------------------
        # Crossfaded motion parameters [core brightness, current
        # swirl, core pulse] eased in _animate_frame at the shared
        # rate, plus a spring-driven copy of the voice energy (same
        # attack/release constants as the shared energy spring) and
        # the internal current blobs: [angle deg, orbit radius
        # fraction, deg/frame (sign = direction), blob radius
        # fraction, twinkle phase]. The paint pass only reads them.
        self._aur_mp: list[float] = [0.62, 0.35, 0.25]
        self._aur_energy = 0.0
        self._aur_energy_vel = 0.0
        # B-R1-5: the LerSent liquid-glass state — eased toward the
        # state's glass targets in _animate_frame from the SAME
        # state + smoothed energy the orb already has (never a
        # second state source); the paint pass only reads it.
        self._glass = GlassState()
        # R7-2: the voice-reactive particle sphere — eased in
        # _animate_frame from the SAME smoothed energy the orb
        # already has (never a second energy source); the paint
        # pass only reads it.
        self._sphere = SphereState()
        _aurng = random.Random(23)
        self._aur_blobs = [
            [_aurng.uniform(0, 360), _aurng.uniform(0.26, 0.50),
             _aurng.uniform(0.08, 0.22) * (-1.0 if i % 2 else 1.0),
             _aurng.uniform(0.36, 0.50), _aurng.uniform(0, 6.283)]
            for i in range(4)
        ]
        # ---- v5.44 F6: one signature per state (Aura only) -----------
        # THINKING tightens the currents: _aur_orbit_scale crossfades
        # the blobs' orbit radii toward the state's target (1.0 =
        # the v5.17 spread, ~0.55 = pulled in close) while the swirl
        # target quickens their orbit — same blobs, same language.
        # CONNECTING fires exactly ONE core swell per entry:
        # _aur_swell_phase runs -1 (idle) -> 0..1 over ~150 frames
        # and _aur_swell is its smooth envelope; _aur_swell_count
        # counts entries so the single-swell contract is provable.
        # SPEAKING breathes the fresnel rim on the voice itself:
        # _aur_rim_breath (0..1) tracks the Aura energy spring while
        # speaking and decays back to 0 in every other state — no
        # metronome anywhere. All three are ambient traits: while
        # _ambient_frozen() (muted / reduced motion) their updates
        # hold, exactly like the blob angles themselves.
        self._aur_orbit_scale = 1.0
        self._aur_rim_breath = 0.0
        self._aur_swell = 0.0
        self._aur_swell_phase = -1.0
        self._aur_swell_count = 0
        self._aur_prev_state = self.state

        # ---- Listening ripples (v5.16, all styles) ------------------
        # Expanding rings shed while LISTENING, spawned at a rate set
        # by the mic level (current_energy — the smoothed
        # update_audio_data feed). Each entry is [age 0..1, strength
        # 0..1]; _animate_frame ages/spawns them, the paint pass
        # draws them under the orb body.
        self._ripples: list[list[float]] = []
        self._ripple_clock = 0.0

        self.breathe_phase = 0.0
        self.swirl_phase = 0.0
        self.ripple_phase = 0.0

        # Phase 3: micro-particles drifting inside the sphere
        # (angle, distance fraction, size, speed, twinkle phase)
        _rng = random.Random(7)
        self._particles = [
            (_rng.uniform(0, 6.283), _rng.uniform(0.15, 0.8), _rng.uniform(1.0, 2.4),
             _rng.uniform(0.3, 1.0), _rng.uniform(0, 6.283))
            for _ in range(26)
        ]

        # Interpolated palette (floats) for crossfades. The orb
        # starts AT the teal triple (ruling 2026-11-24) — the
        # crossfade is for state changes, not for a blue-to-teal
        # drift at boot. Starting from the theme triple would
        # leave accent_color() drifting for the first seconds,
        # so a surface that snapshots it (the state line, leg 70)
        # and a later read disagree.
        hi, mid, edge = _TEAL_TRIPLE
        self._cur_hi, self._cur_mid, self._cur_edge = _rgb(hi), _rgb(mid), _rgb(edge)
        self._glow_alpha = 60.0

        # ---- v5.45 F4: power discipline -------------------------
        # _frame_dt_nominal is the legacy 60 fps step: direct
        # _animate_frame() calls (suites, harnesses) keep exactly
        # the pre-F4 motion, while the real timer feeds measured
        # elapsed dt through _on_timer_tick.
        self._frame_dt_nominal = 1.0 / 60.0
        self._last_frame_dt = self._frame_dt_nominal
        self._last_timer_tick: float | None = None
        self._hidden_paused = False
        # v5.51 D-3: frame-time watchdog — fed measured dt from
        # _on_timer_tick only (direct _animate_frame calls from
        # suites/harnesses never feed it, so their motion is the
        # tuned motion, bit for bit).
        self._watchdog = FrameWatchdog()
        # P7 (§7 A8): the degrade ladder's live surface. The
        # watchdog's level is the single decision source for the
        # orb AND (via the listeners below) for the backdrop and
        # the ambience — one ladder, applied everywhere. The
        # level history is the A15 measurement surface: Doctor /
        # diagnostics reads it, so a slow PC produces evidence,
        # not a vibe. Each entry is (monotonic_s, level, ema_ms).
        self._degrade_history: list[tuple[float, int, float | None]] = []
        self._degrade_listeners: list = []
        # P7 (§7 A8): the painted-glow scale for the current
        # watchdog level (1.0 at levels 0-1, 0.5 at levels 2-3) —
        # read by the paint pass; degrade resolution, never
        # presence. The orb itself never freezes: at level 3 the
        # particles freeze, the orb keeps animating.
        self._degrade_glow_scale = 1.0
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._on_timer_tick)
        self.timer.start(self._desired_interval_ms())

    # ------------------------------------------------------------------ API
    def set_state(self, state: str):
        if state is None:
            return
        self.state = state.upper()
        self._apply_timer_rate()

    def set_muted(self, muted: bool):
        """Install / clear the MUTED presentation (v5.43 F2).

        Driven by the main window from the app's mic-mute flag.
        While muted the orb is dimmed and stilled and its energy
        reads ~0 — regardless of the session state — and the mini
        orb's slash badge is drawn over the body. The session state
        itself is NOT rewritten, so unmuting returns the orb to
        exactly its prior state behaviour.
        """
        muted = muted is True
        if muted == self._muted:
            return
        self._muted = muted
        self.update()

    def is_muted(self) -> bool:
        return self._muted

    def set_private_mode(self, on: bool):
        """Install / clear the private-mode presentation (UI P1, R5).

        Driven by the main window from the app's private-mode
        flag. While private the orb is grey — accents muted, the
        gold ring grey — regardless of the session state. The
        palette is SNAPPED to the grey triple immediately: the
        crossfade alone cannot converge within one processEvents,
        and a single frame must already read quiet. Clearing it
        returns the orb to its prior palette (the crossfade
        carries it back).
        """
        on = on is True
        if on == self._private:
            return
        self._private = on
        if on:
            grey_hi, grey_mid, grey_edge = _PRIVATE_GREY
            self._cur_hi = list(grey_hi)
            self._cur_mid = list(grey_mid)
            self._cur_edge = list(grey_edge)
        self.update()

    def is_private_mode(self) -> bool:
        return self._private

    def set_reduced_motion(self, reduced: bool):
        """Honour the reduced-motion setting (v5.43 F5) — the same
        contract as ambience.ParticleField.set_reduced_motion: a
        stored flag the main window pushes from its
        ``motion/reduced`` gate. While set, the ambient rotation /
        swirl / current phases freeze; the energy-driven core and
        the palette state changes keep working."""
        reduced = reduced is True
        if reduced == self._reduced_motion:
            return
        self._reduced_motion = reduced
        # v5.51 D-3: reduced motion caps the watchdog's quality —
        # it may never step back up above the reduced-rate tier
        # while reduced motion holds.
        self._watchdog.set_reduced_motion(reduced)
        self.update()  # one frame in the new mode

    def is_reduced_motion(self) -> bool:
        return self._reduced_motion

    def _ambient_frozen(self) -> bool:
        """True when ambient motion must hold still: muted (F2 —
        stilled) or reduced motion (F5 — frozen phases)."""
        return self._muted or self._reduced_motion

    def set_theme(self, theme_name: str):
        if theme_name in THEMES:
            self.theme_name = theme_name
            # A named palette stays exact: choosing one retires any
            # custom override.
            self._custom_theme = None
        else:
            # An unknown name used to be silently ignored, leaving
            # the orb on the previous theme with no trace.
            logger.warning("visualizer: unknown theme %r; keeping %r",
                           theme_name, self.theme_name)

    def set_custom_theme(self, hi: str, mid: str, edge: str):
        """Install a custom palette triple (highlight, mid, edge).

        Wins over THEMES[self.theme_name] wherever the palette
        resolves (_target_palette), so the crossfade eases toward
        it exactly like a theme change. All three values must be
        colours QColor accepts (hex strings, or QColor objects);
        if any is invalid the call is ignored and the current
        palette — named or custom — is left untouched. Cleared by
        the next set_theme().
        """
        triple = []
        for value in (hi, mid, edge):
            if not isinstance(value, (str, QColor)):
                return
            col = QColor(value)
            if not col.isValid():
                return
            triple.append(col.name())
        self._custom_theme = (triple[0], triple[1], triple[2])

    def set_orb_style(self, style: str):
        # Aura-only (owner decision 2026-11-01): any requested style
        # resolves to Aura, so a saved Apex/Reactor/unknown value can
        # never re-select a deleted style at runtime.
        self.orb_style = "Aura"

    def ack_flare(self):
        """v5.51 (E-1/X-3): the instant-acknowledgement flare.

        A synchronous, additive pulse input — deliberately NOT
        update_audio_data: that is the live analyser feed (its
        stored target is overwritten by real audio and zeroed
        under mute), so a receipt transient parked there would
        corrupt the feed and never decay on its own. This pulse
        lives beside the feed, is spent by _animate_frame's decay,
        and leaves every state signature exactly as it was."""
        self._ack_pulse = 1.0
        self.update()

    @property
    def ack_pulse(self) -> float:
        """The live ack-flare pulse, 1.0 at receipt decaying to 0."""
        return self._ack_pulse

    def update_audio_data(self, energy: float, bands=None):
        if energy is None:
            return
        self.target_energy = max(0.0, min(energy, 1.0))
        if bands and len(bands) >= 16:
            self.spectrum_bands = list(bands[:16])

    def accent_color(self) -> QColor:
        """Current (crossfaded) mid colour — used for the window's ambient glow."""
        return QColor(int(self._cur_mid[0]), int(self._cur_mid[1]), int(self._cur_mid[2]))

    # ------------------------------------------------- v5.45 F4 helpers
    def _desired_interval_ms(self) -> int:
        """Adaptive rate: ~20 fps while IDLE / DISCONNECTED (a slow
        breathe does not need 30 — Fix 6, 2026-11-05: the breathe
        is dt-corrected in _animate_frame, so the motion is
        identical, just fewer frames; lab: orb ~1.4 ms/frame, so
        idle falls from ~4.5% to ~2.8% of one core), ~60 fps in
        live states."""
        return 50 if self._is("IDLE", "DISCONNECTED") else 16

    def frame_report(self):
        """Fix 6: the GUI-thread responsiveness read for the
        briefing line — {"ema_ms": float|None, "quality": str}
        from the frame watchdog, or None when there is no
        watchdog. ema_ms is None until frames have been fed."""
        wd = getattr(self, "_watchdog", None)
        if wd is None:
            return None
        return {"ema_ms": wd.ema_ms, "quality": wd.quality}

    # ------------------------------------------------- P7 degrade ladder
    @property
    def degrade_level(self) -> int:
        """The watchdog's effective degrade level (0-3, §7 A8)."""
        return self._watchdog.level

    def degrade_policy(self) -> dict:
        """The ladder entry for the current level, from the single
        policy owner (gui/design_system/motion.degrade_policy)."""
        from .design_system.motion import degrade_policy as _policy
        return _policy(self.degrade_level)

    def add_degrade_listener(self, fn) -> None:
        """Register fn(level) — called on every watchdog level
        change, so the window can push the same level to the
        backdrop and the ambience (one ladder, applied
        everywhere). A failing listener is noted, never fatal."""
        if callable(fn) and fn not in self._degrade_listeners:
            self._degrade_listeners.append(fn)

    def remove_degrade_listener(self, fn) -> None:
        try:
            self._degrade_listeners.remove(fn)
        except ValueError:
            pass

    def degrade_history(self) -> list:
        """Level transitions so far: [(monotonic_s, level, ema_ms)].

        The A15 measurement surface — Doctor/diagnostics reads
        it; bounded to the last 64 entries."""
        return list(self._degrade_history)

    def _note_degrade_level(self, level: int) -> None:
        """Record a level change + notify listeners (P7 §7 A8)."""
        self._degrade_history.append(
            (time.monotonic(), int(level), self._watchdog.ema_ms))
        del self._degrade_history[:-64]
        self._degrade_glow_scale = self._watchdog.glow_scale()
        for fn in list(self._degrade_listeners):
            try:
                fn(int(level))
            except Exception as exc:  # noqa: BLE001 — never break paint
                print(f"[VYUK] degrade listener failed: {exc!r}")

    def _apply_timer_rate(self):
        try:
            # v5.51 D-3: the watchdog's reduced-rate tier doubles
            # the interval (60 fps toward 30 on the live rate).
            want = (self._desired_interval_ms()
                    * self._watchdog.interval_factor())
            if self.timer.interval() != want:
                self.timer.setInterval(want)
        except Exception:  # noqa: BLE001 — pre-timer construction
            pass

    def _on_timer_tick(self):
        now = time.monotonic()
        if self._last_timer_tick is None:
            dt = self.timer.interval() / 1000.0
        else:
            dt = now - self._last_timer_tick
        self._last_timer_tick = now
        # P7 (§7 A8): the watchdog is fed the RAW lateness (capped
        # at 1 s) while the animation step below is clamped to
        # 0.10 s so a stall cannot teleport the springs. Feeding
        # the clamped dt would make level 3 unreachable: the
        # level-2 down threshold is 1.8 x 64 ms = 115.2 ms, above
        # the 100 ms clamp. A single huge sample cannot step the
        # ladder down on its own — the 10-consecutive rule still
        # guards that; only sustained lateness steps down.
        raw_dt_ms = max(1.0, min(1000.0, dt * 1000.0))
        dt = max(0.001, min(0.10, dt))
        # v5.51 D-3: judge this frame against the cadence actually
        # running (the state's adaptive interval TIMES the
        # watchdog's interval factor), then let a level change
        # retime the timer for the NEXT frame.
        # P7 (§7 A8) ratchet fix: the target used to be the level-0
        # interval (16 ms live) at every level — but a degraded
        # timer fires every 32/64 ms by design, so its own ticks
        # read as permanent overrun (EMA > 1.8x16) and the ladder
        # could step down but never back up. Judging lateness
        # against the effective cadence restores the hysteresis:
        # at level 1 a 32 ms tick is on-cadence (up-run counts),
        # a 60 ms tick is overrun (down-run counts).
        before = self._watchdog.level
        self._watchdog.set_target_ms(
            self._desired_interval_ms() * self._watchdog.interval_factor())
        self._watchdog.feed(raw_dt_ms)
        if self._watchdog.level != before:
            # P7 (§7 A8): record the transition, update the glow
            # scale, and push the level to the backdrop/ambience
            # listeners — one ladder, applied everywhere.
            self._note_degrade_level(self._watchdog.level)
            self._apply_timer_rate()
        self._animate_frame(dt=dt)
        self.update()
        # P7 (§7 A7/A15): schedule this frame's repaint. The timer
        # used to advance state and never call update() — the orb
        # only repainted when an overlapping sibling (the Particle-
        # Field, ~30 fps) repainted over it, so with particles OFF
        # the orb froze entirely (0 paints in 3 s, measured
        # offscreen 2026-12-05) and its repaint rate was the
        # field's, not the watchdog's. The orb is the heartbeat:
        # it drives its own repaints at the watchdog-controlled
        # rate. Qt coalesces this with the field's overlapping
        # repaint into one paint per frame, so there is no double
        # cost in the hero. Direct _animate_frame() calls (tests /
        # harnesses) still paint nothing — only the live timer
        # schedules repaints.

    def hideEvent(self, event):  # noqa: N802 (Qt naming)
        super().hideEvent(event)
        # F4: no painting a hidden orb — the mini orb is the
        # visible face while the main window is hidden.
        if self.timer.isActive():
            self._hidden_paused = True
            self.timer.stop()

    def showEvent(self, event):  # noqa: N802 (Qt naming)
        super().showEvent(event)
        if getattr(self, "_static", False):
            return
        if self._hidden_paused:
            self._hidden_paused = False
            self._last_timer_tick = None
            self.timer.start(self._desired_interval_ms())
        elif not self.timer.isActive():
            self._last_timer_tick = None
            self.timer.start(self._desired_interval_ms())

    @staticmethod
    def _dt_k(k_frame: float, s: float) -> float:
        """Per-frame smoothing factor -> dt-correct equivalent.

        Applying (1-k) retention s times in a row must equal one
        step at the new rate: k_dt = 1 - (1-k)**s, where s is the
        step length in legacy 60 fps frames. Exact at s == 1."""
        if s == 1.0:
            return k_frame
        return 1.0 - (1.0 - k_frame) ** s

    @staticmethod
    def _spring_step(val: float, vel: float, target: float,
                     stiff: float, damp: float):
        """One semi-implicit spring step in frame units. damp is the
        per-frame velocity retention; paired with stiff it lands near
        critically damped — quick to arrive, no ringing."""
        vel = (vel + (target - val) * stiff) * damp
        return val + vel, vel

    @classmethod
    def _spring_step_dt(cls, val, vel, target, stiff, damp, s):
        """_spring_step integrated over s legacy frames.

        Whole frames replay the exact legacy step (so a 30 fps
        step of s == 2 lands bit-close to two 60 fps steps); a
        fractional remainder uses the scaled first-order step."""
        if s == 1.0:
            return cls._spring_step(val, vel, target, stiff, damp)
        remaining = float(s)
        while remaining > 1e-9:
            step = min(1.0, remaining)
            if step == 1.0:
                val, vel = cls._spring_step(val, vel, target, stiff, damp)
            else:
                vel = (vel + (target - val) * stiff * step) * (damp ** step)
                val = val + vel * step
            remaining -= step
        return val, vel

    def _spring_s(self, s: float) -> float:
        """The step the springs integrate over: at watchdog
        level 2 (v5.51 D-3) springs run at the documented slow
        factor; at every other level this is s itself, unchanged."""
        factor = self._watchdog.spring_factor()
        return s if factor == 1.0 else s * factor

    # ------------------------------------------------------------- internal
    def _is(self, *names) -> bool:
        return any(n in self.state for n in names)

    def _target_palette(self):
        # P1 (§3.8, D-ORB): the orb follows the theme. The triple
        # resolves in exactly ONE place — gui/orb_palette.
        # orb_triple(theme_name, state) — no hidden teal override
        # here. The default look is unchanged by construction:
        # orb_triple("Cyan") IS the teal triple. A custom triple
        # (set_custom_theme) still wins over the named theme.
        from .orb_palette import orb_triple as _orb_triple

        if getattr(self, "_private", False):
            grey_hi, grey_mid, grey_edge = _orb_triple(None, "PRIVATE")
            return (_rgb(grey_hi), _rgb(grey_mid), _rgb(grey_edge), 16.0)
        if self._muted:
            hi, mid, edge = _orb_triple(None, "MUTED")
            return _rgb(hi), _rgb(mid), _rgb(edge), 16.0
        if self._is("ERROR"):
            hi, mid, edge = _orb_triple(None, "ERROR")
            return _rgb(hi), _rgb(mid), _rgb(edge), 40.0
        if self._is("DISCONNECTED"):
            hi, mid, edge = _orb_triple(None, "DISCONNECTED")
            return _rgb(hi), _rgb(mid), _rgb(edge), 22.0
        if getattr(self, "_custom_theme", None):
            hi, mid, edge = self._custom_theme
            hi_l, mid_l, edge_l = _rgb(hi), _rgb(mid), _rgb(edge)
            if self._is("THINKING"):
                violet = _rgb("#A78BFA")
                mid_l = [(a + b) / 2 for a, b in zip(mid_l, violet)]
            return hi_l, mid_l, edge_l, 65.0 if self._is("THINKING") else 60.0
        hi, mid, edge = _orb_triple(self.theme_name, self.state)
        return (_rgb(hi), _rgb(mid), _rgb(edge),
                65.0 if self._is("THINKING") else 60.0)

    def _resolve_theme_triple(self) -> tuple[str, str, str]:
        """The palette triple for the normal path: the custom
        triple installed by set_custom_theme() if one is set,
        else THEMES[self.theme_name], else the "Cyan" default."""
        if self._custom_theme is not None:
            return self._custom_theme
        return THEMES.get(self.theme_name, THEMES["Cyan"])

    @staticmethod
    def _lerp(cur: list[float], target: list[float], k: float) -> list[float]:
        return [c + (t - c) * k for c, t in zip(cur, target)]

    def _animate_frame(self, dt: float | None = None):
        # v5.45 F4: dt-driven. dt is seconds since the previous
        # frame; None means one legacy 60 fps step (direct calls).
        # s is the step in legacy frames — every rate / phase /
        # easing below is expressed through s (or _dt_k / the dt
        # spring), so equal wall-times land on equal states at
        # any frame rate.
        if dt is None:
            dt = self._frame_dt_nominal
        try:
            dt = float(dt)
        except Exception:  # noqa: BLE001
            dt = self._frame_dt_nominal
        dt = max(0.0, min(0.25, dt))
        if dt == 0.0:
            return
        s = dt * 60.0
        self._last_frame_dt = dt
        # v5.51 E-1: spend the ack flare. It decays in EVERY state
        # and even while ambient motion is frozen — a receipt cue
        # must be brief and must always fully decay, never park.
        if self._ack_pulse > 0.0:
            self._ack_pulse += (0.0 - self._ack_pulse) * \
                self._dt_k(ACK_FLARE_DECAY, s)
            if self._ack_pulse < 0.01:
                self._ack_pulse = 0.0
        # v5.43 F2/F5: one freeze flag for every ambient accumulator
        # below. Muted also zeroes the energy FEED for this frame —
        # the stored target_energy / spectrum_bands are left exactly
        # as update_audio_data delivered them, so unmuting resumes
        # the feed with no state to repair.
        frozen = self._ambient_frozen()
        feed_energy = 0.0 if self._muted else self.target_energy
        # Asymmetric smoothing throughout: fast attack, graceful
        # release — values rise quickly toward louder targets and fall
        # back slowly, like a real analyser / a breathing core pulse.
        e_k = self._dt_k(SPRING_ENERGY_ATTACK if feed_energy > self.current_energy else SPRING_ENERGY_RELEASE, s)
        self.current_energy += (feed_energy - self.current_energy) * e_k
        for i in range(16):
            t = 0.0 if self._muted else (
                self.spectrum_bands[i] if i < len(self.spectrum_bands) else 0.0)
            cur = self.display_bands[i]
            k = self._dt_k(SPECTRUM_ATTACK if t > cur else SPECTRUM_RELEASE, s)
            self.display_bands[i] = cur + (t - cur) * k

        # Shared analyser smoothing: advance the 48 per-bar values toward their
        # targets (cyclic linear interpolation over the display bands,
        # the same mapping the paint pass used to do inline) with the
        # same fast-attack / slow-release rates.
        nb = len(self.display_bands) or 16
        for i in range(48):
            pos = i * nb / 48.0
            i0 = int(pos) % nb
            i1 = (i0 + 1) % nb
            frac = pos - int(pos)
            target = (self.display_bands[i0] * (1 - frac)
                      + self.display_bands[i1] * frac)
            cur = self._bar_values[i]
            k = self._dt_k(SPECTRUM_ATTACK if target > cur else SPECTRUM_RELEASE, s)
            self._bar_values[i] = cur + (target - cur) * k

        t_hi, t_mid, t_edge, t_glow = self._target_palette()
        _pk = self._dt_k(PALETTE_CROSSFADE, s)
        self._cur_hi = self._lerp(self._cur_hi, t_hi, _pk)
        self._cur_mid = self._lerp(self._cur_mid, t_mid, _pk)
        self._cur_edge = self._lerp(self._cur_edge, t_edge, _pk)
        self._glow_alpha += (t_glow - self._glow_alpha) * _pk

        # P7 (§7 A7): one behaviour per state — the rates come from
        # gui.motion.orb_state_motion, the same table the mini orb
        # reads, so the state reads identically at every size. s is
        # the step in legacy 60 fps frames, so a per-second rate
        # advances rate/60 per frame-step. The numbers are the
        # v5.51 per-frame values expressed per second — the motion
        # itself is unchanged.
        _orbit_rate, _breathe_rate, _swirl_rate = orb_state_motion(
            self.state)
        if not frozen:
            self.breathe_phase += _breathe_rate / 60.0 * s
            if self._is("SPEAKING"):
                self.ripple_phase = (self.ripple_phase + 0.012 * s) % 1.0
            self.swirl_phase += _swirl_rate / 60.0 * s

        # Travelling-dot phase: the table's orbit rate, advanced
        # over the same step — 0.55 * speed * s at 60 fps IS
        # orbit_rate/60 * s (speed = orbit_rate/33). THINKING
        # quickens it 3x, DISCONNECTED and ERROR crawl; SPEAKING
        # rides the voice; CONNECTING is eager; LISTENING is calm.
        if not frozen:
            self._orbit = (self._orbit + _orbit_rate / 60.0 * s) % 360.0

        # ---- Orb v5.17 Aura: crossfaded motion + energy spring -------
        # Parameters ease toward the state's targets at k=0.05/frame,
        # the current blobs orbit at the eased swirl rate, and the core
        # energy is a spring (fast attack, eased release) fed by the
        # shared voice level.
        a_bright_t, a_swirl_t, a_pulse_t, a_orbit_t = \
            self._aur_motion_targets()
        amp = self._aur_mp
        for i, t in enumerate((a_bright_t, a_swirl_t, a_pulse_t)):
            amp[i] += (t - amp[i]) * self._dt_k(MOTION_CROSSFADE, s)
        # B-R1-5: the LerSent glass eases toward the same state's
        # targets at the same rate, from the same smoothed energy
        # (the audio lift rides the targets, so silence eases the
        # glass back to base). The phase freezes with the ambient
        # motion (reduced-motion contract); the state-driven
        # parameters keep easing, exactly like the currents.
        self._glass.advance(self.state, self._aur_energy, s,
                            frozen=frozen)
        # R7-2: the sphere turns slowly and eases its swell toward
        # the same smoothed energy — silence settles it back.
        self._sphere.advance(dt, self.current_energy, frozen=frozen)
        # F6 CONNECTING entry: exactly one swell per entry. The
        # trigger registers even while frozen (so the count stays
        # honest and the swell is still owed); only its advance
        # below is motion, and that holds while frozen.
        if self._is("CONNECTING") and "CONNECTING" not in \
                self._aur_prev_state:
            self._aur_swell_phase = 0.0
            self._aur_swell_count += 1
        self._aur_prev_state = self.state
        if not frozen:
            # Aura's internal currents are the ambient motion F2/F5
            # still — the energy spring below keeps running.
            for blob in self._aur_blobs:
                blob[0] = (blob[0] + blob[2] * (0.30 + amp[1]) * s) % 360.0
            # F6 THINKING tighten: the orbit radii ease toward the
            # state's scale at the same crossfade rate as _aur_mp —
            # the currents draw in (or relax back out) over ~600 ms,
            # never snapping.
            self._aur_orbit_scale += \
                (a_orbit_t - self._aur_orbit_scale) * self._dt_k(MOTION_CROSSFADE, s)
            # F6 CONNECTING swell: one slow brightening wave, ~150
            # frames up and back down on a sine envelope. Leaving
            # CONNECTING early retires the wave to the decay branch
            # below — it fades, it never cuts or repeats.
            if self._aur_swell_phase >= 0.0 and self._is("CONNECTING"):
                self._aur_swell_phase += (1.0 / 150.0) * s
                if self._aur_swell_phase >= 1.0:
                    self._aur_swell_phase = -1.0
                    self._aur_swell = 0.0
                else:
                    self._aur_swell = math.sin(
                        math.pi * self._aur_swell_phase) ** 1.3
            elif self._aur_swell > 0.0:
                self._aur_swell_phase = -1.0
                self._aur_swell += (0.0 - self._aur_swell) * self._dt_k(SWELL_DECAY, s)
                if self._aur_swell < 0.01:
                    self._aur_swell = 0.0
        tgt = self.current_energy
        if tgt > self._aur_energy:
            self._aur_energy, self._aur_energy_vel = self._spring_step_dt(
                self._aur_energy, self._aur_energy_vel, tgt, *SPRING_ENERGY_ATTACK_PAIR, self._spring_s(s))
        else:
            self._aur_energy, self._aur_energy_vel = self._spring_step_dt(
                self._aur_energy, self._aur_energy_vel, tgt, *SPRING_ENERGY_RELEASE_PAIR, self._spring_s(s))
        self._aur_energy = max(-0.05, min(1.20, self._aur_energy))
        if not frozen:
            # F6 SPEAKING rim breath: follows the energy spring
            # itself (fast in on a louder voice, slower out as it
            # falls) while speaking; in every other state the target
            # is 0 and the rim settles back to its v5.17 rest.
            rim_tgt = max(0.0, min(1.0, self._aur_energy)) \
                if self._is("SPEAKING") else 0.0
            rim_k = self._dt_k(RIM_BREATH_ATTACK if rim_tgt > self._aur_rim_breath else RIM_BREATH_RELEASE, s)
            self._aur_rim_breath += \
                (rim_tgt - self._aur_rim_breath) * rim_k

    def _colors(self):
        hi = QColor(int(self._cur_hi[0]), int(self._cur_hi[1]), int(self._cur_hi[2]))
        mid = QColor(int(self._cur_mid[0]), int(self._cur_mid[1]), int(self._cur_mid[2]))
        edge = QColor(int(self._cur_edge[0]), int(self._cur_edge[1]), int(self._cur_edge[2]))
        return hi, mid, edge
