"""VYUK motion vocabulary + frame-time watchdog (v5.51 F-3 / D-3).

F-3 — ONE home for the spring / easing vocabulary
--------------------------------------------------
Before v5.51 the motion constants lived as literals scattered
through the painters and window mixins: the same ``0.40`` attack
in the visualizer and the mini orb, ``OutCubic`` re-spelled at
every animation site, durations (120 / 180 / 220 / 400 / 450 /
720 / 760 ms) re-typed per call. This module names them once:

  * Smoothing factors are per-legacy-frame factors — the value
    fed to ``OrbVisualizer._dt_k(k, s)`` (or applied raw in the
    mini orb's fixed-step tick). They are NOT durations.
  * Spring pairs are ``(stiff, damp)`` for ``_spring_step`` /
    ``_spring_step_dt``: stiff is the per-frame pull toward the
    target, damp the per-frame velocity retention.
  * Easing presets are ``QEasingCurve.Type`` members, applied via
    ``anim.setEasingCurve(EASE_*)``.
  * Durations are milliseconds for ``QPropertyAnimation``.

The numeric values are Aura's, extracted verbatim from
gui/visualizer.py (the canonical painter) at v5.50 — F-3 is a
vocabulary unification, NOT a retune: every routed site keeps the
exact number it had, now spelled through this module. The only
values that changed anywhere are the documented adoptions in the
v5.51 F-3 report (ad-hoc literals with no vocabulary equivalent,
moved to the NEAREST vocabulary value).

D-3 — FrameWatchdog
-------------------
A small pure decision class (no Qt state, no timers): feed it
frame dt samples in milliseconds and it decides a quality level
for the orb renderer.

  level 0 — full quality: repaint at the renderer's adaptive
            rate (60 fps live / 30 fps idle), springs unscaled.
  level 1 — reduced repaint: the interval is multiplied by
            ``interval_factor`` (2 — 60 fps toward 30 fps).
  level 2 — reduced repaint AND slowed springs: spring steps are
            integrated with ``spring_factor`` (0.6) of the step,
            so surges settle lazier under sustained load; the
            glow radius / particle size are halved as well.
  level 3 — sustained severe load only: as level 2, plus the
            ambient particles freeze as a static painted
            backdrop (``freeze_particles``). The orb itself NEVER
            freezes while the app is alive — it is the heartbeat.

  P7 (§7 A8): the level meanings above ARE the degrade ladder
  owned by ``gui/design_system/motion.py`` (``DEGRADE_LEVELS`` /
  ``degrade_policy``) — this class is the decision engine, that
  module is the single policy definition. The knobs below
  (``interval_factor``, ``spring_factor``, ``glow_scale``,
  ``particle_factor``, ``freeze_particles``) mirror
  ``degrade_policy(level)`` exactly; a test pins the agreement
  at every level, so the two can never drift apart silently.

Thresholds (documented, hysteresis by construction):
  * dt is tracked as an EMA (alpha 0.15) against the live target
    interval (``target_ms``, 16 ms for the 60 fps rate).
  * The caller sets ``target_ms`` to the EFFECTIVE cadence — the
    state's interval times the current ``interval_factor`` (the
    orb's ``_on_timer_tick`` does this). Judging against the
    level-0 interval at every level would be a ratchet: a
    degraded timer fires every 32/64 ms by design, so its own
    ticks would read as permanent overrun and the ladder could
    never step back up (P7 fix, 2026-12-05).
  * Step DOWN when the EMA exceeds ``DOWN_FACTOR`` (1.8x) of the
    target for ``DOWN_SAMPLES`` (10) consecutive samples.
  * Step UP only when the EMA falls below ``UP_FACTOR`` (1.15x)
    of the target for ``UP_SAMPLES`` (45) consecutive samples —
    the up threshold sits far below the down threshold and needs
    a much longer run, so a borderline stream (EMA hovering
    between the thresholds, or alternating good/bad frames)
    resets both counters and cannot oscillate the level.
  * One step at a time, with a ``COOLDOWN_SAMPLES`` (30) pause
    between steps, so recovery from level 2 visibly passes
    through level 1.
  * Reduced motion: ``set_reduced_motion(True)`` installs a
    quality ceiling — the effective level never drops below 1
    (quality never rises above the reduced-rate tier) while it
    is set, whatever the samples say. Clearing it lets the
    watchdog earn its way back to level 0 by the normal up-rule.
"""

