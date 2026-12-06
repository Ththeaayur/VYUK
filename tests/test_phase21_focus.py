"""Phase 21 §6 — Focus mode (rung 1, soft, only).

Close/minimise the owner's distraction list + quiet hours + a
timer, with a release that reverses everything applied. Soft
focus does not enforce (L-21-15): reopening a distractor
mid-session is allowed, and focus_status names it and asks.
Rung 2 (browser block) waits on the extension; rung 3 (hard
enforcement) waits on the owner decision D-21-3 — no code for
either exists here.
"""

import datetime
import json
import pathlib
import tempfile
import unittest

from core import phase21_tools as p21
from core.daily_quiet import QuietHours
from core.scheduler import ProactiveScheduler


class _FocusInjected(unittest.TestCase):
    def setUp(self):
        self._saved = dict(p21._PHASE21_INJECT)
        self._saved_data_dir = p21._DATA_DIR
        self._tmp = tempfile.TemporaryDirectory()
        self._data = tempfile.TemporaryDirectory()
        p21._DATA_DIR = pathlib.Path(self._data.name)
        base = pathlib.Path(self._tmp.name)
        self.sched = ProactiveScheduler(
            store_path=base / "reminders.json")
        self.quiet = QuietHours(str(base / "daily.json"))
        # Real now: the scheduler's own clock is real, so a fixed
        # past "now" would make every timer a past-time refusal.
        self.now = datetime.datetime.now().replace(microsecond=0)
        self.until = self.now + datetime.timedelta(minutes=60)
        p21._PHASE21_INJECT["scheduler"] = lambda: self.sched
        p21._PHASE21_INJECT["quiet"] = lambda: self.quiet
        p21._PHASE21_INJECT["now"] = lambda: self.now
        self.windows = ["Discord", "Spotify"]
        self.minimised = set()
        p21._PHASE21_INJECT["window_control"] = self._window_control

    def tearDown(self):
        p21._PHASE21_INJECT.clear()
        p21._PHASE21_INJECT.update(self._saved)
        p21._DATA_DIR = self._saved_data_dir
        self._tmp.cleanup()
        self._data.cleanup()

    def _window_control(self, action, title=""):
        if action == "list":
            if not self.windows:
                return "No visible windows with titles were found."
            lines = ["Open windows (%d):" % len(self.windows)]
            lines += ["• " + w for w in self.windows]
            return "\n".join(lines)
        if action in ("minimize", "close"):
            if title in self.windows:
                self.windows.remove(title)
                if action == "minimize":
                    self.minimised.add(title)
                return f"{action}d '{title}'."
            return f"Could not find '{title}' anywhere."
        if action == "focus":
            if title in self.minimised:
                self.minimised.discard(title)
                self.windows.append(title)
                return f"Focused '{title}'."
            if title in self.windows:
                return f"Focused '{title}'."
            return f"Could not find '{title}' anywhere."
        return f"Unknown window action: '{action}'."

    def _ok(self, out):
        data = json.loads(out)
        self.assertTrue(data["ok"], out)
        return data


class TestStartFocus(_FocusInjected):
    def test_first_run_asks_for_list_and_mode(self):
        out = p21.start_focus_handler(minutes=60)
        message = json.loads(out)["message"]
        self.assertIn("what distracts you", message)
        self.assertIn("close those apps or minimise them", message)

    def test_start_minimises_records_and_sets_timer(self):
        data = self._ok(p21.start_focus_handler(
            minutes=60, distractions="YouTube, Discord",
            mode="minimise"))
        self.assertIn("Focusing until " + p21._fmt_time(self.until),
                      data["message"])
        self.assertEqual(data["minimised"], ["Discord"])
        # YouTube was not open (not in self.windows): reported.
        self.assertIn("wasn't open", data["message"])
        # Quiet hours on for the session.
        self.assertEqual(self.quiet.window(),
                         {"start": self.now.strftime("%H:%M"),
                          "end": self.until.strftime("%H:%M")})
        # The timer is a real scheduler reminder.
        rows = self.sched.get_all_reminders()
        self.assertEqual(len(rows), 1)
        self.assertIn("Focus until", rows[0]["label"])
        # The list + mode are recorded: a later session reuses them.
        settings = p21._load_focus_settings()
        self.assertEqual(settings["distractions"],
                         ["YouTube", "Discord"])
        self.assertEqual(settings["mode"], "minimise")

    def test_second_start_refuses_while_running(self):
        self._ok(p21.start_focus_handler(
            minutes=60, distractions="Discord", mode="close"))
        out = p21.start_focus_handler(minutes=30)
        self.assertIn("already on", json.loads(out)["message"])

    def test_bad_minutes_refuse(self):
        out = p21.start_focus_handler(minutes=0)
        self.assertIn("1 to 720", json.loads(out)["message"])

    def test_bad_mode_refuses(self):
        out = p21.start_focus_handler(
            minutes=60, distractions="Discord", mode="banish")
        self.assertIn("close' or 'minimise", json.loads(out)["message"])


