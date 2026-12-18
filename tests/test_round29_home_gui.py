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


@unittest.skipUnless(_QT, "Qt unavailable")
class HomeGuiDeepTests(unittest.TestCase):
    def setUp(self):
        self.app = _app()
        import voice_assistant.core.gui_facade as facade
        from gui.window_home_hud import HomeHudMixin
        from gui.window_shell_briefing import ShellBriefingMixin

        self.facade = facade
        self._saved = {}

        class Host(QWidget, HomeHudMixin, ShellBriefingMixin):
            pass

        self.Host = Host
        self.host = Host()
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

    def test_alerts_broken_and_failure_not_no_alerts(self):
        self.body("_home_alerts_body")

        class Money:
            @staticmethod
            def _load_envelopes():
                return ([], 3)

        class Budget:
            @staticmethod
            def subscription_audit(action=None):
                raise RuntimeError("boom")

        self.patch("money_alerts", Money)
        self.patch("skills_money_budget", Budget)
        self.host._refresh_home_alerts()
        texts = self.texts()
        self.assertNotIn("No alerts.", texts)
        self.assertTrue(any("couldn't be read" in t for t in texts))
        self.assertTrue(any("Couldn't check" in t for t in texts))

    def test_alerts_cap_names_remainder(self):
        self.body("_home_alerts_body")

        class Money:
            @staticmethod
            def _load_envelopes():
                return ([{"key": "k%d" % i, "budget": 10,
                          "spent": 99} for i in range(9)], 0)

        class Budget:
            @staticmethod
            def subscription_audit(action=None):
                return ""

        self.patch("money_alerts", Money)
        self.patch("skills_money_budget", Budget)
        self.host._refresh_home_alerts()
        self.assertIn("+4 more alerts", self.texts())

    def test_attention_failure_not_fake_empty_and_total(self):
        self.body("_home_attention_body")

        class Ledger:
            def all_records(self):
                raise RuntimeError("db gone")

        class Sched:
            @staticmethod
            def get_all_reminders_with_epoch():
                raise RuntimeError("gone")

        self.patch("TaskLedger", Ledger)
        self.patch("scheduler", Sched)
        self.host._refresh_home_attention()
        texts = self.texts()
        self.assertNotIn("Nothing needs your attention.", texts)
        self.assertTrue(any("Couldn't check" in t for t in texts))
        self.assertEqual(self.host._home_attention_total, 1)

    def test_comms_failure_and_negative_not_nothing_unread(self):
        self.host._home_comms_body = QLabel()

        class Google:
            @staticmethod
            def is_connected():
                return True

        self.patch("google_services", Google)

        def bad():
            raise RuntimeError("api")

        self.patch("unread_count", bad)
        self.host._refresh_home_comms()
        self.assertEqual(self.host._home_comms_body.text(),
                         "Unread mail couldn't be checked.")
        self.patch("unread_count", lambda: -5)
        self.host._refresh_home_comms()
        self.assertEqual(self.host._home_comms_body.text(),
                         "Unread mail couldn't be checked.")

    def test_docs_plain_text_and_more_named(self):
        self.host._home_docs_body = QLabel()

        class Docs:
            @staticmethod
            def list_documents(limit=6):
                return {"files": [
                    {"title": "<a href='http://x'>click</a>"}
                ] * 6}

        self.patch("document_memory", Docs)
        self.host._refresh_home_docs()
        body = self.host._home_docs_body
        self.assertEqual(body.textFormat(),
                         Qt.TextFormat.PlainText)
        self.assertIn("More in Memory.", body.text())

    def test_suggestions_failure_cap_and_preview(self):
        self.body("_home_sugg_body")

        class Sug:
            @staticmethod
            def default_registry():
                raise RuntimeError("gone")

        self.patch("suggestions", Sug)
        self.host._refresh_home_suggestions()
        self.assertIn("Suggestions couldn't be checked.",
                      self.texts())
        self.assertIsNone(self.host._home_sugg_total)

        class Registry:
            @staticmethod
            def pending():
                return [{"text": "idea %d" % i} for i in range(5)]

        class Sug2:
            @staticmethod
            def default_registry():
                return Registry

        self.patch("suggestions", Sug2)
        self.host._refresh_home_suggestions()
        self.assertIn("+2 more", self.texts())
        preview = QLabel()
        self.host._home_rail_previews = {"suggestions": preview}
        self.host._home_accordion_previews = {}
        self.host._refresh_home_previews()
        self.assertEqual(preview.text(), "5 suggestions waiting")

    def test_services_partial_failure_named(self):
        self.host._home_services_body = QLabel()

        class Pieces:
            @staticmethod
            def browser_connected():
                raise RuntimeError("gone")

            @staticmethod
            def declined_pieces():
                return []

        class Google:
            @staticmethod
            def is_connected():
                return True

        self.patch("setup_pieces", Pieces)
        self.patch("google_services", Google)
        self.host._refresh_home_services()
        text = self.host._home_services_body.text()
        self.assertIn("Browser: status unavailable", text)
        self.assertIn("Calendar: connected", text)

    def test_pills_keep_state_on_read_failure(self):
        priv = QPushButton()
        priv.setCheckable(True)
        priv.setChecked(True)
        self.host.home_private_pill = priv
        self.host.home_mute_pill = QPushButton("Muted")
        self.host.home_quiet_pill = QPushButton()

        class Private:
            @staticmethod
            def private_mode_on():
                raise RuntimeError("gone")

        class Audio:
            @property
            def is_muted(self):
                raise RuntimeError("gone")

        self.patch("private_mode", Private)
        self.patch("audio_manager", Audio())
        self.host._refresh_home_pills()
        self.assertTrue(priv.isChecked())
        self.assertEqual(self.host.home_mute_pill.text(), "Muted")

    def test_weather_bad_temp_unavailable_not_zero(self):
        self.host._home_weather_temp = QLabel("21°")
        self.host._home_weather_glyph = QLabel("x")
        self.host._home_weather_cond = QLabel("Clear")
        self.host._home_weather_block = QWidget()
        self.layout.addWidget(self.host._home_weather_block)

        class Worker:
            result = {"ok": True}

        self.host._home_weather_worker = Worker
        self.host._on_home_weather_done(Worker)
        self.assertEqual(self.host._home_weather_temp.text(), "—")
        self.assertEqual(self.host._home_weather_cond.text(),
                         "Weather unavailable")

        class Worker2:
            result = {"ok": True, "temp_c": "hot",
                      "condition": "clearsky"}

        self.host._home_weather_worker = Worker2
        self.host._on_home_weather_done(Worker2)
        self.assertEqual(self.host._home_weather_temp.text(), "—")

    def test_weather_failure_retry_throttled_and_stale_refetch(self):
        details = QWidget()
        QVBoxLayout(details)
        self.layout.addWidget(details)
        self.host._briefing_details = details

        class Config:
            home_city = "Pune"

        self.patch("config", Config)
        fetches = []
        self.host._fetch_home_weather = (
            lambda city: fetches.append(city))
        self.host._home_weather_city = "Pune"
        self.host._home_weather_fetched = False
        self.host._home_weather_last_try = time.monotonic()
        self.host._refresh_home_weather()
        self.assertEqual(fetches, [])
        self.host._home_weather_last_try = (
            time.monotonic() - 301)
        self.host._refresh_home_weather()
        self.assertEqual(fetches, ["Pune"])
        fetches.clear()
        self.host._home_weather_fetched = True
        self.host._home_weather_fetched_at = (
            time.monotonic() - 1801)
        self.host._home_weather_last_try = (
            time.monotonic() - 301)
        self.host._refresh_home_weather()
        self.assertEqual(fetches, ["Pune"])

    def test_news_shape_plain_and_refetch_failure_keeps_rows(self):
        from gui.window_home_hud import _HomeNewsBlock
        block = _HomeNewsBlock()
        QVBoxLayout(block)
        self.layout.addWidget(block)
        self.host._home_news_block = block

        class Worker:
            result = [{"title": "<b>Big</b> news",
                       "source": "Wire"}, "junk"]

        self.host._home_news_worker = Worker
        self.host._on_home_news_done(Worker)
        heads = self.host._home_news_heads
        self.assertEqual(len(heads), 1)
        self.assertEqual(heads[0].textFormat(),
                         Qt.TextFormat.PlainText)

        class Worker2:
            result = []

        self.host._home_news_worker = Worker2
        self.host._on_home_news_done(Worker2)
        self.assertIn("<b>Big</b> news", self.texts())
        self.assertIn("Couldn't refresh", block.toolTip())

    def test_briefing_reminders_failure_and_one_thing(self):
        import gui.window_shell_briefing as briefing
        texts = []
        self.host._set_briefing_schedule_text = texts.append
        self.host._set_connect_calendar_visible = lambda v: None
        saved = briefing.scheduler

        class Sched:
            @staticmethod
            def get_all_reminders():
                raise RuntimeError("gone")

        briefing.scheduler = Sched
        try:
            self.host._render_briefing_schedule(
                [], ok=True, connected=True)
            self.assertEqual(texts, ["Reminders couldn't be checked"])

            class Sched2:
                @staticmethod
                def get_all_reminders():
                    return [{"fired": False,
                             "message": "call mum"}]

            briefing.scheduler = Sched2
            texts.clear()
            self.host._render_briefing_schedule(
                [], ok=True, connected=True)
            self.assertEqual(
                texts,
                ["1 thing coming up · Reminders: call mum"])
        finally:
            briefing.scheduler = saved

    def test_greeting_unchecked_not_nothing_scheduled(self):
        self.host.home_greeting = QLabel("old")

        class Worker:
            result = (None, None, None)

        self.host._home_greeting_worker = Worker
        self.host._on_home_greeting_done(Worker)
        self.assertEqual(self.host.home_greeting.text(),
                         "Couldn't check your day just now.")

    def test_greeting_counts_only_today(self):
        self.host.home_greeting = QLabel("old")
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
        tomorrow = (datetime.datetime.now().astimezone()
                    + datetime.timedelta(days=1))
        today = datetime.datetime.now().astimezone()

        class Cal:
            @staticmethod
            def next_events(within_hours=24, limit=21):
                return [{"start": today}, {"start": tomorrow}]

        self.patch("google_services_calendar", Cal)
        self.patch("unread_count", lambda: 0)
        try:
            self.host._refresh_home_greeting()
            worker = self.host._home_greeting_worker
            self.host._on_home_greeting_done(worker)
        finally:
            hud._HomeFetchWorker = saved
        self.assertIn("1 meeting today",
                      self.host.home_greeting.text())

    def test_now_newest_live_and_failure_line(self):
        self.host.home_now_doing = QLabel()
        self.host.home_now_doing_elapsed = QLabel()
        now = datetime.datetime.now(datetime.timezone.utc)

        class Ledger:
            def all_records(self):
                return [
                    {"state": "running", "title": "old task",
                     "created_at": "2026-12-18T10:00:00"},
                    {"state": "running", "title": "new task",
                     "created_at": now.isoformat()},
                ]

        self.patch("TaskLedger", Ledger)
        self.host._refresh_home_now()
        self.assertEqual(self.host.home_now_doing.text(),
                         "Now doing: new task")
        self.assertEqual(
            self.host.home_now_doing_elapsed.text(), "0:00")

        class BadLedger:
            def all_records(self):
                raise RuntimeError("gone")

        self.patch("TaskLedger", BadLedger)
        self.host._refresh_home_now()
        self.assertEqual(self.host.home_now_doing.text(),
                         "Current task couldn't be checked.")

    def test_previews_tiles_and_attention_total(self):
        tiles = QLabel()
        attention = QLabel()
        self.host._home_accordion_previews = {
            "tiles": tiles, "attention": attention}
        self.host._home_rail_previews = {}
        self.host._home_attention_total = 9
        import gui.skill_pins as pins
        saved = pins.pinned_tools
        pins.pinned_tools = lambda settings=None: []
        self.host.settings = None
        try:
            self.host._refresh_home_previews()
        finally:
            pins.pinned_tools = saved
        self.assertNotIn("Home", tiles.text())
        self.assertEqual(attention.text(),
                         "9 items need attention")

    def test_download_cancel_retry_failure_feedback(self):
        label = QLabel("downloading")
        self.host._home_dl_stage_label = label

        class Downloads:
            @staticmethod
            def cancel():
                raise RuntimeError("gone")

        self.patch("downloads", Downloads)
        self.host._on_home_download_cancel()
        self.assertEqual(label.text(),
                         "Couldn't cancel the download just now.")
        self.host._setup_local_brain = None
        self.host._on_home_download_retry()
        self.assertEqual(
            label.text(),
            "Couldn't restart the download just now.")

    def test_telemetry_nan_reads_unavailable(self):
        bar = QLabel()
        val = QLabel()
        self.host._home_status_bars = {"cpu": (bar, val)}
        self.host._home_vitals_batt = QLabel()
        self.host._home_vitals_clock = QLabel()
        fake = types.ModuleType("psutil")
        fake.cpu_percent = lambda interval=None: float("nan")
        fake.virtual_memory = lambda: types.SimpleNamespace(
            percent=150.0)
        fake.sensors_temperatures = lambda: {}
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


class _Signal:
    def connect(self, *args):
        pass


class _Missing:
    pass


_MISSING = _Missing()


if __name__ == "__main__":
    unittest.main()