from PySide6.QtCore import QEasingCurve

# ------------------------------------------------------------- smoothing
# Per-legacy-frame smoothing factors (see header). The energy
# pair is the Aura analyser feel: fast attack, graceful
# release — values rise quickly toward louder targets and fall
# back slowly.
SPRING_ENERGY_ATTACK = 0.40    # energy feed, rising (visualizer + mini orb)
SPRING_ENERGY_RELEASE = 0.12   # energy feed, falling
SPECTRUM_ATTACK = 0.45         # spectrum bands / EQ bars, rising
SPECTRUM_RELEASE = 0.18        # spectrum bands / EQ bars, falling
PALETTE_CROSSFADE = 0.06       # palette colours toward their targets
MOTION_CROSSFADE = 0.05        # per-state motion params (all orb styles),
                               # the Aura orbit-scale tighten, mini currents
SWELL_DECAY = 0.10             # F6 connecting swell, early-exit decay
ACK_FLARE_DECAY = 0.22         # v5.51 E-1 ack flare: per-frame decay of the
                               # visualizer's additive receipt pulse —
                               # (1-0.22)^12 ~= 0.05, so the flare lives
                               # ~12 legacy frames ~= the ack wav's 0.20 s
RIM_BREATH_ATTACK = 0.20       # F6 speaking rim breath, rising
RIM_BREATH_RELEASE = 0.09      # F6 speaking rim breath, falling

# ------------------------------------------------------------- springs
# (stiff, damp) pairs for _spring_step / _spring_step_dt.
SPRING_ENERGY_ATTACK_PAIR = (0.30, 0.58)    # energy spring, target above value
SPRING_ENERGY_RELEASE_PAIR = (0.05, 0.84)   # energy spring, target below value
SPRING_SCALE_PAIR = (0.055, 0.84)           # core scale ("surge") spring
SPRING_SURGE_PAIR = SPRING_SCALE_PAIR
SPRING_BRIGHTNESS_PAIR = (0.07, 0.82)       # core brightness ("gauge") spring
SPRING_GAUGE_PAIR = SPRING_BRIGHTNESS_PAIR

# ------------------------------------------------------------- easing
# The house easing: every panel / dialog / splash animation in
# the window mixins eases out cubic — fast in, gentle landing,
# no overshoot. Named per use so a future retune is one edit.
EASE_STANDARD = QEasingCurve.Type.OutCubic
EASE_PANEL = EASE_STANDARD       # page transitions, chat bubbles
EASE_DIALOG = EASE_STANDARD      # command palette, splash, window fades
# P1 (§3.6) — the ONE easing vocabulary. Adopt these names
# everywhere; do not re-invent a curve per call site.
EASE_ENTER = QEasingCurve.Type.OutCubic    # panels, dialogs, pages
EASE_EXIT = QEasingCurve.Type.InCubic      # dismissals, fades-out
EASE_SPRING = SPRING_SCALE_PAIR            # bubbles, composer, orb flare
EASE_SNAP = QEasingCurve.Type.OutQuart     # toggles, selection, chips
EASE_LINEAR = QEasingCurve.Type.Linear     # progress, caret, equaliser
EASING_PRESETS = {
    "standard": EASE_STANDARD,
    "panel": EASE_PANEL,
    "dialog": EASE_DIALOG,
    "enter": EASE_ENTER,
    "exit": EASE_EXIT,
    "snap": EASE_SNAP,
    "linear": EASE_LINEAR,
}

