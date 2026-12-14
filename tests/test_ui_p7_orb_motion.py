"""P7 — Motion, orb, and performance (UI master plan §8 P7, §7 A2/A7/A8/A15).

Covers, offscreen, with no wall-clock timing assertions:
  * the ONE orb-state behaviour table (gui.motion.orb_state_motion)
    and main-orb / mini-orb parity in palette AND motion rates;
  * the FrameWatchdog's level 3 + its agreement with the single
    degrade policy (gui.design_system.motion.degrade_policy);
  * the orb's degrade surface (level, policy, history, listeners,
    glow scale) and the orb-never-freezes rule at level 3;
  * the ambience/backdrop degrade surfaces + the ParticleField
    visibility retune (the room feels lit);
  * the painted-glow budget guard (no QGraphicsDropShadowEffect,
    radial gradients only on the orb);
  * the Mica one-shot attempt API (honest refusal off Windows).

The live performance numbers (frame times at 125%/200%, CPU,
the degrade ladder demonstrated under real load) are measured
by tests/test_ui_p7_perf_measure.py and recorded in
~/workspace/VYUK-ui-p7-record.md — not asserted here, because a
loaded VM's timings are not stable enough for a unit test.
"""

from __future__ import annotations

import os
import sys
import types as _types_mod
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT.parent) not in sys.path:
    sys.path.insert(0, str(ROOT.parent))

if "voice_assistant" not in sys.modules:
    _pkg = _types_mod.ModuleType("voice_assistant")
    _pkg.__path__ = [str(ROOT)]
    sys.modules["voice_assistant"] = _pkg

try:
    import sounddevice  # noqa: F401
except Exception:  # noqa: BLE001 — lab has no PortAudio
    sys.modules["sounddevice"] = _types_mod.ModuleType("sounddevice")

from gui.design_system.motion import degrade_policy  # noqa: E402
from gui.motion import (  # noqa: E402
    ORB_STATE_MOTION,
    FrameWatchdog,
    orb_state_motion,
)

P7_FILES = (
    "gui/visualizer.py",
    "gui/visualizer_paint.py",
    "gui/visualizer_state.py",
    "gui/visualizer_glass.py",
    "gui/mini_orb.py",
    "gui/motion.py",
    "gui/ambience.py",
    "gui/dwm_backdrops.py",
    "gui/design_system/motion.py",
    "gui/design_system/backdrop.py",
)

STATES = ("IDLE", "LISTENING", "THINKING", "SPEAKING", "CONNECTING",
          "DISCONNECTED", "ERROR")
THEMES = ("Cyan", "Sunset", "Violet")


def _app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


class TestOrbStateMotionTable(unittest.TestCase):
    """The table IS the main orb's tuned numbers, per second."""

    def test_table_values(self):
        # Legacy per-frame values x60: orbit 0.55*speed, breathe
        # 0.004/0.016/0.03/0.035, swirl 0.004/0.03.
        self.assertEqual(ORB_STATE_MOTION["IDLE"], (19.8, 0.96, 0.24))
        self.assertEqual(ORB_STATE_MOTION["LISTENING"], (33.0, 2.10, 0.24))
        self.assertEqual(ORB_STATE_MOTION["THINKING"], (99.0, 0.96, 1.80))
        self.assertEqual(ORB_STATE_MOTION["SPEAKING"], (46.2, 1.80, 0.24))
        self.assertEqual(ORB_STATE_MOTION["CONNECTING"], (52.8, 0.96, 0.24))
        self.assertEqual(ORB_STATE_MOTION["DISCONNECTED"],
                         (8.25, 0.24, 0.24))
        self.assertEqual(ORB_STATE_MOTION["ERROR"], (13.2, 0.96, 0.24))

    def test_resolution(self):
        self.assertEqual(orb_state_motion("thinking"),
                         ORB_STATE_MOTION["THINKING"])
        self.assertEqual(orb_state_motion("LISTENING"),
                         ORB_STATE_MOTION["LISTENING"])
        # MUTED / PRIVATE are presentation flags, not motion states.
        self.assertEqual(orb_state_motion("MUTED"),
                         ORB_STATE_MOTION["IDLE"])
        self.assertEqual(orb_state_motion("PRIVATE"),
                         ORB_STATE_MOTION["IDLE"])
        self.assertEqual(orb_state_motion("nonsense"),
                         ORB_STATE_MOTION["IDLE"])
        self.assertEqual(orb_state_motion(None),
                         ORB_STATE_MOTION["IDLE"])


