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
    from PySide6.QtWidgets import (
        QApplication, QCheckBox, QLabel, QLineEdit, QPushButton,
        QVBoxLayout, QWidget)
    _QT = True
except Exception:
    _QT = False


def _app():
    return QApplication.instance() or QApplication([])


class _Missing:
    pass


_MISSING = _Missing()


def _texts(widget):
    out = []
    for child in widget.findChildren(QLabel):
        out.append(child.text())
    for child in widget.findChildren(QPushButton):
        out.append(child.text())
    return out


@unittest.skipUnless(_QT, "Qt unavailable")
class HomeGuiDeep5Tests(unittest.TestCase):
    def setUp(self):
        self.app = _app()
        import voice_assistant.core.gui_facade as facade
        from gui.window_home_hud import HomeHudMixin

        self.facade = facade
        self._saved = []
        self._facade_saved = {}

        class Host(QWidget, HomeHudMixin):
            pass

        self.host = Host()
        self.host.resize(1280, 800)
        self.layout = QVBoxLayout(self.host)
        self.host._refresh_home = lambda: None
        self.host._refresh_home_pills = lambda: None

    def tearDown(self):
        for obj, name, value in reversed(self._saved):
            if value is _MISSING:
                if hasattr(obj, name):
                    delattr(obj, name)
            else:
                setattr(obj, name, value)
        for name, value in self._facade_saved.items():
            if value is _MISSING:
                if hasattr(self.facade, name):
                    delattr(self.facade, name)
            else:
                setattr(self.facade, name, value)
        self.host.deleteLater()
        self.app.processEvents()

    def patch(self, name, value):
        if name not in self._facade_saved:
            self._facade_saved[name] = getattr(
                self.facade, name, _MISSING)
        setattr(self.facade, name, value)

    def patch_attr(self, obj, name, value):
        self._saved.append((obj, name, getattr(obj, name, _MISSING)))
        setattr(obj, name, value)

    def test_private_pill_persists_and_syncs(self):
        import voice_assistant.core.private_mode as private_mode

        saved = []
        config = types.SimpleNamespace(private_mode=False)
        self.patch("config", config)
        self.patch(
            "private_mode",
            types.SimpleNamespace(
                private_mode_on=lambda: config.private_mode is True))
        self.patch(
            "save_env_setting",
            lambda key, value: saved.append((key, value)))
        switch = QCheckBox()
        self.host.chk_private_mode = switch
        self.host._on_private_pill_clicked()
        self.assertIs(config.private_mode, True)
        self.assertEqual(saved, [("PRIVATE_MODE", "true")])
        self.assertTrue(switch.isChecked())
        self.host._on_private_pill_clicked()
        self.assertIs(config.private_mode, False)
        self.assertEqual(saved[-1], ("PRIVATE_MODE", "false"))
        self.assertFalse(switch.isChecked())

        notes = []
        self.host._add_system = notes.append

        def fail(key, value):
            raise OSError("read only")

        self.patch("save_env_setting", fail)
        self.host._on_private_pill_clicked()
        self.assertIs(config.private_mode, True)
        self.assertTrue(any("could not be saved" in n for n in notes))

    def test_private_mode_stored_shapes(self):
        import core.config as config_module
        import core.private_mode as private_mode

        for value, expected in (
                (True, True), (False, False), ("true", True),
                (" TRUE ", True), ("false", False), ("no", False),
                (1, False), (None, False)):
            self.patch_attr(
                config_module.config, "private_mode", value)
            self.assertIs(private_mode.private_mode_on(), expected)

    def test_first_task_keeps_unsent_draft(self):
        from gui.window_shell_assistant import ShellAssistantMixin

        class ShellHost(QWidget, ShellAssistantMixin):
            pass

        shell = ShellHost()
        notes = []
        sent = []
        shell._add_system = notes.append
        shell.input_cmd = QLineEdit("my unsent draft")
        shell._send_typed_message = lambda: sent.append(True)
        self.assertFalse(shell._send_home_command("Open Notepad"))
        self.assertEqual(shell.input_cmd.text(), "my unsent draft")
        self.assertEqual(sent, [])
        self.assertTrue(any("still in the box" in n for n in notes))
        shell.input_cmd.setText("")
        self.assertTrue(shell._send_home_command("Open Notepad"))
        self.assertEqual(sent, [True])
        shell.deleteLater()

        composer = QLineEdit("draft")
        self.host.input_cmd = composer
        self.host._add_system = notes.append
        self.host._send_home_command = lambda text: False
        self.host._send_typed_message = lambda: sent.append(True)
        self.host._send_first_task_command()
        self.assertEqual(composer.text(), "draft")

    def test_attention_state_and_label_honesty(self):
        now = datetime.datetime.now().astimezone()

        class Ledger:
            def all_records(self):
                return [
                    {"state": " Done ", "title": "Old",
                     "pending_approval": {"label": "x"}},
                    {"state": "running", "title": "",
                     "pending_approval": {"label": ""}},
                    {"state": "running", "title": "T",
                     "pending_question": "none"},
                ]

        class Reminders:
            @staticmethod
            def get_all_reminders_with_epoch():
                return [
                    {"label": "", "fire_at_epoch": 0},
                    {"label": "Year old", "fired": "true",
                     "fire_at_epoch": now.timestamp() - 86400},
                    {"label": "Water plants", "fired": False,
                     "fire_at_epoch": now.timestamp() - 60},
                ]

        self.patch("TaskLedger", Ledger)
        self.patch("scheduler", Reminders)
        body = QWidget()
        self.host._home_attention_body = QVBoxLayout(body)
        self.host._refresh_home_attention()
        texts = _texts(body)
        self.assertEqual(self.host._home_attention_total, 2)
        self.assertTrue(any(
            "A task — approval waiting" == t for t in texts))
        self.assertFalse(any(t.endswith(":") for t in texts))
        self.assertTrue(any("Water plants" in t for t in texts))
        self.assertFalse(any("Year old" in t for t in texts))

    def test_now_doing_verb_state_and_elapsed(self):
        created = (
            datetime.datetime.now().astimezone()
            - datetime.timedelta(hours=3)).isoformat()

        class Ledger:
            def all_records(self):
                return [
                    {"state": " Running ", "title": "LiveJob",
                     "created_at": created},
                    {"state": "paused", "title": "PausedJob",
                     "created_at": created},
                ]

        self.patch("TaskLedger", Ledger)
        line = QLabel()
        elapsed = QLabel()
        self.host.home_now_doing = line
        self.host.home_now_doing_elapsed = elapsed
        self.host._refresh_home_now()
        self.assertIn("Now doing: LiveJob", line.text())
        self.assertRegex(elapsed.text(), r"^3:00:\d\d$")

        class PausedLedger:
            def all_records(self):
                return [{"state": "paused", "title": "PausedJob",
                         "created_at": created}]

        self.patch("TaskLedger", PausedLedger)
        self.host._refresh_home_now()
        self.assertIn("Paused: PausedJob", line.text())

    def test_alerts_junk_subscription_and_dedupe(self):
        due = (datetime.date.today()
               + datetime.timedelta(days=2)).isoformat()

        class MoneyAlerts:
            @staticmethod
            def _load_envelopes():
                return (["junk", {"key": "Food", "budget": 100,
                                   "spent": 150}], 0)

        class Money:
            @staticmethod
            def subscription_audit(action="list"):
                return ("Music renews %s\n"
                        "Music renews %s\n" % (due, due))

        self.patch("money_alerts", MoneyAlerts)
        self.patch("skills_money_budget", Money)
        body = QWidget()
        self.host._home_alerts_body = QVBoxLayout(body)
        self.host._refresh_home_alerts()
        texts = _texts(body)
        self.assertTrue(any("couldn't be read" in t for t in texts))
        renewals = [t for t in texts if "renews soon" in t]
        self.assertEqual(len(renewals), 1)
        self.assertNotIn(due, renewals[0])

    def test_docs_total_and_junk_empty_state(self):
        class Docs:
            data = {"files": [{"title": "a"}], "total": 99}

            @classmethod
            def list_documents(cls, limit=20):
                return cls.data

        self.patch("document_memory", Docs)
        body = QLabel()
        self.host._home_docs_body = body
        self.host._refresh_home_docs()
        self.assertIn("a", body.text())
        self.assertIn("More in Memory.", body.text())
        Docs.data = {"files": ["junk"], "total": 0}
        self.host._home_docs_body = body
        self.host._refresh_home_docs()
        self.assertEqual(body.text(), "Documents unavailable.")
        Docs.data = {"files": [], "total": 0}
        self.host._home_docs_body = body
        self.host._refresh_home_docs()
        self.assertEqual(body.text(), "No documents in memory yet.")

    def test_suggestions_deduped(self):
        class Registry:
            @staticmethod
            def pending():
                return [{"id": "1", "text": "Same"},
                        {"id": "2", "text": " same "},
                        {"id": "3", "text": "Other"}]

        class Suggestions:
            @staticmethod
            def default_registry():
                return Registry()

        self.patch("suggestions", Suggestions)
        body = QWidget()
        self.host._home_sugg_body = QVBoxLayout(body)
        self.host._refresh_home_suggestions()
        texts = [t for t in _texts(body) if t.strip()]
        self.assertEqual(
            len([t for t in texts if t.strip().lower() == "same"]), 1)
        self.assertEqual(self.host._home_sugg_total, 2)

    def test_declined_pieces_case_insensitive(self):
        class Onboarding:
            @staticmethod
            def declined_pieces():
                return [" Browser ", "GOOGLE"]

        self.patch("setup_pieces", Onboarding)
        self.assertEqual(
            self.host._declined_setup_pieces(),
            {"browser", "google"})

    def test_news_junk_and_future_stamps_do_not_wedge(self):
        started = []

        class Worker:
            def __init__(self, parent=None):
                started.append(True)
                self.result = None
                self.finished = types.SimpleNamespace(
                    connect=lambda *args: None)

            def isRunning(self):
                return False

            def start(self):
                pass

        import gui.window_home_hud as hud

        class FetchWorker:
            def __init__(self, fn):
                started.append(True)
                self.result = None
                self.finished = types.SimpleNamespace(
                    connect=lambda *args: None)

            def start(self):
                pass

            def deleteLater(self):
                pass

        self.patch_attr(hud, "_HomeFetchWorker", FetchWorker)
        briefing = QWidget()
        QVBoxLayout(briefing)
        self.host._home_accordion_bodies = {"briefing": briefing}
        self.host._track_home_fetch_worker = lambda worker: worker
        self.host._home_news_worker = None
        self.host._home_news_done = True
        self.host._home_news_fetched_at = "junk"
        self.host._home_news_last_try = "junk"
        self.host._refresh_home_news()
        self.assertEqual(started, [True])

        started.clear()
        self.host._home_news_worker = None
        self.host._home_news_heads = None
        self.host._home_news_fetched_at = time.monotonic() + 999999
        self.host._home_news_last_try = 0.0
        self.host._refresh_home_news()
        self.assertEqual(started, [True])

    def test_weather_cleared_city_hides_inflight_result(self):
        block = QWidget()
        block.setVisible(True)
        temp = QLabel("old")
        self.host._home_weather_block = block
        self.host.home_weather_temp = temp
        self.host._home_weather_city = None
        self.host._home_weather_fetched = True
        worker = types.SimpleNamespace(
            result={"temp_c": 30, "condition": "Sunny"})
        self.host._home_weather_worker = worker
        self.host._on_home_weather_done(worker)
        self.assertFalse(block.isVisible())
        self.assertEqual(temp.text(), "old")

    def test_preview_counts_capped_and_unknown_not_empty(self):
        previews = {}
        for key in ("attention", "docs"):
            previews[key] = QLabel()
        self.host._home_accordion_previews = previews
        rail = {"suggestions": QLabel()}
        self.host._home_rail_previews = rail
        self.host._home_attention_total = 10 ** 20
        self.host._home_sugg_total = 10 ** 20
        self.host._home_docs_body = QLabel("")
        self.host._refresh_home_previews()
        self.assertIn("99+", previews["attention"].text())
        self.assertNotIn(str(10 ** 20), previews["attention"].text())
        self.assertIn("99+", rail["suggestions"].text())
        self.assertEqual(
            previews["docs"].text(), "Documents unavailable.")

    def test_download_junk_returns_not_success(self):
        class Downloads:
            @staticmethod
            def cancel():
                return "false"

        self.patch("downloads", Downloads)
        label = QLabel("Downloading")
        self.host._home_dl_stage_label = label
        self.host._on_home_download_cancel()
        self.assertIn("Couldn't cancel", label.text())
        self.host._setup_local_brain = lambda: "false"
        self.host._on_home_download_retry()
        self.assertIn("Couldn't restart", label.text())

    def test_download_state_shapes_and_duplicate_stage(self):
        class LocalAssets:
            @staticmethod
            def pack_progress():
                return {
                    "complete": False,
                    "state": " Paused ",
                    "current_stage": " EARS ",
                    "stages": [
                        {"stage": "ears", "done_bytes": 10,
                         "total_bytes": 100},
                        {"stage": "ears", "done_bytes": 99,
                         "total_bytes": 100},
                    ],
                    "overall_done_bytes": 10,
                    "overall_total_bytes": 100,
                }

            @staticmethod
            def effective_whisper_model_name():
                return "small"

        class Downloads:
            @staticmethod
            def is_running():
                return False

        self.patch("local_assets", LocalAssets)
        self.patch("downloads", Downloads)
        card = QWidget()
        card.setVisible(True)
        self.host.home_download_card = card
        self.host._brain_engine = lambda: "local"
        self.host._home_dl_stage_label = QLabel()
        self.host._home_dl_detail_label = QLabel()
        self.host._home_dl_prev = ("junk", None)
        self.host.setup_banner = None
        self.host._refresh_home_download_card()
        self.assertIn(
            "paused", self.host._home_dl_stage_label.text())
        timer = getattr(self.host, "_home_dl_timer", None)
        if timer is not None:
            timer.stop()

    def test_home_clean_strips_hidden_characters(self):
        from gui.window_home_hud import _home_clean

        self.assertEqual(
            _home_clean("a\u200bb\x85c\u2060d\u00ade"), "abcde")

    def test_tiles_pin_failure_and_dead_default(self):
        import gui.skill_pins as skill_pins

        def broken(settings=None):
            raise OSError("broken")

        self.patch_attr(skill_pins, "pinned_tools", broken)
        self.host.settings = None
        body = QWidget()
        layout = QVBoxLayout(body)
        self.host._fill_home_tiles_body(layout, {})
        self.assertTrue(any(
            "couldn't be checked" in t for t in _texts(body)))
        self.assertIsNone(self.host._home_tiles_pins)

        self.patch_attr(
            skill_pins, "pinned_tools", lambda settings=None: [])
        body2 = QWidget()
        layout2 = QVBoxLayout(body2)
        if hasattr(self.host, "_open_cost_ledger"):
            delattr(self.host, "_open_cost_ledger")
        self.host._fill_home_tiles_body(layout2, {})
        buttons = body2.findChildren(QPushButton)
        cost = [b for b in buttons if b.text() == "Money"]
        if cost:
            self.assertFalse(cost[0].isEnabled())
            self.assertIn("unavailable", cost[0].toolTip())


if __name__ == "__main__":
    unittest.main()