# ------------------------------------------------------------- durations (ms)
DURATION_PALETTE_FADE_MS = 120   # command palette window fade-in
DURATION_QUICK_MS = 180          # chat bubble entrance, splash fade-in
DURATION_PAGE_MS = 220           # page transition fade + rise
DURATION_DISMISS_MS = 220        # splash dismiss crossfade
DURATION_TAGLINE_MS = 400        # splash tagline fade
DURATION_WINDOW_FADE_MS = 450    # main window launch fade-in
DURATION_DIALOG_MS = 320         # P1 (§3.6): dialog entrance (new)
DURATION_IGNITE_MS = 720         # splash orb-mark ignition
DURATION_WORDMARK_MS = 760       # splash wordmark draw-on
DURATION_ACK_MS = 200            # v5.51 E-1: the ack earcon's length — the
                                 # scale the orb flare's decay is tuned to
# P1 (§3.6) stagger: cards 40ms apart (max 6); list rows 20ms
# apart (max 10).
STAGGER_CARD_MS = 40
STAGGER_CARD_MAX = 6
STAGGER_ROW_MS = 20
STAGGER_ROW_MAX = 10


# ------------------------------------------------------------- orb state motion
# P7 (§3.6, §7 A7): ONE behaviour per orb state. The main orb, the
# mini orb, the chat avatar (a real OrbVisualizer) and the boot /
# Done-page orbs all read their motion rates from this table, so
# the same state reads identically at every size. Rates are per
# SECOND: the main orb converts with its dt-correct step s (one
# legacy 60 fps frame = 1/60 s) and the mini orb with its fixed
# 33 ms tick. The values ARE the main orb's long-tuned per-frame
# numbers (visualizer_state._animate_frame at v5.51) expressed per
# second — the main orb's motion is unchanged, the mini orb is
# aligned TO it.
#
# orbit: travelling-dot / ring speed, degrees per second.
# breathe: breathe-phase advance, radians per second.
# swirl: internal-current swirl phase advance, radians per second.
ORB_STATE_MOTION: dict[str, tuple[float, float, float]] = {
    # state:        (orbit deg/s, breathe rad/s, swirl rad/s)
    "IDLE": (19.8, 0.96, 0.24),
    "LISTENING": (33.0, 2.10, 0.24),
    "THINKING": (99.0, 0.96, 1.80),
    "SPEAKING": (46.2, 1.80, 0.24),
    "CONNECTING": (52.8, 0.96, 0.24),
    "DISCONNECTED": (8.25, 0.24, 0.24),
    "ERROR": (13.2, 0.96, 0.24),
}


def orb_state_motion(state) -> tuple[float, float, float]:
    """(orbit_deg_per_s, breathe_rad_per_s, swirl_rad_per_s) for a state.

    Substring resolution, with each component resolved in the same
    precedence its original site used (orbit: THINKING, then
    DISCONNECTED, ERROR, SPEAKING, CONNECTING, LISTENING, else
    IDLE; breathe: DISCONNECTED, LISTENING, SPEAKING, else IDLE;
    swirl: THINKING quickens, else slow). Anything unrecognised —
    including MUTED / PRIVATE, which are presentation flags, not
    motion states — is IDLE.
    """
    text = str(state or "").upper()
    if "THINKING" in text:
        orbit = 99.0
    elif "DISCONNECTED" in text:
        orbit = 8.25
    elif "ERROR" in text:
        orbit = 13.2
    elif "SPEAKING" in text:
        orbit = 46.2
    elif "CONNECTING" in text:
        orbit = 52.8
    elif "LISTENING" in text:
        orbit = 33.0
    else:
        orbit = 19.8
    if "DISCONNECTED" in text:
        breathe = 0.24
    elif "LISTENING" in text:
        breathe = 2.10
    elif "SPEAKING" in text:
        breathe = 1.80
    else:
        breathe = 0.96
    swirl = 1.80 if "THINKING" in text else 0.24
    return (orbit, breathe, swirl)