class TestMainMiniParity(unittest.TestCase):
    """One behaviour per state, same in main orb and mini orb."""

    @classmethod
    def setUpClass(cls):
        _app()

    def test_palette_identical_every_state_and_theme(self):
        """Wave 0 (V-01): the mini is teal-forced — its palette
        is the home orb's resolution locked to the house Cyan
        theme, regardless of the UI theme. Parity with the main
        orb holds for the Cyan theme and for the
        theme-independent resolutions (DISCONNECTED, ERROR);
        under any other named theme the main orb follows the
        theme while the mini stays teal. That divergence is the
        V-01 rule, not a drift: the two orbs agree wherever the
        theme is Cyan."""
        from gui.mini_orb import _AuraMiniCanvas
        from gui.visualizer import OrbVisualizer

        main = OrbVisualizer()
        mini = _AuraMiniCanvas()
        cyan = OrbVisualizer()
        cyan.set_theme("Cyan")
        for theme in THEMES:
            for state in STATES:
                main.set_theme(theme)
                main.set_state(state)
                mini.set_theme(theme)
                mini.set_state(state)
                cyan.set_state(state)
                hi, mid, edge, _glow = main._target_palette()
                m_hi, m_mid, m_edge = mini._palette()
                mini_rgb = ([m_hi.red(), m_hi.green(), m_hi.blue()],
                            [m_mid.red(), m_mid.green(), m_mid.blue()],
                            [m_edge.red(), m_edge.green(), m_edge.blue()])
                if theme == "Cyan" or state in ("DISCONNECTED", "ERROR"):
                    self.assertEqual((hi, mid, edge), mini_rgb,
                                     f"{theme}/{state}")
                else:
                    # Teal-forced: the mini resolves like a Cyan
                    # home orb in the same state, not like the
                    # themed main orb beside it.
                    c_hi, c_mid, c_edge, _g = cyan._target_palette()
                    self.assertEqual((c_hi, c_mid, c_edge), mini_rgb,
                                     f"{theme}/{state} (mini stays teal)")
                    self.assertNotEqual((hi, mid, edge), mini_rgb,
                                        f"{theme}/{state} (main follows theme)")

    def test_muted_and_private_parity(self):
        from gui.mini_orb import _AuraMiniCanvas
        from gui.visualizer import OrbVisualizer

        main = OrbVisualizer()
        mini = _AuraMiniCanvas()
        for theme in THEMES:
            for flag in ("muted", "private"):
                main.set_theme(theme)
                mini.set_theme(theme)
                main.set_state("SPEAKING")
                mini.set_state("SPEAKING")
                if flag == "muted":
                    main.set_muted(True)
                    mini.set_muted(True)
                else:
                    main.set_private_mode(True)
                    mini.set_private_mode(True)
                hi, mid, edge, _glow = main._target_palette()
                m_hi, m_mid, m_edge = mini._palette()
                self.assertEqual(
                    (hi, mid, edge),
                    ([m_hi.red(), m_hi.green(), m_hi.blue()],
                     [m_mid.red(), m_mid.green(), m_mid.blue()],
                     [m_edge.red(), m_edge.green(), m_edge.blue()]),
                    f"{theme}/{flag}")
                if flag == "muted":
                    main.set_muted(False)
                    mini.set_muted(False)
                else:
                    main.set_private_mode(False)
                    mini.set_private_mode(False)

    def test_motion_rates_identical_over_one_second(self):
        """60 main frames (dt=1/60) vs 30 mini ticks (33 ms): the
        orbit dot and the breathe phase must land in the same
        place — one behaviour per state, at every size."""
        from gui.mini_orb import _AuraMiniCanvas
        from gui.visualizer import OrbVisualizer

        for state in STATES:
            main = OrbVisualizer()
            main.set_state(state)
            main._orbit = 0.0
            main.breathe_phase = 0.0
            for _ in range(60):
                main._animate_frame(dt=1.0 / 60.0)
            mini = _AuraMiniCanvas()
            mini.set_state(state)
            mini._orbit = 0.0
            mini._breathe = 0.0
            for _ in range(30):
                mini._tick()
            orbit_rate, breathe_rate, _swirl = orb_state_motion(state)
            self.assertAlmostEqual(main._orbit, orbit_rate, delta=2.0,
                                   msg=f"{state} main orbit")
            self.assertAlmostEqual(mini._orbit, orbit_rate, delta=2.0,
                                   msg=f"{state} mini orbit")
            self.assertAlmostEqual(main.breathe_phase, breathe_rate,
                                   delta=0.05, msg=f"{state} main breathe")
            self.assertAlmostEqual(mini._breathe, breathe_rate,
                                   delta=0.05, msg=f"{state} mini breathe")

    def test_mini_freezes_ambient_when_muted_or_reduced(self):
        from gui.mini_orb import _AuraMiniCanvas

        mini = _AuraMiniCanvas()
        mini.set_state("LISTENING")
        mini.set_muted(True)
        orbit_before, breathe_before = mini._orbit, mini._breathe
        for _ in range(10):
            mini._tick()
        self.assertEqual(mini._orbit, orbit_before)
        self.assertEqual(mini._breathe, breathe_before)
        mini.update_audio_data(0.9)
        for _ in range(10):
            mini._tick()
        self.assertEqual(mini._energy, 0.0)
        mini.set_muted(False)
        for _ in range(10):
            mini._tick()
        self.assertGreater(mini._energy, 0.0)
        mini.set_reduced_motion(True)
        orbit_before = mini._orbit
        for _ in range(10):
            mini._tick()
        self.assertEqual(mini._orbit, orbit_before)

    def test_mini_paints_every_state(self):
        from gui.mini_orb import _AuraMiniCanvas

        mini = _AuraMiniCanvas()
        mini.resize(92, 92)
        for state in STATES + ("MUTED", "PRIVATE"):
            mini.set_state(state)
            mini._tick()
            pix = mini.grab()
            self.assertFalse(pix.isNull(), state)
        mini.set_muted(True)
        self.assertFalse(mini.grab().isNull())
        mini.set_muted(False)
        mini.set_private_mode(True)
        self.assertFalse(mini.grab().isNull())


