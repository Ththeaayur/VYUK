"""Wave 5 mini orb — Proactive nudge + watching light (plan §4.6).

Offscreen Qt tests (QT_QPA_PLATFORM=offscreen). No real mic, no
real audio, no live session, no main window, no real briefing
pipeline, no real job engine:

* Core (pure) — collect_waiting names its real sources: briefing
  (enabled, time passed, unplayed), reminders due today from the
  scheduler read, missed jobs from the engine's persisted missed
  log + the scheduler's missed-reminder history; briefing sorts
  first; a dead source contributes zero items, never a crash and
  never an invented item. Dismiss claims the day via
  claim_nudge_day (second claim refused); a 2FA code in a
  reminder label is redacted before it is ever spoken.
* Fullscreen + quiet (pure) — the foreground rect covering the
  primary monitor is fullscreen; a windowed foreground is not;
  an unknown rect / unknown monitor is NOT fullscreen, never a
  guess. may_pulse fires only with waiting items, quiet hours
  allowing, and no fullscreen.
* Widget (real MiniOrb) — the amber nudge ring paints brighter
  with the pulse on than off (differential pixel sample); the
  watching ring is a steady pale ring, distinct from the pulse;
  fullscreen dims to 0.3; the Dismiss row appears only while a
  nudge waits and fires on_dismiss_nudge.
* Window dispatch (presence mixin on a fake host) — the tap
  precedence from core/mini_orb_nudge.py: watching-on + idle tap
  disarms (never arms); SPEAKING still interrupts (watching
  stays on); a running chain still stops (disarm does not steal
  the tap); a waiting nudge is heard on tap (briefing first);
  a second tap within the dismiss window dismisses (recorded);
  quiet hours / fullscreen suppress the pulse; dismiss clears
  the pulse and records the claim.

Qt tests skip on system python3 (no PySide6 there); pure checks
run on both interpreters.
"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import datetime
import json
import math
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

TREE = Path(__file__).resolve().parent.parent

_ADDED_VA_MODULES = []

# Assigned in setUpModule (module-level imports run before it).
nudge = None
daily_count = None


def setUpModule():
    global nudge, daily_count
    for key, path in (
        ("voice_assistant", str(TREE)),
        ("voice_assistant.core", str(TREE / "core")),
        ("voice_assistant.gui", str(TREE / "gui")),
    ):
        if key not in sys.modules:
            pkg = types.ModuleType(key)
            pkg.__path__ = [path]
            sys.modules[key] = pkg
            _ADDED_VA_MODULES.append(key)
    nudge = importlib.import_module(
        "voice_assistant.core.mini_orb_nudge")
    daily_count = importlib.import_module(
        "voice_assistant.core.daily_count")


def tearDownModule():
    for key in _ADDED_VA_MODULES:
        if not any(name.startswith(key + ".")
                   for name in sys.modules):
            sys.modules.pop(key, None)
    _ADDED_VA_MODULES.clear()


try:
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QImage
    from PySide6.QtWidgets import QApplication
    QT_AVAILABLE = True
except Exception:  # noqa: BLE001 — system python has no PySide6
    QT_AVAILABLE = False

import importlib

NOW = datetime.datetime(2026, 12, 6, 9, 0, 0)  # 09:00, after 07:30


def _reminders_fn(entries):
    def _fn():
        return list(entries), None
    return _fn


def _missed_fn(entries):
    def _fn():
        return list(entries), {}
    return _fn


# ---------------------------------------------------------------------------
# Core: waiting items
# ---------------------------------------------------------------------------

class CollectWaitingTests(unittest.TestCase):
    def test_briefing_first_then_reminder_then_missed(self):
        out = nudge.collect_waiting(
            NOW,
            briefing={"enabled": True, "time": "07:30",
                      "claimed_today": False},
            reminders_fn=_reminders_fn([
                {"label": "Call mum", "fire_at": "2026-12-06 08:30",
                 "status": "pending"},
                {"label": "Later", "fire_at": "2026-12-06 10:00",
                 "status": "pending"},
            ]),
            missed_fn=_missed_fn([
                {"job_id": "daily_digest", "label": "daily_digest",
                 "kind": "cron", "scheduled_at": "2026-12-06 07:00",
                 "reason": "missed"},
            ]))
        kinds = [i["kind"] for i in out["items"]]
        self.assertEqual(
            kinds, ["briefing", "reminder", "missed_job"])
        self.assertEqual(out["counts"]["total"], 3)
        self.assertEqual(out["items"][0]["label"],
                         "Your morning briefing is ready.")
        # The briefing has no fixed line: the window plays the
        # real briefing instead of a baked sentence.
        self.assertIsNone(out["items"][0]["speak"])

    def test_no_waiting_items_no_pulse_inputs(self):
        out = nudge.collect_waiting(
            NOW,
            briefing={"enabled": True, "time": "07:30",
                      "claimed_today": True},
            reminders_fn=_reminders_fn([]),
            missed_fn=_missed_fn([]))
        self.assertEqual(out["items"], [])
        self.assertEqual(out["counts"]["total"], 0)

    def test_briefing_not_yet_due_is_not_waiting(self):
        out = nudge.collect_waiting(
            datetime.datetime(2026, 12, 6, 7, 0, 0),
            briefing={"enabled": True, "time": "07:30",
                      "claimed_today": False},
            reminders_fn=_reminders_fn([]),
            missed_fn=_missed_fn([]))
        self.assertEqual(out["items"], [])

    def test_briefing_disabled_is_not_waiting(self):
        out = nudge.collect_waiting(
            NOW,
            briefing={"enabled": False, "time": "07:30",
                      "claimed_today": False},
            reminders_fn=_reminders_fn([]),
            missed_fn=_missed_fn([]))
        self.assertEqual(out["items"], [])

    def test_future_and_done_reminders_are_not_waiting(self):
        out = nudge.collect_waiting(
            NOW,
            briefing=None,
            reminders_fn=_reminders_fn([
                {"label": "Future", "fire_at": "2026-12-06 10:00",
                 "status": "pending"},
                {"label": "Done", "fire_at": "2026-12-06 08:00",
                 "status": "done"},
                {"label": "Yesterday",
                 "fire_at": "2026-12-05 08:00", "status": "pending"},
            ]),
            missed_fn=_missed_fn([]))
        self.assertEqual(out["items"], [])

    def test_dead_sources_contribute_zero_never_raise(self):
        def _boom():
            raise RuntimeError("scheduler down")

        out = nudge.collect_waiting(
            NOW, briefing=None, reminders_fn=_boom,
            missed_fn=_boom)
        self.assertEqual(out["items"], [])
        self.assertIn("reminders", out["errors"])
        self.assertIn("missed_jobs", out["errors"])

    def test_reminder_label_with_2fa_code_is_redacted(self):
        out = nudge.collect_waiting(
            NOW,
            briefing=None,
            reminders_fn=_reminders_fn([
                {"label": "My code is 482913", "fire_at": "2026-12-06 08:00",
                 "status": "pending"},
            ]),
            missed_fn=_missed_fn([]))
        self.assertEqual(len(out["items"]), 1)
        spoken = out["items"][0]["speak"]
        self.assertNotIn("482913", spoken)
        self.assertIn("•••", spoken)

    def test_missed_job_label_is_its_job_id_never_invented(self):
        out = nudge.collect_waiting(
            NOW,
            briefing=None,
            reminders_fn=_reminders_fn([]),
            missed_fn=_missed_fn([
                {"job_id": "daily_digest", "kind": "cron",
                 "scheduled_at": "2026-12-06 07:00",
                 "reason": "missed"},
            ]))
        self.assertEqual(len(out["items"]), 1)
        self.assertEqual(out["items"][0]["kind"], "missed_job")
        self.assertIn("daily_digest", out["items"][0]["label"])


# ---------------------------------------------------------------------------
# Core: dismiss record
# ---------------------------------------------------------------------------

class DismissTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store = daily_count.DailyCountStore(
            Path(self._tmp.name) / "daily_count.json")

    def tearDown(self):
        self._tmp.cleanup()

    def test_dismiss_claims_the_day_once(self):
        first = nudge.dismiss_nudge(store=self.store,
                                    today="2026-12-06")
        self.assertTrue(first["ok"])
        self.assertEqual(first["outcome"], "dismissed")
        self.assertTrue(nudge.nudge_claimed_today(
            store=self.store, today="2026-12-06"))
        second = nudge.dismiss_nudge(store=self.store,
                                     today="2026-12-06")
        self.assertFalse(second["ok"])
        self.assertTrue(second["already_claimed"])
        # Another day is a fresh claim, not blocked by today.
        self.assertFalse(nudge.nudge_claimed_today(
            store=self.store, today="2026-12-07"))

    def test_today_iso_is_kolkata_shaped(self):
        today = nudge.today_iso()
        self.assertRegex(today, r"^\d{4}-\d{2}-\d{2}$")


# ---------------------------------------------------------------------------
# Core: fullscreen + quiet + the pulse decision
# ---------------------------------------------------------------------------

class FullscreenTests(unittest.TestCase):
    SCREEN = (0, 0, 1920, 1080)

    def test_covering_foreground_is_fullscreen(self):
        full, _reason = nudge.foreground_is_fullscreen(
            rect_fn=lambda: (0, 0, 1920, 1080),
            screen_fn=lambda: self.SCREEN)
        self.assertTrue(full)

    def test_windowed_foreground_is_not_fullscreen(self):
        full, _reason = nudge.foreground_is_fullscreen(
            rect_fn=lambda: (100, 100, 1500, 900),
            screen_fn=lambda: self.SCREEN)
        self.assertFalse(full)

    def test_unknown_rect_is_not_fullscreen(self):
        full, reason = nudge.foreground_is_fullscreen(
            rect_fn=lambda: None,
            screen_fn=lambda: self.SCREEN)
        self.assertFalse(full)
        self.assertIn("no foreground", reason)

    def test_unknown_screen_is_not_fullscreen(self):
        full, _reason = nudge.foreground_is_fullscreen(
            rect_fn=lambda: (0, 0, 1920, 1080),
            screen_fn=lambda: None)
        self.assertFalse(full)

    def test_maximised_with_taskbar_gap_is_not_fullscreen(self):
        # A maximised window leaves the taskbar visible: it does
        # not cover the monitor, so it must not dim the orb.
        full, _reason = nudge.foreground_is_fullscreen(
            rect_fn=lambda: (0, 0, 1920, 1040),
            screen_fn=lambda: self.SCREEN)
        self.assertFalse(full)


class MayPulseTests(unittest.TestCase):
    WAITING = {"items": [{"kind": "reminder", "id": "r",
                          "label": "Reminder: x", "speak": "x."}],
               "counts": {"total": 1}, "sources": {}, "errors": {}}
    EMPTY = {"items": [], "counts": {"total": 0},
             "sources": {}, "errors": {}}

    def test_nothing_waiting_no_pulse(self):
        out = nudge.may_pulse(
            self.EMPTY, notify_fn=lambda now: (True, ""),
            rect_fn=lambda: (100, 100, 1500, 900),
            screen_fn=lambda: (0, 0, 1920, 1080))
        self.assertFalse(out["pulse"])
        self.assertEqual(out["reason"], "nothing is waiting")

    def test_waiting_allowed_windowed_pulses(self):
        out = nudge.may_pulse(
            self.WAITING, notify_fn=lambda now: (True, ""),
            rect_fn=lambda: (100, 100, 1500, 900),
            screen_fn=lambda: (0, 0, 1920, 1080))
        self.assertTrue(out["pulse"])
        self.assertFalse(out["fullscreen"])
        self.assertFalse(out["quiet"])

    def test_quiet_hours_hold_the_pulse(self):
        out = nudge.may_pulse(
            self.WAITING,
            notify_fn=lambda now: (False, "quiet hours are on"),
            rect_fn=lambda: (100, 100, 1500, 900),
            screen_fn=lambda: (0, 0, 1920, 1080))
        self.assertFalse(out["pulse"])
        self.assertTrue(out["quiet"])

    def test_fullscreen_stops_the_pulse(self):
        out = nudge.may_pulse(
            self.WAITING, notify_fn=lambda now: (True, ""),
            rect_fn=lambda: (0, 0, 1920, 1080),
            screen_fn=lambda: (0, 0, 1920, 1080))
        self.assertFalse(out["pulse"])
        self.assertTrue(out["fullscreen"])

    def test_unreadable_quiet_gate_allows(self):
        # A broken quiet store must never silence the user.
        def _boom(now):
            raise RuntimeError("store gone")

        allowed, _reason = nudge.notify_allowed_now(notify_fn=_boom)
        self.assertTrue(allowed)


# ---------------------------------------------------------------------------
# Widget: real MiniOrb offscreen
# ---------------------------------------------------------------------------

@unittest.skipUnless(QT_AVAILABLE, "PySide6 not available")
class MiniOrbWidgetTests(unittest.TestCase):
    def setUp(self):
        from gui.mini_orb import MiniOrb

        self.app = QApplication.instance() or QApplication([])
        self.orb = MiniOrb()
        self.orb.set_state("IDLE")
        self.orb.show()
        self.app.processEvents()

    def tearDown(self):
        self.orb.hide()
        self.orb.deleteLater()
        self.app.processEvents()

    def _render_band_scores(self):
        """(amber, pale, outer_brightness) from a fresh grab of
        the canvas. Amber = high R, mid G, low B (the #FFB020
        pulse) in the 1.14x band; pale = all channels high in the
        same band; outer_brightness = the summed channel values
        in the 1.22x annulus (43–46.5 px from centre), where the
        steady watching ring sits — summed, not thresholded,
        because antialiasing blends the pale ring with the dark
        background and no single threshold is honest."""
        canvas = self.orb.visualizer
        pixmap = canvas.grab()
        image = pixmap.toImage().convertToFormat(
            QImage.Format.Format_RGB32)
        cx, cy = 46, 46
        amber = 0
        pale = 0
        outer = 0
        for y in range(image.height()):
            for x in range(image.width()):
                r = math.hypot(x - cx, y - cy)
                pixel = image.pixel(x, y)
                red = (pixel >> 16) & 0xFF
                green = (pixel >> 8) & 0xFF
                blue = pixel & 0xFF
                if 38.0 <= r <= 46.0:
                    if red > 180 and 100 < green < 210 and blue < 110:
                        amber += 1
                    if red > 200 and green > 220 and blue > 200:
                        pale += 1
                if 43.0 <= r <= 46.5:
                    outer += red + green + blue
        return amber, pale, outer

    def test_nudge_pulse_paints_an_amber_ring(self):
        # Breathe at its peak so the pulse alpha is at its max.
        self.orb.visualizer.breathe_phase = math.pi / 2
        self.orb.set_nudge(False)
        self.orb.visualizer.repaint()
        self.app.processEvents()
        off_amber, _off_pale, _off_outer = self._render_band_scores()
        self.orb.set_nudge(True, label="Reminder: Call mum")
        self.orb.visualizer.breathe_phase = math.pi / 2
        self.orb.visualizer.repaint()
        self.app.processEvents()
        on_amber, _on_pale, _on_outer = self._render_band_scores()
        self.assertTrue(self.orb.nudge_waiting)
        self.assertTrue(self.orb.visualizer.nudge_waiting)
        self.assertGreater(on_amber, off_amber,
                           "the amber pulse ring must paint pixels "
                           "the unpulsed orb does not")

    def test_watching_light_is_a_steady_pale_ring(self):
        self.orb.set_watching(False)
        self.orb.visualizer.repaint()
        self.app.processEvents()
        _off_amber, _off_pale, off_outer = self._render_band_scores()
        self.orb.set_watching(True)
        self.orb.visualizer.repaint()
        self.app.processEvents()
        _on_amber, _on_pale, on_outer = self._render_band_scores()
        self.assertTrue(self.orb.visualizer.watching)
        self.assertGreater(on_outer, off_outer,
                           "the watching ring must brighten the "
                           "outer annulus the idle orb leaves dark")

    def test_fullscreen_dims_to_0_3_never_hides(self):
        self.orb.set_fullscreen_dim(True)
        self.assertAlmostEqual(self.orb.windowOpacity(), 0.3, places=2)
        self.assertTrue(self.orb.isVisible())
        self.orb.set_fullscreen_dim(False)
        self.assertAlmostEqual(self.orb.windowOpacity(), 1.0, places=2)

    def test_dismiss_row_only_while_a_nudge_waits(self):
        fired = []
        self.orb.on_dismiss_nudge = lambda: fired.append(True)
        self.orb.set_nudge(False)
        menu = self.orb.build_context_menu()
        labels = [a.text() for a in menu.actions()]
        self.assertNotIn("Dismiss nudge", labels)
        self.orb.set_nudge(True, label="Reminder: Call mum")
        menu = self.orb.build_context_menu()
        labels = [a.text() for a in menu.actions()]
        self.assertIn("Dismiss nudge", labels)
        for action in menu.actions():
            if action.text() == "Dismiss nudge":
                action.trigger()
        self.assertEqual(fired, [True])


# ---------------------------------------------------------------------------
# Window dispatch — presence mixin on a fake host
# ---------------------------------------------------------------------------

@unittest.skipUnless(QT_AVAILABLE, "PySide6 not available")
class WindowDispatchTests(unittest.TestCase):
    def setUp(self):
        from gui.window_memory_presence import MemoryPresenceMixin

        self.app = QApplication.instance() or QApplication([])

        class _FakeMini:
            def __init__(outer):
                outer.notes = []
                outer.nudge_calls = []
                outer.watching_calls = []
                outer.dim_calls = []

            def flash_status_note(outer, note, ms=2500):
                outer.notes.append(note)

            def set_nudge(outer, waiting, label=""):
                outer.nudge_calls.append((bool(waiting), label))

            def set_watching(outer, on):
                outer.watching_calls.append(bool(on))

            def set_fullscreen_dim(outer, on):
                outer.dim_calls.append(bool(on))

            def has_hud_content(outer):
                return False

            def is_hud_expanded(outer):
                return False

        class _FakeHost(MemoryPresenceMixin):
            def __init__(outer):
                outer.mini_orb = _FakeMini()
                outer.spoken = []
                outer.system_lines = []
                outer.talked = 0
                outer.briefings_played = 0
                outer.watch_sets = []
                outer.interrupted = 0
                outer._status_raw = "IDLE"
                outer._live_coord = None
                outer.activated = False
                outer.settings = None
                outer._mini_orb_nudge_items = []
                outer._mini_orb_nudge_waiting = False
                outer._mini_orb_nudge_heard_at = 0.0
                outer._mini_orb_watching = False
                outer._mini_orb_fullscreen = False
                outer._mini_orb_last_interrupt_at = 0.0
                outer._briefing_fired_date = None

            def _mini_orb_say(outer, text):
                outer.spoken.append(text)

            def _add_system(outer, text, msg_id=None):
                outer.system_lines.append(text)

            def _mini_orb_activated(outer):
                outer.activated = True

            def _mini_orb_live_coordinator(outer):
                return outer._live_coord

            def _mini_orb_is_connected(outer):
                return True

            def _mini_orb_click_talk(outer):
                outer.talked += 1

            def _mini_orb_interrupt_speech(outer):
                outer.interrupted += 1

            def _play_briefing(outer):
                outer.briefings_played += 1

            def _set_watch_mode(outer, enabled, source=""):
                outer.watch_sets.append((bool(enabled), source))

        self.host = _FakeHost()
        self._tmp = tempfile.TemporaryDirectory()
        self.store = daily_count.DailyCountStore(
            Path(self._tmp.name) / "daily_count.json")
        self.va_nudge = importlib.import_module(
            "voice_assistant.core.mini_orb_nudge")
        self._patches = []
        # Capture the REAL dismiss before patching: a lambda that
        # calls nudge.dismiss_nudge would call itself (the patched
        # attribute) and recurse — the mixin swallows the
        # RecursionError and clears without recording.
        _real_dismiss = nudge.dismiss_nudge
        patch = mock.patch.object(
            self.va_nudge, "dismiss_nudge",
            lambda store=None, today=None: _real_dismiss(
                store=self.store, today=today or "2026-12-06"))
        patch.start()
        self._patches.append(patch)
        self.addCleanup(lambda: [p.stop() for p in self._patches])
        self.addCleanup(self._tmp.cleanup)

    def _reminder_items(self):
        return [{"kind": "reminder", "id": "reminder:Call mum|08:30",
                 "label": "Reminder: Call mum",
                 "speak": "Reminder: Call mum."}]

    def test_tap_while_watching_disarms_never_arms(self):
        self.host._mini_orb_watching = True
        self.host._mini_orb_tap()
        self.assertEqual(self.host.watch_sets, [(False, "mini-orb")])
        self.assertFalse(self.host._mini_orb_watching)
        self.assertEqual(self.host.talked, 0)
        self.assertTrue(any("Stopped watching" in s
                            for s in self.host.spoken))
        # And no tap in this suite ever arms watching.
        self.assertNotIn(True, [w for w, _s in self.host.watch_sets])

    def test_tap_while_speaking_interrupts_not_disarm(self):
        self.host._mini_orb_watching = True
        self.host._status_raw = "SPEAKING"
        self.host._mini_orb_tap()
        self.assertEqual(self.host.interrupted, 1)
        self.assertEqual(self.host.watch_sets, [])
        self.assertTrue(self.host._mini_orb_watching)

    def test_tap_while_chain_runs_stops_not_disarm(self):
        class _Task:
            id = "t1"

        class _Coord:
            def live_task(self):
                return _Task()

            def cancel_task(self, task_id):
                return True

            def get_task(self, task_id):
                return None

        self.host._live_coord = _Coord()
        self.host._mini_orb_watching = True
        self.host._mini_orb_tap()
        self.assertEqual(self.host.watch_sets, [])
        self.assertTrue(self.host._mini_orb_watching)
        self.assertTrue(any("Stopped" in n
                            for n in self.host.mini_orb.notes))

    def test_tap_hears_waiting_reminder_briefing_first(self):
        self.host._mini_orb_nudge_waiting = True
        self.host._mini_orb_nudge_items = [
            {"kind": "briefing", "id": "briefing:2026-12-06",
             "label": "Your morning briefing is ready.",
             "speak": None},
        ] + self._reminder_items()
        self.host._mini_orb_tap()
        self.assertEqual(self.host.briefings_played, 1)
        self.assertEqual(self.host.talked, 0)
        self.assertGreater(self.host._mini_orb_nudge_heard_at, 0.0)
        # Hearing the briefing does not dismiss the reminder
        # behind it: the pulse stays until dismiss.
        self.assertTrue(self.host._mini_orb_nudge_waiting)

    def test_tap_hears_reminder_when_no_briefing(self):
        self.host._mini_orb_nudge_waiting = True
        self.host._mini_orb_nudge_items = self._reminder_items()
        self.host._mini_orb_tap()
        self.assertTrue(any("Reminder: Call mum" in s
                            for s in self.host.spoken))
        self.assertEqual(self.host.talked, 0)

    def test_second_tap_within_window_dismisses_and_records(self):
        self.host._mini_orb_nudge_waiting = True
        self.host._mini_orb_nudge_items = self._reminder_items()
        self.host._mini_orb_tap()  # hear
        self.assertTrue(any("Reminder: Call mum" in s
                            for s in self.host.spoken))
        self.host._mini_orb_tap()  # dismiss (within 60 s)
        self.assertFalse(self.host._mini_orb_nudge_waiting)
        self.assertEqual(self.host._mini_orb_nudge_items, [])
        self.assertTrue(nudge.nudge_claimed_today(
            store=self.store, today="2026-12-06"))
        self.assertTrue(any("Dismissed" in s
                            for s in self.host.spoken))
        self.assertEqual(self.host.talked, 0)
        self.assertIn((False, ""), self.host.mini_orb.nudge_calls)

    def test_tap_after_window_hears_again_not_dismisses(self):
        self.host._mini_orb_nudge_waiting = True
        self.host._mini_orb_nudge_items = self._reminder_items()
        self.host._mini_orb_tap()  # hear
        # 61 s later the dismiss window has closed: the tap hears
        # the still-waiting nudge again (the pulse still owns the
        # idle tap until it is dismissed — right-click -> Dismiss
        # is the path after the window closes), it does not talk
        # and it does not dismiss.
        self.host._mini_orb_nudge_heard_at = (
            time.monotonic() - 61.0)
        self.host._mini_orb_tap()
        self.assertEqual(self.host.talked, 0)
        self.assertTrue(self.host._mini_orb_nudge_waiting)
        self.assertEqual(
            sum("Reminder: Call mum" in s for s in self.host.spoken),
            2)

    def test_dismiss_method_records_and_clears(self):
        self.host._mini_orb_nudge_waiting = True
        self.host._mini_orb_nudge_items = self._reminder_items()
        self.assertTrue(self.host._mini_orb_dismiss_nudge())
        self.assertFalse(self.host._mini_orb_nudge_waiting)
        self.assertTrue(nudge.nudge_claimed_today(
            store=self.store, today="2026-12-06"))

    def test_refresh_pulses_for_waiting_items(self):
        waiting = {"items": self._reminder_items(),
                   "counts": {"total": 1}, "sources": {}, "errors": {}}
        with mock.patch.object(
                self.va_nudge, "collect_waiting",
                return_value=waiting), mock.patch.object(
                self.va_nudge, "may_pulse",
                return_value={"pulse": True, "fullscreen": False,
                              "quiet": False, "reason": "1 waiting"}), \
            mock.patch.object(
                self.va_nudge, "foreground_is_fullscreen",
                return_value=(False, "windowed")), mock.patch.object(
                self.va_nudge, "nudge_claimed_today",
                return_value=False), mock.patch.object(
                self.va_nudge, "today_iso", return_value="2026-12-06"):
            self.host._mini_orb_nudge_refresh()
        self.assertTrue(self.host._mini_orb_nudge_waiting)
        self.assertIn((True, "Reminder: Call mum"),
                      self.host.mini_orb.nudge_calls)
        self.assertIn(False, self.host.mini_orb.dim_calls)

    def test_refresh_suppresses_pulse_in_quiet_hours(self):
        waiting = {"items": self._reminder_items(),
                   "counts": {"total": 1}, "sources": {}, "errors": {}}
        with mock.patch.object(
                self.va_nudge, "collect_waiting",
                return_value=waiting), mock.patch.object(
                self.va_nudge, "may_pulse",
                return_value={"pulse": False, "fullscreen": False,
                              "quiet": True,
                              "reason": "quiet hours are on"}), \
            mock.patch.object(
                self.va_nudge, "foreground_is_fullscreen",
                return_value=(False, "windowed")), mock.patch.object(
                self.va_nudge, "nudge_claimed_today",
                return_value=False), mock.patch.object(
                self.va_nudge, "today_iso", return_value="2026-12-06"):
            self.host._mini_orb_nudge_refresh()
        self.assertFalse(self.host._mini_orb_nudge_waiting)
        # The items wait (held, not dropped): they are still listed.
        self.assertEqual(len(self.host._mini_orb_nudge_items), 1)

    def test_refresh_dims_and_stops_pulse_when_fullscreen(self):
        waiting = {"items": self._reminder_items(),
                   "counts": {"total": 1}, "sources": {}, "errors": {}}
        with mock.patch.object(
                self.va_nudge, "collect_waiting",
                return_value=waiting), mock.patch.object(
                self.va_nudge, "may_pulse",
                return_value={"pulse": False, "fullscreen": True,
                              "quiet": False,
                              "reason": "foreground covers"}), \
            mock.patch.object(
                self.va_nudge, "foreground_is_fullscreen",
                return_value=(True, "foreground covers")), \
            mock.patch.object(
                self.va_nudge, "nudge_claimed_today",
                return_value=False), mock.patch.object(
                self.va_nudge, "today_iso", return_value="2026-12-06"):
            self.host._mini_orb_nudge_refresh()
        self.assertFalse(self.host._mini_orb_nudge_waiting)
        self.assertTrue(self.host._mini_orb_fullscreen)
        self.assertIn(True, self.host.mini_orb.dim_calls)

    def test_refresh_shows_watching_light_from_switchboard(self):
        with mock.patch.object(
                self.va_nudge, "collect_waiting",
                return_value={"items": [], "counts": {"total": 0},
                              "sources": {}, "errors": {}}), \
            mock.patch.object(
                self.va_nudge, "may_pulse",
                return_value={"pulse": False, "fullscreen": False,
                              "quiet": False, "reason": "nothing"}), \
            mock.patch.object(
                self.va_nudge, "foreground_is_fullscreen",
                return_value=(False, "windowed")), mock.patch.object(
                self.va_nudge, "nudge_claimed_today",
                return_value=False), mock.patch.object(
                self.va_nudge, "today_iso", return_value="2026-12-06"):
            # The switchboard read goes through gui_facade; patch
            # the facade copy the refresh imports.
            import voice_assistant.core.gui_facade as _facade

            with mock.patch.object(
                    _facade.screen_watch, "watch_enabled",
                    return_value=True):
                self.host._mini_orb_nudge_refresh()
        self.assertTrue(self.host._mini_orb_watching)
        self.assertIn(True, self.host.mini_orb.watching_calls)
    def test_refresh_no_pulse_when_nothing_waits(self):
        with mock.patch.object(
                self.va_nudge, "collect_waiting",
                return_value={"items": [], "counts": {"total": 0},
                              "sources": {}, "errors": {}}), \
            mock.patch.object(
                self.va_nudge, "may_pulse",
                return_value={"pulse": False, "fullscreen": False,
                              "quiet": False,
                              "reason": "nothing is waiting"}), \
            mock.patch.object(
                self.va_nudge, "foreground_is_fullscreen",
                return_value=(False, "windowed")), mock.patch.object(
                self.va_nudge, "nudge_claimed_today",
                return_value=False), mock.patch.object(
                self.va_nudge, "today_iso", return_value="2026-12-06"):
            self.host._mini_orb_nudge_refresh()
        self.assertFalse(self.host._mini_orb_nudge_waiting)
        self.assertIn((False, ""), self.host.mini_orb.nudge_calls)


# ---------------------------------------------------------------------------
# Real window — the actual MainWindow, built offscreen by the chat-UI
# harness, so _init_presence runs for real: a typo in the Wave 5
# wiring would trip its try/except and leave mini_orb None.
# ---------------------------------------------------------------------------

@unittest.skipUnless(QT_AVAILABLE, "PySide6 not available")
class RealWindowWiringTests(unittest.TestCase):
    def test_real_window_wires_wave5_orb_callbacks(self):
        from tests.test_chat_ui import WindowStreamTests

        base = WindowStreamTests(
            "test_chunks_stream_then_finalise_with_the_full_text")
        base.setUp()
        try:
            window = base.window
            mini = getattr(window, "mini_orb", None)
            self.assertIsNotNone(
                mini, "mini orb missing — _init_presence failed")
            self.assertEqual(mini.on_dismiss_nudge.__name__,
                             "_mini_orb_dismiss_nudge")
            # Wave 1/3/4 callbacks still wired beside it.
            self.assertEqual(mini.on_click.__name__, "_mini_orb_tap")
            self.assertEqual(mini.on_talk.__name__,
                             "_mini_orb_menu_talk")
            self.assertEqual(mini.on_context_action.__name__,
                             "_mini_orb_context_action")
        finally:
            base.tearDown()
            for key, path in (
                ("voice_assistant", str(TREE)),
                ("voice_assistant.core", str(TREE / "core")),
                ("voice_assistant.gui", str(TREE / "gui")),
            ):
                if key not in sys.modules:
                    pkg = types.ModuleType(key)
                    pkg.__path__ = [path]
                    sys.modules[key] = pkg
                    if key not in _ADDED_VA_MODULES:
                        _ADDED_VA_MODULES.append(key)


if __name__ == "__main__":
    unittest.main()
