from __future__ import annotations

import os
import pathlib
import sys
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
        QApplication, QLabel, QLineEdit, QMenu, QPushButton,
        QVBoxLayout, QWidget)
    _QT = True
except Exception:
    _QT = False


def _app():
    return QApplication.instance() or QApplication([])


class _Missing:
    pass


_MISSING = _Missing()


@unittest.skipUnless(_QT, "Qt unavailable")
class HomeGuiDeep3Tests(unittest.TestCase):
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

    def test_action_guard_truthiness(self):
        from gui import pending_approval
        from gui.window_home_hud import first_task_home_state

        seen = []
        self.patch_attr(
            pending_approval, "resolve_pending_answer",
            lambda task_id, approved, **kw: seen.append(approved)
            or {"status": "ok"})
        self.patch("TaskLedger", object)
        for value in ("false", "yes", 1, None):
            self.host._resolve_pending("t1", value)
        self.host._resolve_pending("t1", True)
        self.assertEqual(seen, [False, False, False, False, True])

        state = first_task_home_state(
            onboarded="false", guided_done=False, done="false",
            can_serve="false", serve_reason="no\nbrain")
        self.assertFalse(state["show_done_moment"])
        self.assertFalse(state["show_task_card"])
        self.assertIsNone(state["can_serve"])
        state = first_task_home_state(
            onboarded=True, guided_done="false", done=False,
            can_serve=False, serve_reason="no\nbrain" + "x" * 500)
        self.assertTrue(state["show_task_card"])
        self.assertIn("no brain", state["task_body"])
        self.assertLess(len(state["task_body"]), 320)

        class Live:
            is_connected = "false"

        self.patch("live_session", Live)
        self.host._connected = "false"
        self.assertFalse(self.host._first_task_is_connected())

        import voice_assistant.core.brain.engine_health as health
        self.patch_attr(
            health, "can_serve_configured",
            lambda engine: {"ok": "false", "reason": "x"})
        self.assertEqual(self.host._first_task_can_serve(), (None, ""))
        self.patch_attr(
            health, "can_serve_configured",
            lambda engine: {"ok": False, "reason": "no\nbrain"})
        self.assertEqual(
            self.host._first_task_can_serve(), (False, "no brain"))

    def test_hands_free_checked_shape_and_draft_kept(self):
        import voice_assistant.core.hands_free as hands_free

        calls = []
        state = types.SimpleNamespace(active=False)
        self.patch_attr(hands_free, "new_state", lambda: state)
        self.patch_attr(
            hands_free, "enter_mode",
            lambda st, source=None: calls.append("enter"))
        self.patch_attr(
            hands_free, "exit_mode",
            lambda st: calls.append("exit"))
        self.patch_attr(hands_free, "save_mode", lambda st: "false")
        notes = []
        self.host._add_system = notes.append
        self.host._apply_hands_free_mode = lambda: None
        self.host._on_hands_free_switch_clicked("false")
        self.assertEqual(calls, ["exit"])
        self.assertTrue(any("could not be saved" in n for n in notes))
        self.host._on_hands_free_switch_clicked(True)
        self.assertEqual(calls, ["exit", "enter"])

        composer = QLineEdit("my unsent draft")
        self.host.input_cmd = composer
        sent = []
        self.host._send_typed_message = lambda: sent.append(True)
        self.host._hands_free_actions()["calendar"]()
        self.assertEqual(composer.text(), "my unsent draft")
        self.assertEqual(sent, [])
        self.assertTrue(any("still in the box" in n for n in notes))
        composer.setText("")
        self.host._hands_free_actions()["calendar"]()
        self.assertEqual(sent, [True])

    def test_update_line_shapes_and_download_scheme(self):
        from gui.room_home import update_line_for

        shown = update_line_for(
            {"version": "2.0", "manual_install": "false",
             "message": "hi\nthere"}, None)
        self.assertEqual(shown["action"], "settings_about")
        shown = update_line_for(
            {"version": "9" * 500, "manual_install": True,
             "message": "x\n" * 300}, None)
        self.assertIsNone(shown["text"])
        shown = update_line_for(
            {"version": "2.0", "manual_install": True,
             "download_url": "file:///etc/passwd"}, None)
        self.assertNotIn("file://", shown["text"])
        shown = update_line_for(
            None, {"version": "2.0", "manual_install": "false"})
        self.assertEqual(shown["action"], "settings_about")
        shown = update_line_for(
            None, None,
            whats_new=[{"version": "2.0", "text": "new\nthing"}])
        self.assertEqual(shown["text"], "New in VYUK 2.0: new thing")
        shown = update_line_for(
            None, None, allowance={
                "action": "warn", "requests_today": True,
                "budget": 50})
        self.assertIsNone(shown["text"])
        shown = update_line_for(
            None, None, allowance={
                "action": "warn", "requests_today": 10 ** 20,
                "budget": 50})
        self.assertIsNone(shown["text"])

        opened = []
        from PySide6.QtGui import QDesktopServices
        self.patch_attr(
            QDesktopServices, "openUrl",
            staticmethod(lambda url: opened.append(url.toString())
                         or True))
        cards = []
        self.host.show_settings_card = cards.append

        class Quiet:
            @staticmethod
            def read_offer():
                return {"download_url": "javascript:alert(1)"}

        self.patch("updater_quiet_check", Quiet)
        self.host._on_home_update_line_activated("download")
        self.assertEqual(opened, [])
        self.assertEqual(cards, ["About"])

    def test_dots_state_line_and_mic_arc(self):
        from gui.window_home_hud import MicLevelArc

        dots = QWidget()
        self.host.home_conn_dots = dots
        self.host._home_conn_dots_muted = "#888888"
        self.host.home_quiet_pill = None
        self.host.home_private_pill = None
        self.host.home_mute_pill = None

        class Live:
            is_connected = True

        self.patch("live_session", Live)
        self.host._refresh_home_pills()
        self.assertIn("background-color:", dots.styleSheet())
        self.assertEqual(dots.toolTip(), "Connected")

        line = QLabel("old")
        self.host.home_state_line = line
        self.host._muted_label_active = "false"
        self.host._status_raw = "LISTENING"
        self.host.visualizer = None
        self.host._refresh_home_state_line()
        self.assertNotEqual(line.text(), "old")

        arc = MicLevelArc()
        for value in (float("nan"), float("inf"), True, None):
            arc.set_level(value)
            self.assertEqual(arc.level, 0.0)
        arc.set_level(0.5)
        self.assertEqual(arc.level, 0.5)

    def test_greeting_counts_and_result_shape(self):
        greeting = QLabel()
        greeting.resize(600, 30)
        self.host.home_greeting = greeting

        class Worker:
            result = (10 ** 20, 10 ** 20, 10 ** 20)

        worker = Worker()
        self.host._home_greeting_worker = worker
        self.host._on_home_greeting_done(worker)
        self.assertIn("99+ approvals", greeting.toolTip())
        self.assertLess(len(greeting.toolTip()), 120)

        worker.result = "abc"
        self.host._home_greeting_worker = worker
        self.host._on_home_greeting_done(worker)
        self.assertEqual(greeting.text(), "Couldn't check your day.")

    def test_city_entry_validation_and_save_honesty(self):
        import gui.window_home_hud as hud

        prompt = QLineEdit()
        prompt.setVisible(True)
        self.host._home_city_prompt = prompt
        prompt.setText("   ")
        self.host._on_home_city_entered()
        self.assertTrue(prompt.isVisible())
        self.assertIn("city", prompt.toolTip().lower())

        saved = []
        self.patch_attr(
            hud, "qsettings_set",
            lambda key, value: saved.append((key, value)))
        self.patch(
            "save_env_setting",
            lambda key, value: saved.append((key, value)))
        config = types.SimpleNamespace(home_city="")
        self.patch("config", config)
        refreshed = []
        self.host._refresh_home_weather = lambda: refreshed.append(True)
        prompt.setText("  New\nDelhi‮  " + "x" * 300)
        self.host._on_home_city_entered()
        self.assertFalse(prompt.isVisible())
        self.assertLessEqual(len(config.home_city), 120)
        self.assertNotIn("\n", config.home_city)
        self.assertEqual(refreshed, [True])

        def fail(key, value):
            raise RuntimeError("disk")

        self.patch_attr(hud, "qsettings_set", fail)
        prompt.setVisible(True)
        prompt.setText("Pune")
        self.host._on_home_city_entered()
        self.assertTrue(prompt.isVisible())
        self.assertIn("could not be saved", prompt.toolTip())
        self.assertEqual(self.host._weather_glyph_for(123), "☁")

    def test_more_menu_dead_actions_and_labels(self):
        for name in ("home_permissions_pill", "btn_connect",
                     "home_mute_pill", "home_conn_dots"):
            widget = QWidget()
            widget.setVisible(False)
            setattr(self.host, name, widget)
        self.host._connected = True

        class Live:
            is_connected = True

        self.patch("live_session", Live)

        class Audio:
            is_muted = "false"

        self.patch("audio_manager", Audio())
        self.host._mic_health_key = ["unhashable"]
        captured = {}
        import gui.window_home_hud as hud

        class CapturingMenu(QMenu):
            def exec(self, *args):
                captured["actions"] = [
                    (a.text(), a.isEnabled())
                    for a in self.actions()]
                return None

        self.patch_attr(hud, "QMenu", CapturingMenu)
        self.host._show_home_more_menu()
        actions = dict(captured["actions"])
        self.assertIn("Disconnect", actions)
        self.assertFalse(actions["Disconnect"])
        self.assertIn("Mute microphone", actions)
        self.assertIn("Microphone health: No stream yet", actions)
        self.assertFalse(actions["Export chat"])
        self.assertFalse(actions["Share screen"])

    def test_tiles_duplicates_and_preview_bounds(self):
        import gui.skill_pins as skill_pins

        self.host.settings = object()
        self.patch_attr(
            skill_pins, "pinned_tools",
            lambda settings=None: ["send_email", "send_email",
                                   " ", 7, "set_reminder"])
        body = QWidget()
        body_layout = QVBoxLayout(body)
        self.host.home_capability_tiles = body
        self.host._home_tiles_pins = []
        self.host._home_tiles_grid = None
        self.host._refresh_home_capability_tiles()
        buttons = [b.text() for b in body.findChildren(QPushButton)]
        self.assertEqual(len(buttons), 2)
        self.assertTrue(all(
            not b.isEnabled()
            for b in body.findChildren(QPushButton)))

        briefing = QLabel("line\n" + "x" * 500)
        docs = QLabel("doc\n" + "y" * 500)
        comms = QLabel("")
        self.host.briefing_summary = QLabel("sum\n" + "z" * 500)
        self.host._home_docs_body = docs
        self.host._home_comms_body = comms
        self.host._home_accordion_previews = {
            "briefing": briefing, "docs": QLabel()}
        self.host._home_rail_previews = {"comms": QLabel()}
        self.host._refresh_home_previews()
        self.assertLessEqual(len(briefing.text()), 300)
        self.assertNotIn("\n", briefing.text())
        self.assertEqual(
            self.host._home_rail_previews["comms"].text(),
            "Mail status unavailable.")

    def test_download_card_shapes_and_returns(self):
        card = QWidget()
        stage = QLabel()
        detail = QLabel()
        self.host.home_download_card = card
        self.host._home_dl_stage_label = stage
        self.host._home_dl_detail_label = detail
        self.host._home_dl_bar = None
        self.host._home_dl_cancel_btn = None
        self.host._home_dl_retry_btn = None
        self.host._brain_engine = lambda: "local"
        self.host.setup_banner = None

        progress = {
            "complete": False, "state": "downloading",
            "current_stage": ["brain"],
            "stages": [{"stage": "brain", "done_bytes": 0,
                        "total_bytes": 100, "pct": 100,
                        "error": "false"}],
            "overall_done_bytes": 0, "overall_total_bytes": 100,
            "overall_pct": 100,
        }

        class Assets:
            @staticmethod
            def pack_progress():
                return progress

        class Downloads:
            @staticmethod
            def is_running():
                return True

            @staticmethod
            def cancel():
                return False

        self.patch("local_assets", Assets)
        self.patch("downloads", Downloads)
        self.host._refresh_home_download_card()
        self.assertIn("(0%)", stage.text())
        self.assertNotIn("Couldn't download", stage.text())
        self.host._on_home_download_cancel()
        self.assertIn("Couldn't cancel", stage.text())

        self.host._setup_local_brain = lambda: False
        self.host._on_home_download_retry()
        self.assertIn("Couldn't restart", stage.text())

    def test_placeholder_scale_and_hidden_toggle(self):
        import gui.window_home_hud as hud

        composer = QLineEdit()
        self.host.input_cmd = composer
        self.host.resize(640, 800)
        self.host._status_raw = "LISTENING"
        self.patch_attr(
            hud, "qsettings_get", lambda key: float("nan"))
        self.host._sync_composer_placeholder()
        self.assertEqual(composer.placeholderText(), "Listening…")
        self.patch_attr(hud, "qsettings_get", lambda key: "false")
        self.host._sync_composer_placeholder()
        self.assertEqual(composer.placeholderText(), "Listening…")

        parent = QWidget()
        body = QWidget(parent)
        preview = QLabel(parent)
        body.setVisible(True)
        preview.setVisible(False)
        parent.setVisible(False)
        self.host._home_accordion_bodies = {"docs": body}
        self.host._home_accordion_previews = {"docs": preview}
        self.host._toggle_accordion("docs")
        self.assertTrue(body.isHidden())
        self.assertFalse(preview.isHidden())
        self.host._home_rail_sections = {"comms": (body, preview)}
        self.host._toggle_rail_section("comms")
        self.assertFalse(body.isHidden())
        self.assertTrue(preview.isHidden())


if __name__ == "__main__":
    unittest.main()