class TestFrameWatchdogLevel3(unittest.TestCase):
    """Hysteresis kept (down 10 / up 45 / cooldown 30); level 3 exists."""

    def _feed(self, wd, ms, n):
        for _ in range(n):
            wd.feed(ms)

    def test_steps_down_to_three_under_load(self):
        wd = FrameWatchdog()
        self._feed(wd, 60.0, 150)
        self.assertEqual(wd.level, 3)
        self.assertEqual(wd.quality, "static_particles")
        self.assertEqual(wd.interval_factor(), 4)
        self.assertEqual(wd.spring_factor(), 0.6)
        self.assertEqual(wd.glow_scale(), 0.5)
        self.assertEqual(wd.particle_factor(), 0.0)
        self.assertTrue(wd.freeze_particles)

    def test_recovers_step_by_step(self):
        wd = FrameWatchdog()
        self._feed(wd, 60.0, 150)
        self.assertEqual(wd.level, 3)
        self._feed(wd, 10.0, 400)
        self.assertEqual(wd.level, 0)
        self.assertEqual(wd.quality, "full")

    def test_hysteresis_band_holds_level(self):
        # 22.4 ms sits between the up (18.4) and down (28.8)
        # thresholds: neither run counts, the level holds.
        wd = FrameWatchdog()
        self._feed(wd, 60.0, 150)
        self.assertEqual(wd.level, 3)
        self._feed(wd, 22.4, 200)
        self.assertEqual(wd.level, 3)

    def test_reduced_motion_ceiling(self):
        wd = FrameWatchdog()
        wd.set_reduced_motion(True)
        self.assertEqual(wd.level, 1)
        self._feed(wd, 60.0, 150)
        self.assertEqual(wd.level, 3)
        wd.set_reduced_motion(False)
        self._feed(wd, 10.0, 400)
        self.assertEqual(wd.level, 0)

    def test_target_is_the_effective_cadence(self):
        """P7 ratchet fix: at level 2 the timer fires every 64 ms
        BY DESIGN. Judged against the level-0 target (16 ms) those
        ticks read as overrun forever and the ladder never
        recovers; judged against the effective cadence (64 ms)
        they are on-cadence and the ladder steps back up."""
        wd = FrameWatchdog()
        self._feed(wd, 60.0, 150)
        self.assertEqual(wd.level, 3)
        # On-cadence ticks at the degraded rate, judged against
        # the degraded target: recovery must happen.
        wd.set_target_ms(64.0)
        self._feed(wd, 64.0, 300)
        self.assertEqual(wd.level, 0)
        # The same ticks judged against the level-0 target would
        # never recover (the pre-P7 ratchet, pinned as a regression).
        wd2 = FrameWatchdog()
        self._feed(wd2, 60.0, 150)
        self.assertEqual(wd2.level, 3)
        self._feed(wd2, 64.0, 300)
        self.assertEqual(wd2.level, 3)


