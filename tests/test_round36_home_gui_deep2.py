from __future__ import annotations

import datetime
import os
import pathlib
import sys
import time
import types
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_pkg = types.ModuleType("voice_assistant")
_pkg.__path__ = [str(ROOT)]
sys.modules.setdefault("voice_assistant", _pkg)
_core = types.ModuleType("voice_assistant.core")
_core.__path__ = [str(ROOT / "core")]
sys.modules.setdefault("voice_assistant.core", _core)

try:
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import (
        QApplication, QLabel, QPushButton, QVBoxLayout, QWidget)
    _QT = True
except Exception:
    _QT = False


def _app():
    return QApplication.instance() or QApplication([])


class _Missing:
    pass


_MISSING = _Missing()


@unittest.skipUnless(_QT, "Qt unavailable")
class HomeGuiDeep2Tests(unittest.TestCase):
    def setUp(self):
        self.app = _app()
        import voice_assistant.core.gui_facade as facade
        from gui.window_home_hud import HomeHudMixin
        from gui.window_shell_briefing import ShellBriefingMixin

        self.facade = facade
        self._saved = {}

        class Host(QWidget, HomeHudMixin, ShellBriefingMixin):
            pass

        self.host = Host()
        self.host.resize(1280, 800)
        self.layout = QVBoxLayout(self.host)

    def tearDown(self):
        for name, value in self._saved.items():
            if value is _MISSING:
                if hasattr(self.facade, name):
                    delattr(self.facade, name)
            else:
                setattr(self.facade, name, value)
        self.host.deleteLater()
        self.app.processEvents()

    def patch(self, name, value):
        if name not in self._saved:
            self._saved[name] = getattr(self.facade, name, _MISSING)
        setattr(self.facade, name, value)

    def body(self, attr):
        layout = QVBoxLayout()
        self.layout.addLayout(layout)
        setattr(self.host, attr, layout)
        return layout

    def texts(self):
        self.app.processEvents()
        return [label.text()
                for label in self.host.findChildren(QLabel)]

    def test_quiet_pill_only_when_quiet_and_flag_shapes(self):
        quiet = QLabel()
        quiet.setVisible(True)
        self.host.home_quiet_pill = quiet
        priv = QPushButton()
        priv.setCheckable(True)
        self.host.home_private_pill = priv
        mute = QPushButton()
        self.host.home_mute_pill = mute
        self.host.home_conn_dots = None

        state = {"window": False, "meeting": False}

        class W7:
            @staticmethod
            def quiet_hours():
                class Quiet:
                    def window(self):
                        return {"start": "22:00", "end": "07:00"}

                    def is_quiet(self, now=None):
                        return state["window"]

                    def is_calendar_quiet(self, now=None):
                        return state["meeting"]

                return Quiet()

        class Private:
            @staticmethod
            def private_mode_on():
                return "false"

        class Audio:
            is_muted = "false"

        self.patch("w7_wiring_daily", W7)
        self.patch("private_mode", Private)
        self.patch("audio_manager", Audio())
        self.host._refresh_home_pills()
        self.assertFalse(quiet.isVisible())
        self.assertFalse(priv.isChecked())
        self.assertEqual(mute.text(), "Mute")
        self.assertIn("blanks", priv.toolTip())
        state["meeting"] = True
        self.host._refresh_home_pills()
        self.assertTrue(quiet.isVisible())
        self.assertEqual(quiet.text(), "Quiet (meeting)")
        state["window"] = True
        state["meeting"] = False
        self.host._refresh_home_pills()
        self.assertEqual(quiet.text(), "Quiet until 7:00")

    def test_attention_truthiness_terminal_and_due_reminder(self):
        self.body("_home_attention_body")

        class Ledger:
            def all_records(self):
                return [
                    {"state": "done", "title": "old",
                     "pending_approval": True},
                    {"state": "running", "title": "live",
                     "pending_approval": "false",
                     "pending_question": "false"},
                ]

        class Sched:
            @staticmethod
            def get_all_reminders_with_epoch():
                return [{"fired": "false",
                         "fire_at_epoch": time.time(),
                         "label": "due now"}]

        self.patch("TaskLedger", Ledger)
        self.patch("scheduler", Sched)
        self.host._refresh_home_attention()
        self.assertEqual(self.host._home_attention_total, 1)
        self.assertTrue(any("Reminder due: due now" in t
                            for t in self.texts()))
        self.assertFalse(any("approval waiting" in t
                             for t in self.texts()))

    def test_now_queued_and_offset_ordering(self):
        self.host.home_now_doing = QLabel()
        self.host.home_now_doing_elapsed = QLabel()
        now = datetime.datetime.now(datetime.timezone.utc)

        class Ledger:
            def all_records(self):
                return [
                    {"state": "running", "title": "older",
                     "created_at": (now - datetime.timedelta(
                         hours=2)).astimezone(
                             datetime.timezone(
                                 datetime.timedelta(
                                     hours=5, minutes=30))
                             ).isoformat()},
                    {"state": "running", "title": "newer",
                     "created_at": (now - datetime.timedelta(
                         hours=1)).isoformat()},
                ]

        self.patch("TaskLedger", Ledger)
        self.host._refresh_home_now()
        self.assertEqual(self.host.home_now_doing.text(),
                         "Now doing: newer")

        class Queued:
            def all_records(self):
                return [{"state": "queued", "title": "waiting job",
                         "created_at": now.isoformat()}]

        self.patch("TaskLedger", Queued)
        self.host._refresh_home_now()
        self.assertEqual(self.host.home_now_doing.text(),
                         "Queued: waiting job")

    def test_greeting_shape_crash_and_checked_calendar(self):
        self.host.home_greeting = QLabel()

        class Worker:
            result = (-5, "x", 2.5)

        self.host._home_greeting_worker = Worker
        self.host._on_home_greeting_done(Worker)
        self.assertEqual(self.host.home_greeting.text(),
                         "Couldn't check your day.")

        jobs = []

        class FakeWorker:
            def __init__(self, job, default=None):
                self.job = job
                self.result = default
                self.finished = _Signal()

            def start(self):
                self.result = self.job()

            def isRunning(self):
                return False

            def deleteLater(self):
                pass

        import gui.window_home_hud as hud
        saved = hud._HomeFetchWorker
        hud._HomeFetchWorker = FakeWorker
        self.host._track_home_fetch_worker = lambda w: w

        class Cal:
            @staticmethod
            def todays_schedule_data():
                return {"ok": False, "error": "gone"}

            @staticmethod
            def next_events(within_hours=24, limit=21):
                return []

        self.patch("google_services_calendar", Cal)
        self.patch("unread_count", lambda: 0)
        try:
            self.host._refresh_home_greeting()
            worker = self.host._home_greeting_worker
            self.assertIsNone(worker.result[0])
            self.host._on_home_greeting_done(worker)
        finally:
            hud._HomeFetchWorker = saved
        self.assertNotIn("Nothing scheduled",
                         self.host.home_greeting.text())

    def test_weather_false_ok_age_and_alternatives_shapes(self):
        self.host._home_weather_temp = QLabel()
        self.host._home_weather_glyph = QLabel()
        self.host._home_weather_cond = QLabel()
        block = QWidget()
        self.layout.addWidget(block)
        self.host._home_weather_block = block

        class Worker:
            result = {"ok": "false", "temp_c": 21,
                      "condition": "clear"}

        self.host._home_weather_worker = Worker
        self.host._on_home_weather_done(Worker)
        self.assertEqual(self.host._home_weather_temp.text(), "—")

        class Worker2:
            result = {"ok": True, "temp_c": 21,
                      "condition": "clear",
                      "age_minutes": float("inf"),
                      "alternatives": "Pune",
                      "place": "Pune\nForged"}

        self.host._home_weather_worker = Worker2
        self.host._on_home_weather_done(Worker2)
        self.assertEqual(self.host._home_weather_temp.text(), "21°")
        self.assertNotIn("\n", block.toolTip())
        self.assertNotIn("Other places", block.toolTip())

    def test_news_dict_shape_unavailable_not_crash(self):
        from gui.window_home_hud import _HomeNewsBlock
        block = _HomeNewsBlock()
        QVBoxLayout(block)
        self.layout.addWidget(block)
        self.host._home_news_block = block
        self.host._home_news_heads = []

        class Worker:
            result = {"title": "x"}

        self.host._home_news_worker = Worker
        self.host._on_home_news_done(Worker)
        self.assertIn("News unavailable.", self.texts())

    def test_services_and_comms_flag_shapes(self):
        self.host._home_services_body = QLabel()
        self.host._home_comms_body = QLabel()

        class Pieces:
            @staticmethod
            def browser_connected():
                return "false"

            @staticmethod
            def declined_pieces():
                return "browser"

        class Google:
            @staticmethod
            def is_connected():
                return "false"

        self.patch("setup_pieces", Pieces)
        self.patch("google_services", Google)
        self.host._refresh_home_services()
        text = self.host._home_services_body.text()
        self.assertIn("Browser: not connected", text)
        self.assertIn("Calendar: not connected", text)
        self.host._refresh_home_comms()
        self.assertNotEqual(self.host._home_comms_body.text(),
                            "Nothing unread.")

    def test_fake_empty_shapes_docs_suggestions_alerts(self):
        self.host._home_docs_body = QLabel()

        class Docs:
            @staticmethod
            def list_documents(limit=6):
                return {"files": "abc"}

        self.patch("document_memory", Docs)
        self.host._refresh_home_docs()
        self.assertEqual(self.host._home_docs_body.text(),
                         "Documents unavailable.")

        self.body("_home_sugg_body")

        class Sug:
            @staticmethod
            def default_registry():
                class Registry:
                    @staticmethod
                    def pending():
                        return {"text": "idea"}

                return Registry

        self.patch("suggestions", Sug)
        self.host._refresh_home_suggestions()
        self.assertIsNone(self.host._home_sugg_total)
        self.assertIn("Suggestions couldn't be checked.",
                      self.texts())

        self.body("_home_alerts_body")

        class Money:
            @staticmethod
            def _load_envelopes():
                return ("abc", 0)

        class Budget:
            @staticmethod
            def subscription_audit(action=None):
                due = (datetime.date.today()
                       - datetime.timedelta(days=2))
                return "Netflix, renews %s" % due.isoformat()

        self.patch("money_alerts", Money)
        self.patch("skills_money_budget", Budget)
        self.host._refresh_home_alerts()
        texts = self.texts()
        self.assertNotIn("No alerts.", texts)
        self.assertTrue(any("Couldn't check money alerts" in t
                            for t in texts))
        self.assertTrue(any("Netflix renewed" in t for t in texts))

    def test_telemetry_stale_bar_temp_and_vitals_failure(self):
        bar = QLabel()
        bar.setStyleSheet("background: red;")
        val = QLabel("80%")
        self.host._home_status_bars = {"cpu": (bar, val)}
        self.host._home_vitals_batt = QLabel()
        self.host._home_vitals_clock = QLabel()
        fake = types.ModuleType("psutil")
        fake.cpu_percent = lambda interval=None: float("nan")
        fake.virtual_memory = lambda: types.SimpleNamespace(
            percent=10.0)
        fake.sensors_temperatures = lambda: {
            "x": [types.SimpleNamespace(current=500.0)]}
        saved = sys.modules.get("psutil")
        sys.modules["psutil"] = fake
        try:
            self.host._refresh_home_telemetry()
        finally:
            if saved is None:
                del sys.modules["psutil"]
            else:
                sys.modules["psutil"] = saved
        self.assertEqual(val.text(), "—")
        self.assertNotIn("red", bar.styleSheet())

        class Brain:
            @staticmethod
            def brain_source():
                raise RuntimeError("gone")

            @staticmethod
            def wake_word_state():
                raise RuntimeError("gone")

        self.patch("brain_state", Brain)
        wake = QLabel("on")
        self.host._home_vitals_wake = wake
        self.host.home_vitals_line = None
        self.host._refresh_home_vitals()
        self.assertEqual(wake.text(), "—")

    def test_banner_failure_not_fake_healthy(self):
        banner = QLabel()
        self.layout.addWidget(banner)
        self.host.home_degradation_banner = banner
        self.host.home_vitals_line = None

        class Deg:
            @staticmethod
            def degradation_notice():
                raise RuntimeError("gone")

        class Assets:
            @staticmethod
            def pack_progress():
                return {"complete": True}

        self.patch("degradation", Deg)
        self.patch("local_assets", Assets)
        self.host.show()
        self.host._refresh_home_banner()
        self.assertTrue(banner.isVisible())
        self.assertIn("couldn't be checked", banner.text())

        class Deg2:
            @staticmethod
            def degradation_notice():
                return "junk"

        self.patch("degradation", Deg2)
        self.host._refresh_home_banner()
        self.assertIn("couldn't be checked", banner.text())

    def test_previews_shapes_and_plain_text(self):
        attention = QLabel()
        docs = QLabel()
        tiles = QLabel()
        self.host._home_accordion_previews = {
            "attention": attention, "docs": docs, "tiles": tiles}
        comms = QLabel()
        sugg = QLabel()
        self.host._home_rail_previews = {
            "comms": comms, "suggestions": sugg}
        self.host._home_attention_total = "9"
        self.host._home_docs_body = QLabel("<b>Doc</b>")
        self.host._home_comms_body = None
        self.host._home_sugg_total = -3
        self.host.settings = None
        import gui.skill_pins as pins
        saved = pins.pinned_tools
        pins.pinned_tools = lambda settings=None: "abc"
        try:
            self.host._refresh_home_previews()
        finally:
            pins.pinned_tools = saved
        self.assertEqual(attention.text(),
                         "Nothing needs your attention.")
        self.assertEqual(docs.textFormat(), Qt.TextFormat.PlainText)
        self.assertEqual(tiles.text(),
                         "Pinned skills couldn't be checked.")
        self.assertEqual(comms.text(), "Mail status unavailable.")
        self.assertEqual(sugg.text(),
                         "Suggestions couldn't be checked.")

    def test_download_complete_flag_and_bounds(self):
        card = QWidget()
        self.layout.addWidget(card)
        self.host.home_download_card = card
        stage = QLabel()
        detail = QLabel()
        self.host._home_dl_stage_label = stage
        self.host._home_dl_detail_label = detail
        self.host._home_dl_bar = None
        self.host._home_dl_cancel_btn = None
        self.host._home_dl_retry_btn = None
        self.host.setup_banner = None
        self.host._brain_engine = lambda: "local"

        class Assets:
            @staticmethod
            def pack_progress():
                return {
                    "complete": "false", "state": "downloading",
                    "current_stage": "brain",
                    "stages": [{"stage": "brain",
                                "done_bytes": 500,
                                "total_bytes": 100, "pct": 500}],
                    "overall_done_bytes": -50,
                    "overall_total_bytes": 100,
                    "overall_pct": -5,
                    "last_error": "<b>bad</b>\nforged",
                }

        class Downloads:
            @staticmethod
            def is_running():
                return "false"

        self.patch("local_assets", Assets)
        self.patch("downloads", Downloads)
        self.host.show()
        self.host._refresh_home_download_card()
        self.assertTrue(card.isVisible())
        self.assertEqual(stage.textFormat(), Qt.TextFormat.PlainText)
        self.assertNotIn("500", stage.text().split("(")[-1])

    def test_briefing_past_events_and_reminder_truth(self):
        import gui.window_shell_briefing as briefing
        texts = []
        self.host._set_briefing_schedule_text = texts.append
        self.host._set_connect_calendar_visible = lambda v: None
        saved = briefing.scheduler
        now = datetime.datetime.now().astimezone()

        class Sched:
            @staticmethod
            def get_all_reminders():
                return [{"fired": "false", "message": "call mum"}]

        briefing.scheduler = Sched
        try:
            self.host._render_briefing_schedule(
                [{"title": "Later",
                  "start": now + datetime.timedelta(hours=2)},
                 {"title": "Earlier",
                  "start": now - datetime.timedelta(hours=2)}],
                ok=True, connected=True)
        finally:
            briefing.scheduler = saved
        self.assertIn("2 things coming up", texts[-1])
        self.assertIn("call mum", texts[-1])
        countdown = self.host._briefing_next_countdown
        self.assertTrue(countdown.isVisible())
        self.assertNotEqual(countdown.text(), "")

        briefing.scheduler = Sched
        try:
            class Empty:
                @staticmethod
                def get_all_reminders():
                    return []

            briefing.scheduler = Empty
            self.host._render_briefing_schedule(
                [{"title": "Earlier",
                  "start": now - datetime.timedelta(hours=2)}],
                ok=True, connected=True)
        finally:
            briefing.scheduler = saved
        self.assertIn("Nothing else scheduled today", texts[-1])

    def test_briefing_stale_worker_and_disconnect(self):
        texts = []
        self.host._set_briefing_schedule_text = texts.append
        self.host._set_connect_calendar_visible = lambda v: None
        self.host._google_connected = lambda: False

        class Pieces:
            @staticmethod
            def declined_pieces():
                return []

        self.patch("setup_pieces", Pieces)
        current = object()
        stale = object()
        self.host._briefing_worker = current
        self.host._on_briefing_calendar_done(
            [{"title": "Stale"}], True, _worker=stale)
        self.assertEqual(texts, [])
        self.assertIs(self.host._briefing_worker, current)
        self.host._on_briefing_calendar_done(
            [{"title": "Fresh"}], True, _worker=current)
        self.assertTrue(any("Connect your calendar" in t
                            for t in texts))

    def test_briefing_battery_plugged_shape(self):
        self.host.briefing_kicker = QLabel()
        self.host.briefing_battery = QLabel()
        self.host._greeting = lambda: "morning"
        self.host._senses_state = lambda: {
            "battery_pct": 50, "battery_plugged": "false"}
        self.host._refresh_briefing_second_opinion = lambda: None
        self.host._google_connected = lambda: False
        self.host._render_briefing_schedule = (
            lambda *a, **k: None)
        self.host._refresh_briefing_card()
        self.assertIn("On battery",
                      self.host.briefing_battery.text())

    def test_screen_chip_shape_plain(self):
        action = QLabel()
        self.host.home_screen_scope_action = action
        self.host._home_last_action_chip = "<b>Clicked</b>\nforged"
        self.host._refresh_home_screen()
        self.assertEqual(action.textFormat(),
                         Qt.TextFormat.PlainText)
        self.assertNotIn("\n", action.text())
        self.host._home_last_action_chip = 123
        self.host._refresh_home_screen()
        self.assertEqual(action.text(), "123")


class _Signal:
    def connect(self, *args):
        pass


if __name__ == "__main__":
    unittest.main()