class TestEndFocus(_FocusInjected):
    def _start(self, mode="minimise"):
        return self._ok(p21.start_focus_handler(
            minutes=60, distractions="YouTube, Discord", mode=mode))

    def test_end_releases_everything(self):
        self._start()
        # The previous quiet window was none; release clears it.
        data = self._ok(p21.end_focus_handler())
        self.assertIn("Focus over", data["message"])
        self.assertIsNone(self.quiet.window())
        self.assertEqual(self.sched.get_all_reminders(), [])
        self.assertIsNone(p21._load_focus_settings()["session"])

    def test_end_restores_previous_quiet_window(self):
        self.quiet.set_window("22:00", "07:00")
        self._start()
        self.assertEqual(self.quiet.window(),
                         {"start": self.now.strftime("%H:%M"),
                          "end": self.until.strftime("%H:%M")})
        self._ok(p21.end_focus_handler())
        self.assertEqual(self.quiet.window(),
                         {"start": "22:00", "end": "07:00"})

    def test_end_reopens_minimised_windows(self):
        self.windows = ["YouTube", "Discord"]
        self._start(mode="minimise")
        self.assertEqual(self.windows, [])
        self.assertEqual(self.minimised, {"YouTube", "Discord"})
        data = self._ok(p21.end_focus_handler())
        self.assertIn("Reopened: YouTube, Discord", data["message"])
        self.assertEqual(sorted(self.windows), ["Discord", "YouTube"])

    def test_end_with_closed_apps_offers_reopen(self):
        self.windows = ["Discord"]
        self._start(mode="close")
        data = self._ok(p21.end_focus_handler())
        self.assertIn("These were closed: Discord", data["message"])
        self.assertIn("say 'open", data["message"])

    def test_end_without_session_refuses(self):
        out = p21.end_focus_handler()
        self.assertIn("No focus session", json.loads(out)["message"])


class TestDistractionsAndStatus(_FocusInjected):
    def test_set_and_add_distractions(self):
        data = self._ok(p21.set_distractions_handler(
            distractions="YouTube, Twitter"))
        self.assertEqual(data["distractions"], ["YouTube", "Twitter"])
        data = self._ok(p21.set_distractions_handler(add="Reddit"))
        self.assertEqual(data["distractions"],
                         ["YouTube", "Twitter", "Reddit"])
        # Adding a duplicate does not duplicate it.
        data = self._ok(p21.set_distractions_handler(add="reddit"))
        self.assertEqual(len(data["distractions"]), 3)

    def test_set_distractions_needs_names(self):
        out = p21.set_distractions_handler(distractions="")
        self.assertIn("Say the apps", json.loads(out)["message"])

    def test_status_without_session(self):
        out = p21.focus_status_handler()
        self.assertIn("Focus isn't on", out)
        p21.set_distractions_handler(distractions="YouTube")
        self.assertIn("YouTube", p21.focus_status_handler())

    def test_status_names_reopened_distractor(self):
        self._ok(p21.start_focus_handler(
            minutes=60, distractions="YouTube, Discord",
            mode="minimise"))
        # Discord was minimised (gone from self.windows); the owner
        # reopens YouTube mid-session.
        self.windows = ["YouTube", "Spotify"]
        out = p21.focus_status_handler()
        self.assertIn("You reopened YouTube", out)
        self.assertIn("end focus early", out)

    def test_status_after_expiry_offers_end(self):
        self._ok(p21.start_focus_handler(
            minutes=60, distractions="Discord", mode="minimise"))
        p21._PHASE21_INJECT["now"] = lambda: self.now + datetime.timedelta(hours=2)
        out = p21.focus_status_handler()
        self.assertIn("ended at " + p21._fmt_time(self.until), out)
        self.assertIn("say 'end focus'", out)


if __name__ == "__main__":
    unittest.main()