class TestDegradePolicyAgreement(unittest.TestCase):
    """FrameWatchdog knobs == design_system.motion.degrade_policy."""

    def _watchdog_at(self, level):
        wd = FrameWatchdog()
        if level == 0:
            return wd
        # Drive there by feeding (the real path), not by poking.
        self._feed_slow(wd, {1: 15, 2: 60, 3: 150}[level])
        self.assertEqual(wd.level, level)
        return wd

    @staticmethod
    def _feed_slow(wd, n):
        for _ in range(n):
            wd.feed(60.0)

    def test_knobs_match_policy_at_every_level(self):
        for level in (0, 1, 2, 3):
            wd = self._watchdog_at(level)
            policy = degrade_policy(level)
            self.assertAlmostEqual(wd.interval_factor(),
                                   1.0 / policy["rate_factor"])
            self.assertAlmostEqual(wd.particle_factor(),
                                   policy["particle_factor"])
            self.assertAlmostEqual(wd.glow_scale(),
                                   policy["glow_scale"])
            self.assertEqual(wd.freeze_particles,
                             policy["freeze_particles"])
            self.assertEqual(wd.spring_factor(),
                             0.6 if level >= 2 else 1.0)


class TestOrbDegradeSurface(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _app()

    def _orb_at_level(self, level):
        from gui.visualizer import OrbVisualizer

        orb = OrbVisualizer()
        orb.set_state("SPEAKING")
        for _ in range({0: 0, 1: 15, 2: 60, 3: 150}[level]):
            orb._watchdog.feed(60.0)
        self.assertEqual(orb.degrade_level, level)
        return orb

    def test_timer_rate_follows_level(self):
        orb = self._orb_at_level(0)
        self.assertEqual(orb.timer.interval(), 16)
        orb2 = self._orb_at_level(1)
        orb2._apply_timer_rate()
        self.assertEqual(orb2.timer.interval(), 32)
        orb3 = self._orb_at_level(2)
        orb3._apply_timer_rate()
        self.assertEqual(orb3.timer.interval(), 64)
        orb4 = self._orb_at_level(3)
        orb4._apply_timer_rate()
        self.assertEqual(orb4.timer.interval(), 64)

    def test_history_and_listeners(self):
        orb = self._orb_at_level(0)
        seen = []
        orb.add_degrade_listener(seen.append)
        orb._watchdog.feed(60.0)
        for _ in range(14):
            orb._watchdog.feed(60.0)
        self.assertEqual(orb.degrade_level, 1)
        orb._note_degrade_level(1)
        self.assertEqual(seen, [1])
        self.assertEqual(len(orb.degrade_history()), 1)
        level, ema = orb.degrade_history()[0][1], orb.degrade_history()[0][2]
        self.assertEqual(level, 1)
        self.assertIsNotNone(ema)
        self.assertEqual(orb.degrade_policy()["level"], 1)
        orb.remove_degrade_listener(seen.append)
        self.assertEqual(len(orb._degrade_listeners), 0)

    def test_orb_never_freezes_at_level_3(self):
        """Level 3 freezes particles, never the orb: the heartbeat
        keeps animating — breathe and orbit advance."""
        orb = self._orb_at_level(3)
        orb._note_degrade_level(3)
        self.assertEqual(orb._degrade_glow_scale, 0.5)
        breathe_before, orbit_before = orb.breathe_phase, orb._orbit
        for _ in range(30):
            orb._animate_frame(dt=1.0 / 60.0)
        self.assertGreater(orb.breathe_phase, breathe_before)
        self.assertNotEqual(orb._orbit, orbit_before)

    def test_orb_recovers_after_load_via_timer_ticks(self):
        """P7 ratchet fix, end to end: slow timer ticks step the
        orb down to level 3; on-cadence ticks afterwards step it
        back to 0. The fake clock advances by the timer's current
        interval in the recovery phase, exactly as a real event
        loop would."""
        from unittest import mock

        from gui.visualizer import OrbVisualizer

        orb = OrbVisualizer()
        orb.set_state("SPEAKING")
        clock = [1000.0]

        def fake_now():
            return clock[0]

        with mock.patch("gui.visualizer_state.time") as mock_time:
            mock_time.monotonic.side_effect = fake_now
            for _ in range(150):  # loaded loop: 150 ms ticks
                clock[0] += 0.150
                orb._on_timer_tick()
            self.assertEqual(orb.degrade_level, 3)
            for _ in range(400):  # load gone: on-cadence ticks
                clock[0] += orb.timer.interval() / 1000.0
                orb._on_timer_tick()
            self.assertEqual(orb.degrade_level, 0)
            self.assertEqual(orb.timer.interval(), 16)

    def test_orb_repaints_on_its_own_timer(self):
        """P7: the orb schedules its own repaint each tick. Before
        the fix it only repainted when an overlapping sibling
        (the ParticleField) repainted over it — with particles OFF
        the orb froze entirely (0 paints in 3 s, measured). The
        orb is the heartbeat: it must paint at the watchdog's
        rate with no sibling's help."""
        from PySide6.QtCore import QEvent, QObject, QTimer
        from PySide6.QtWidgets import QApplication

        from gui.visualizer import OrbVisualizer

        app = QApplication.instance() or QApplication([])
        # Drain overdue single-shot timers leaked by earlier tests
        # in this process BEFORE the orb exists: test_commanddeck_
        # phaseC leaves a 3 s closeAllWindows singleShot
        # (tests/test_commanddeck_phaseC.py:379,400); if it fires
        # after the orb is created it closes it before the first
        # paint — measured 0 paints in 6 s with Show, Close and
        # Hide 2 ms apart. Firing it here, with no windows open,
        # is a no-op. The checker below also re-shows the orb if
        # a not-yet-overdue leaked timer closes it mid-test.
        app.processEvents()
        orb = OrbVisualizer()
        orb.resize(320, 320)
        orb.set_state("SPEAKING")
        orb.show()
        app.processEvents()
        if not orb.isVisible():
            orb.show()
            app.processEvents()

        class _Counter(QObject):
            def __init__(self, widget):
                super().__init__()
                self.widget = widget
                self.n = 0

            def eventFilter(self, obj, event):
                if obj is self.widget and event.type() == QEvent.Paint:
                    self.n += 1
                return False

        counter = _Counter(orb)
        app.installEventFilter(counter)
        # Wait UNTIL 11 paints are seen, with a generous 6 s
        # deadline: on this shared VM the loop can be starved for
        # a whole 2 s window by other tenants (the fixed 2 s window
        # failed once in a 20-minute full-suite run, then passed
        # 5/5 standalone, 31/31 in-file, and 1/1 under a 4-thread
        # CPU hog — a starved loop, not a product regression: the
        # orb calls update() unconditionally every tick). A
        # genuinely frozen orb still scores 0 paints in 6 s, so
        # the regression the test exists for is still caught.
        deadline = QTimer()
        deadline.setSingleShot(True)
        deadline.timeout.connect(app.quit)
        deadline.start(6000)
        checker = QTimer()

        def _check():
            if not orb.isVisible():
                orb.show()  # leaked closeAllWindows, see above
            if counter.n > 10:
                app.quit()

        checker.timeout.connect(_check)
        checker.start(100)
        app.exec()
        checker.stop()
        deadline.stop()
        app.removeEventFilter(counter)
        orb.close()
        # 16 ms cadence x 6 s is up to ~375 paints; the bar is
        # deliberately low — it proves the orb drives itself, not
        # that it hits 60 fps here. The count is in the message:
        # 0 paints means the orb never repainted (regression);
        # a small nonzero count means the loop was starved.
        self.assertGreater(counter.n, 10,
                           f"orb painted only {counter.n}x in 6 s")

    def test_orb_repaints_with_particles_off(self):
        """The field-disabled hero: the exact pre-fix freeze case.
        The orb must keep painting when the Appearance toggle
        turns the particles off."""
        from PySide6.QtCore import QEvent, QObject, QTimer
        from PySide6.QtWidgets import (
            QApplication,
            QStackedLayout,
            QWidget,
        )

        from gui.ambience import ParticleField
        from gui.visualizer import OrbVisualizer

        app = QApplication.instance() or QApplication([])
        # Same leaked-timer drain as test_orb_repaints_on_its_own_
        # timer (see the note there): consume an overdue
        # closeAllWindows singleShot before the hero exists.
        app.processEvents()
        hero = QWidget()
        hero.resize(400, 400)
        layout = QStackedLayout(hero)
        layout.setStackingMode(QStackedLayout.StackingMode.StackAll)
        field = ParticleField()
        layout.addWidget(field)
        orb = OrbVisualizer()
        layout.addWidget(orb)
        orb.set_state("SPEAKING")
        field.set_enabled(False)
        hero.show()
        app.processEvents()
        if not hero.isVisible():
            hero.show()
            app.processEvents()

        class _Counter(QObject):
            def __init__(self, widget):
                super().__init__()
                self.widget = widget
                self.n = 0

            def eventFilter(self, obj, event):
                if obj is self.widget and event.type() == QEvent.Paint:
                    self.n += 1
                return False

        counter = _Counter(orb)
        app.installEventFilter(counter)
        # Same wait-until-count pattern as
        # test_orb_repaints_on_its_own_timer (see the note there):
        # a starved loop on this shared VM can eat a fixed 2 s
        # window; a frozen orb still scores 0 paints in 6 s.
        # Same leaked-timer defence: re-show the hero if a
        # closeAllWindows singleShot leaked by an earlier test
        # closes it mid-test.
        deadline = QTimer()
        deadline.setSingleShot(True)
        deadline.timeout.connect(app.quit)
        deadline.start(6000)
        checker = QTimer()

        def _check():
            if not hero.isVisible():
                hero.show()  # leaked closeAllWindows, see above
            if counter.n > 10:
                app.quit()

        checker.timeout.connect(_check)
        checker.start(100)
        app.exec()
        checker.stop()
        deadline.stop()
        app.removeEventFilter(counter)
        hero.close()
        self.assertGreater(counter.n, 10,
                           f"hero orb painted only {counter.n}x in 6 s")

    def test_glow_radius_shrinks_at_level_2(self):
        """The painted atmosphere is smaller at level 2, present
        at both levels — degrade resolution, never presence.

        Measured, not asserted from source: render onto the dark
        Home background and read the atmosphere-only band (133-
        143 px from centre — outside every ring, inside the
        level-0 atmosphere). At level 0 the band is lit; at level
        2 it is exactly dark, while the orb itself still paints.
        (The widget needs WA_TranslucentBackground for render()
        onto a pixmap, or Qt fills the background opaque.)"""
        import math

        from PySide6.QtCore import Qt
        from PySide6.QtGui import QColor, QPixmap

        from gui.visualizer import OrbVisualizer

        def _band_lift(level):
            orb = OrbVisualizer()
            orb.resize(320, 320)
            orb.setAttribute(
                Qt.WidgetAttribute.WA_TranslucentBackground, True)
            orb.set_state("IDLE")
            for _ in range({0: 0, 2: 60}[level]):
                orb._watchdog.feed(60.0)
            if level:
                orb._note_degrade_level(level)
            canvas = QPixmap(320, 320)
            canvas.fill(QColor(4, 9, 14))
            orb.render(canvas)
            image = canvas.toImage()
            bg = 4 + 9 + 14
            total = 0
            for y in range(320):
                for x in range(320):
                    if 133 <= math.hypot(x - 160, y - 160) <= 143:
                        c = image.pixelColor(x, y)
                        total += (c.red() + c.green() + c.blue()) - bg
            return total

        self.assertGreater(_band_lift(0), 0)
        self.assertEqual(_band_lift(2), 0)


class TestAmbienceDegrade(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _app()

    def test_particle_field_levels(self):
        from gui.ambience import ParticleField

        field = ParticleField()
        field.resize(400, 300)
        field.show()
        self.assertEqual(field.particle_count(), 70)
        self.assertEqual(field.visible_particle_count(), 70)
        field.set_degrade_level(1)
        self.assertEqual(field.visible_particle_count(), 35)
        self.assertEqual(field._timer.interval(), 66)
        field.set_degrade_level(2)
        self.assertEqual(field.visible_particle_count(), 17)
        self.assertEqual(field._timer.interval(), 132)
        field.set_degrade_level(3)
        # Frozen, not removed: every mote still drawn, timer stopped.
        self.assertEqual(field.visible_particle_count(), 70)
        self.assertFalse(field.is_animating())
        # The freeze is the stopped timer: with no ticks, _t never
        # advances, so two reads are identical.
        before = field.particle_positions()
        self.assertEqual(field.particle_positions(), before)
        field.set_degrade_level(0)
        self.assertTrue(field.is_animating())
        self.assertEqual(field.visible_particle_count(), 70)

    def test_ribbon_levels(self):
        from gui.ambience import WaveformRibbon

        ribbon = WaveformRibbon()
        ribbon.set_degrade_level(2)
        self.assertEqual(ribbon.degrade_level, 2)
        self.assertEqual(ribbon._timer.interval(), 132)
        ribbon.set_degrade_level(0)
        self.assertEqual(ribbon._timer.interval(), 33)

    def test_motes_are_actually_visible(self):
        """P7 retune: alpha 55-120, radius 1.2-2.8 — the room
        feels lit. A render must show real lit pixels."""
        from gui.ambience import ParticleField

        field = ParticleField()
        for p in field._particles:
            self.assertGreaterEqual(p["alpha"], 55)
            self.assertLessEqual(p["alpha"], 120)
            self.assertGreaterEqual(p["radius"], 1.2)
            self.assertLessEqual(p["radius"], 2.8)
        field.resize(400, 300)
        field.show()
        # Render onto the real dark Home background: the motes
        # must lift real pixels above it (not just exist in a list).
        from PySide6.QtGui import QColor, QPixmap

        canvas = QPixmap(400, 300)
        canvas.fill(QColor(4, 9, 14))
        field.render(canvas)
        image = canvas.toImage()
        bg_sum = 4 + 9 + 14
        lit = 0
        for y in range(0, image.height(), 2):
            for x in range(0, image.width(), 2):
                c = image.pixelColor(x, y)
                if c.red() + c.green() + c.blue() > bg_sum + 20:
                    lit += 1
        # 70 motes + halos over 400x300: far above a bare handful.
        self.assertGreater(lit, 500)


class TestBackdropDegrade(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _app()

    def test_records_level_without_changing_paint(self):
        from gui.design_system.backdrop import HudBackdrop

        back = HudBackdrop()
        back.resize(400, 300)
        back.set_degrade_level(3)
        self.assertEqual(back.degrade_level, 3)
        pix = back.grab()
        self.assertFalse(pix.isNull())
        self.assertIsNotNone(back.cache_size)
        self.assertEqual(back.cache_size.width(), 400)


class TestGlowBudgetGuard(unittest.TestCase):
    """§3.7: never per-widget QGraphicsDropShadowEffect; radial
    gradients only on the orb (the one true gradient surface)."""

    def test_no_drop_shadow_in_p7_files(self):
        for rel in P7_FILES:
            src = (ROOT / rel).read_text(encoding="utf-8")
            self.assertNotIn("QGraphicsDropShadowEffect", src, rel)

    def test_radial_gradient_only_on_the_orb_or_cached(self):
        """§3.7: a radial gradient is painted per frame ONLY on
        the orb (the one true gradient surface). The backdrop's
        one use is inside _render — the cached-pixmap path, never
        paintEvent."""
        for rel in P7_FILES:
            src = (ROOT / rel).read_text(encoding="utf-8")
            if "QRadialGradient" in src:
                self.assertIn(rel, ("gui/visualizer_paint.py",
                                    "gui/mini_orb.py",
                                    "gui/design_system/backdrop.py"),
                              rel)
        back_src = (ROOT / "gui/design_system/backdrop.py").read_text(
            encoding="utf-8")
        paint_body = back_src.split("def paintEvent", 1)[1]
        self.assertNotIn("QRadialGradient", paint_body)

    def test_backdrop_still_cached(self):
        _app()
        from gui.design_system.backdrop import HudBackdrop

        back = HudBackdrop()
        back.resize(200, 200)
        back.grab()
        first = back.cache_size
        back.grab()
        self.assertEqual(back.cache_size, first)


class TestMicaAttempt(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _app()

    def test_attempt_refuses_honestly_off_windows(self):
        from gui import dwm_backdrops as d

        from PySide6.QtWidgets import QWidget

        self.assertFalse(d.is_supported())
        attempt = d.attempt_mica(QWidget())
        self.assertFalse(attempt.attempted)
        self.assertFalse(attempt.applied)
        self.assertEqual(attempt.blocked_by, "platform")
        self.assertEqual(attempt.screenshot_verdict, "OWED")

    def test_shell_preconditions(self):
        from gui import dwm_backdrops as d

        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QWidget

        plain = QWidget()
        check = d.check_shell_translucent(plain)
        self.assertTrue(check["blocked"])
        self.assertFalse(check["translucent_attribute"])

        opaque = QWidget()
        opaque.setAttribute(
            Qt.WidgetAttribute.WA_TranslucentBackground, True)
        opaque.setStyleSheet("QMainWindow { background-color: #04090E; }")
        check = d.check_shell_translucent(opaque)
        self.assertTrue(check["blocked"])
        self.assertTrue(check["translucent_attribute"])
        self.assertTrue(any("QMainWindow" in r
                            for r in check["opaque_rules"]))
        self.assertIn("style_sheet.py:17", check["what_unblocks"])

        clear = QWidget()
        clear.setAttribute(
            Qt.WidgetAttribute.WA_TranslucentBackground, True)
        clear.setStyleSheet(
            "QMainWindow { background-color: transparent; }")
        check = d.check_shell_translucent(clear)
        self.assertFalse(check["blocked"])
        self.assertEqual(check["opaque_rules"], [])

    def test_no_mica_in_ui_copy(self):
        """A2 fallback: if Mica fails, every mention of Mica is
        deleted from UI copy. Verified: no mention exists outside
        dwm_backdrops.py itself (the module that implements it).
        Word-boundary match — 'dynamically' is not a mention."""
        import re

        hits = []
        for path in (ROOT / "gui").rglob("*.py"):
            if path.name == "dwm_backdrops.py":
                continue
            for i, line in enumerate(
                    path.read_text(encoding="utf-8", errors="ignore")
                    .splitlines(), 1):
                if re.search(r"\bmica\b", line, re.IGNORECASE):
                    hits.append(f"{path.relative_to(ROOT)}:{i}: {line}")
        self.assertEqual(hits, [])


class TestMiniOrbDegrade(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _app()

    def test_canvas_degrade_rate(self):
        from gui.mini_orb import _AuraMiniCanvas

        canvas = _AuraMiniCanvas()
        self.assertEqual(canvas._timer.interval(), 33)
        canvas.set_degrade_level(1)
        self.assertEqual(canvas._timer.interval(), 66)
        self.assertEqual(canvas.degrade_level, 1)
        canvas.set_degrade_level(2)
        self.assertEqual(canvas._timer.interval(), 132)
        self.assertEqual(canvas._degrade_glow_scale, 0.5)
        canvas.set_degrade_level(3)
        self.assertEqual(canvas._timer.interval(), 132)
        # The mini orb never freezes: it keeps ticking.
        self.assertTrue(canvas._timer.isActive())


if __name__ == "__main__":
    unittest.main()