class FrameWatchdog:
    """Pure frame-time watchdog — see the module header (D-3).

    Feed measured frame times with :meth:`feed`; read the
    effective quality with :attr:`level` / :attr:`quality`, and
    the renderer's knobs with :meth:`interval_factor` /
    :meth:`spring_factor`.
    """

    TARGET_MS = 16.0          # the live 60 fps interval
    DOWN_FACTOR = 1.8         # EMA > 1.8x target -> overrun
    UP_FACTOR = 1.15          # EMA < 1.15x target -> headroom
    EMA_ALPHA = 0.15
    DOWN_SAMPLES = 10         # consecutive overrun samples to step down
    UP_SAMPLES = 45           # consecutive headroom samples to step up
    COOLDOWN_SAMPLES = 30     # samples between successive steps
    MAX_LEVEL = 3             # P7 (§7 A8): level 3 freezes particles
    SPRING_SLOW_FACTOR = 0.6  # level-2+ spring step scale
    # P7 (§7 A8): the ladder's per-level knobs, mirroring
    # design_system.motion.DEGRADE_LEVELS exactly (pinned by
    # test). rate_factor is the repaint-rate multiplier;
    # interval_factor is its reciprocal, as an int.
    _RATE_FACTORS = (1.0, 0.5, 0.25, 0.25)
    _PARTICLE_FACTORS = (1.0, 0.5, 0.25, 0.0)
    _GLOW_SCALES = (1.0, 1.0, 0.5, 0.5)

    def __init__(self, target_ms: float = TARGET_MS):
        self.target_ms = float(target_ms) if target_ms else self.TARGET_MS
        self._level = 0
        self._ema_ms: float | None = None
        self._down_run = 0
        self._up_run = 0
        self._cooldown = 0
        self._reduced_motion = False
        self.samples = 0

    # ---------------------------------------------------------- config
    def set_target_ms(self, target_ms: float):
        """Point the thresholds at a new live interval (the orb's
        adaptive rate is 16 ms live / 33 ms idle)."""
        try:
            value = float(target_ms)
        except (TypeError, ValueError):
            return
        if value > 0:
            self.target_ms = value

    def set_reduced_motion(self, reduced: bool):
        """Install / clear the reduced-motion quality ceiling."""
        self._reduced_motion = bool(reduced)

    def is_reduced_motion(self) -> bool:
        return self._reduced_motion

    # ---------------------------------------------------------- state
    @property
    def ema_ms(self) -> float | None:
        return self._ema_ms

    @property
    def level(self) -> int:
        """Effective degradation level (0 full, 1 reduced rate,
        2 reduced rate + slowed springs). Under reduced motion
        the effective level never falls below 1."""
        if self._reduced_motion:
            return max(self._level, 1)
        return self._level

    @property
    def raw_level(self) -> int:
        """The level the samples alone have earned (pre-ceiling)."""
        return self._level

    @property
    def quality(self) -> str:
        return ("full", "reduced_rate",
                "reduced_rate_slow_springs",
                "static_particles")[self.level]

    def interval_factor(self) -> int:
        """Repaint-interval multiplier for the effective level.

        1 / rate_factor: level 0 -> 1, level 1 -> 2 (60 fps toward
        30), levels 2-3 -> 4 (60 fps toward 15)."""
        return int(round(1.0 / self._RATE_FACTORS[self.level]))

    def spring_factor(self) -> float:
        """Spring-step scale for the effective level (level 2+
        only; 1.0 = springs exactly as tuned)."""
        return self.SPRING_SLOW_FACTOR if self.level >= 2 else 1.0

    def glow_scale(self) -> float:
        """Painted-glow radius scale for the effective level.

        Levels 0-1 keep the full glow; levels 2-3 halve the glow
        radius (and particle size) while keeping every layer
        present — degrade resolution, never presence."""
        return self._GLOW_SCALES[self.level]

    def particle_factor(self) -> float:
        """Visible ambient-particle fraction for the effective
        level: 1.0, 0.5, 0.25, 0.0 (level 3 freezes them)."""
        return self._PARTICLE_FACTORS[self.level]

    @property
    def freeze_particles(self) -> bool:
        """True only at level 3: particles freeze as a static
        painted backdrop. The orb itself never freezes."""
        return self.level >= 3

    def reset(self):
        self._level = 0
        self._ema_ms = None
        self._down_run = 0
        self._up_run = 0
        self._cooldown = 0
        self.samples = 0

    # ---------------------------------------------------------- feed
    def set_level(self, level: int) -> None:
        """Adopt a level pushed from outside (mini orb, Wave 0):
        the main orb owns the watchdog and the window pushes its
        level to the mini, so the mini adopts it outright instead
        of earning it from its own frame times. The runs and the
        cooldown reset so stale samples cannot immediately fight
        the push; later feeds may still move the level, exactly
        as they do on the home orb."""
        try:
            level = int(level)
        except (TypeError, ValueError):
            return
        self._level = max(0, min(self.MAX_LEVEL, level))
        self._down_run = 0
        self._up_run = 0
        self._cooldown = 0

    def feed(self, dt_ms: float) -> int:
        """Consume one frame-time sample (ms); return the
        effective level after the decision."""
        try:
            dt = float(dt_ms)
        except (TypeError, ValueError):
            return self.level
        if dt <= 0:
            return self.level
        self.samples += 1
        if self._ema_ms is None:
            self._ema_ms = dt
        else:
            self._ema_ms += (dt - self._ema_ms) * self.EMA_ALPHA
        if self._cooldown > 0:
            self._cooldown -= 1
        down_thr = self.target_ms * self.DOWN_FACTOR
        up_thr = self.target_ms * self.UP_FACTOR
        if self._ema_ms > down_thr:
            self._down_run += 1
            self._up_run = 0
        elif self._ema_ms < up_thr:
            self._up_run += 1
            self._down_run = 0
        else:
            # The hysteresis band: neither overrun nor headroom —
            # both runs reset, so borderline input holds the level.
            self._down_run = 0
            self._up_run = 0
        if (self._cooldown == 0 and self._down_run >= self.DOWN_SAMPLES
                and self._level < self.MAX_LEVEL):
            self._level += 1
            self._down_run = 0
            self._cooldown = self.COOLDOWN_SAMPLES
        elif (self._cooldown == 0 and self._up_run >= self.UP_SAMPLES
                and self._level > 0):
            self._level -= 1
            self._up_run = 0
            self._cooldown = self.COOLDOWN_SAMPLES
        return self.level


