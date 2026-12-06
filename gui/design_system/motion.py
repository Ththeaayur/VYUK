"""Motion tokens (guide §5.5, §6).

All durations in milliseconds unless a name says otherwise. The frame
watchdog drops effects in WATCHDOG_DROP_ORDER when frames run slow;
hidden, occluded or minimised surfaces tick at zero. Blinking never
exceeds BLINK_MAX_HZ. SCAN_WIPE is 120 ms per the §5.5 token table
(the §6 move description's "about 160 ms" is approximate).
"""

# Component / panel / scene transition windows (guide §5.5).
HUD_SNAP_MS = 120
SCAN_WIPE_MS = 120
LOCK_ON_MS = 240
COMPONENT_MIN_MS = 180
COMPONENT_MAX_MS = 240
PANEL_MIN_MS = 220
PANEL_MAX_MS = 320
SCENE_MIN_MS = 320
SCENE_MAX_MS = 480

# Signature-move timings (guide §6).
LABEL_DECODE_MS = 180
STATUS_FLICKER_MS = 80
CURSOR_TRAIL_MS = 400
IRIS_SUMMON_MS = 200
TOAST_MS = 5000

# Frame budget and rates (guide §12).
FRAME_BUDGET_MS = 20
BLINK_MAX_HZ = 3
FPS_IDLE = 12
FPS_ACTIVE = 30
FPS_CAP = 45
FPS_BATTERY_SAVER = 8

# Watchdog degrade order: first dropped first (guide §5.5).
# P1 (§3.6): SUPERSEDED as a policy — degrade RESOLUTION, never
# presence. The ladder below is the policy; the old drop order
# stays defined only so existing importers do not break, and no
# new code may use it to remove a layer.
WATCHDOG_DROP_ORDER = ("scanlines", "glow", "radar sweep", "orb detail")

# P1 degrade ladder (§3.6, §7 A8) — degrade resolution, never
# presence. Level 0 full; Level 1 halve repaint rate (orb 60→30,
# ambience 30→15) and halve particle counts; Level 2 halve again
# + reduce glow radius / particle size, keep every layer
# present; Level 3 (sustained severe load only) freeze particles
# as a static painted backdrop but keep the orb animating — the
# orb is the heartbeat and never freezes while the app is alive.
# Reduced-motion (accessibility) reduces amplitude and speed,
# never removes state signalling. Hysteresis (down after 10
# overrun samples, up only after 45 headroom samples, one step
# at a time) is kept from the FrameWatchdog and extended to
# backdrop/ambience by the P7 owner of this module.
#
# P7: THIS table is the single policy definition. The decision
# engine is gui.motion.FrameWatchdog (MAX_LEVEL 3, interval /
# spring / glow / particle knobs mirroring this table exactly —
# tests/test_ui_p7_orb_motion.py pins the agreement at every
# level). The orb owns the watchdog and pushes its level to the
# backdrop (HudBackdrop.set_degrade_level) and the ambience
# (ParticleField / WaveformRibbon.set_degrade_level) via
# OrbVisualizer.add_degrade_listener — one ladder, applied
# everywhere, owned here.
DEGRADE_LEVELS = (
    {"level": 0, "rate_factor": 1.0, "particle_factor": 1.0,
     "glow_scale": 1.0, "freeze_particles": False},
    {"level": 1, "rate_factor": 0.5, "particle_factor": 0.5,
     "glow_scale": 1.0, "freeze_particles": False},
    {"level": 2, "rate_factor": 0.25, "particle_factor": 0.25,
     "glow_scale": 0.5, "freeze_particles": False},
    {"level": 3, "rate_factor": 0.25, "particle_factor": 0.0,
     "glow_scale": 0.5, "freeze_particles": True},
)


def degrade_policy(level: int) -> dict:
    """The degrade-ladder entry for a watchdog level (0–3)."""
    if level not in (0, 1, 2, 3):
        raise ValueError(f"degrade level must be 0-3, got {level!r}")
    return dict(DEGRADE_LEVELS[level])


# The one easing vocabulary (§3.6), re-exported from gui/motion
# so design-system components import from one place.
from ..motion import (  # noqa: E402
    EASE_ENTER,
    EASE_EXIT,
    EASE_LINEAR,
    EASE_SNAP,
    EASE_SPRING,
    EASE_STANDARD,
)

# Chamfer cut applied to panels and dialogs (guide §5.4).
CHAMFER_PX = 8
TICK_PX = 8