__all__ = [
    "SPRING_ENERGY_ATTACK", "SPRING_ENERGY_RELEASE",
    "SPECTRUM_ATTACK", "SPECTRUM_RELEASE",
    "PALETTE_CROSSFADE", "MOTION_CROSSFADE",
    "SWELL_DECAY", "RIM_BREATH_ATTACK", "RIM_BREATH_RELEASE",
    "ACK_FLARE_DECAY",
    "SPRING_ENERGY_ATTACK_PAIR", "SPRING_ENERGY_RELEASE_PAIR",
    "SPRING_SCALE_PAIR", "SPRING_SURGE_PAIR",
    "SPRING_BRIGHTNESS_PAIR", "SPRING_GAUGE_PAIR",
    "EASE_STANDARD", "EASE_PANEL", "EASE_DIALOG", "EASING_PRESETS",
    "DURATION_PALETTE_FADE_MS", "DURATION_QUICK_MS", "DURATION_PAGE_MS",
    "DURATION_DISMISS_MS", "DURATION_TAGLINE_MS",
    "DURATION_WINDOW_FADE_MS", "DURATION_IGNITE_MS",
    "DURATION_WORDMARK_MS", "DURATION_ACK_MS",
    "ORB_STATE_MOTION", "orb_state_motion",
    "FrameWatchdog",
]
