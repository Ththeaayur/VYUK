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
        QApplication, QCheckBox, QLabel, QPushButton, QVBoxLayout,
        QWidget)
    _QT = True
except Exception:
    _QT = False


def _app():
    return QApplication.instance() or QApplication([])


class _Missing:
    pass


_MISSING = _Missing()


@unittest.skipUnless(_QT, "Qt unavailable")
class HomeGuiDeep6Tests(unittest.TestCase):
    def setUp(self):
        self.app = _app()
        import voice_assistant.core.gui_facade as facade
        from gui.window_home_hud import HomeHudMixin

        self.facade = facade
        self.mixin = HomeHudMixin
        self._facade_saved = {}

        class Host(QWidget, HomeHudMixin):
            pass

        self.host = Host()
        self.host.resize(1280, 800)
        self.layout = QVBoxLayout(self.host)
        self.host._refresh_home = lambda: None
        self.host._refresh_home_pills = lambda: None

    def tearDown(self):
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

    def test_banner_not_suppressed_by_unreadable_pack(self):
        banner = QLabel()
        self.layout.addWidget(banner)
        self.host.home_degradation_banner = banner
        self.patch("degradation", types.SimpleNamespace(
            degradation_notice=lambda: {
                "text": "Mic missing", "fix_route": "open Doctor"}))
        for progress in ({}, {"complete": "false"}, "junk", None):
            self.patch("local_assets", types.SimpleNamespace(
                pack_progress=lambda p=progress: p))
            self.host._refresh_home_banner()
            self.assertFalse(banner.isHidden(), progress)
            self.assertIn("Mic missing", banner.text())
        self.patch("local_assets", types.SimpleNamespace(
            pack_progress=lambda: {"complete": False}))
        self.host._refresh_home_banner()
        self.assertTrue(banner.isHidden())

    def test_banner_display_junk_notice_shapes(self):
        self.host.resize(600, 800)
        self.host._banner_full = "Full notice"
        for notice in (["junk"], {"text": 123,
                                   "fix_route": "x" * 5000},
                       {"text": "Voice degraded — ears off",
                        "fix_route": "open Doctor\u202e"}):
            self.host._banner_notice = notice
            text = self.host._banner_display_text()
            self.assertIsInstance(text, str)
            self.assertLess(len(text), 500)
            self.assertNotIn("\u202e", text)

    def test_quiet_and_mute_pills_never_stale(self):
        quiet = QPushButton("Quiet until 7:00")
        self.layout.addWidget(quiet)
        self.host.home_quiet_pill = quiet
        mute = QPushButton("Muted")
        self.layout.addWidget(mute)
        self.host.home_mute_pill = mute
        self.patch("private_mode", types.SimpleNamespace(
            private_mode_on=lambda: False))
        self.patch("live_session", types.SimpleNamespace(
            is_connected=False))
        self.patch("audio_manager", types.SimpleNamespace(
            is_muted="false"))
        for end in ("25:99", "٧:٠٠", "", None):
            self.patch("w7_wiring_daily", types.SimpleNamespace(
                quiet_hours=lambda e=end: types.SimpleNamespace(
                    window=lambda: {"end": e},
                    is_quiet=lambda: True)))
            self.mixin._refresh_home_pills(self.host)
            self.assertEqual(quiet.text(), "Quiet", end)
            self.assertFalse(quiet.isHidden(), end)
            self.assertEqual(mute.text(), "Mute")
        self.patch("w7_wiring_daily", types.SimpleNamespace(
            quiet_hours=lambda: types.SimpleNamespace(
                window=lambda: {"end": "7:00"},
                is_quiet=lambda: True)))
        self.mixin._refresh_home_pills(self.host)
        self.assertEqual(quiet.text(), "Quiet until 7:00")

    def test_download_card_not_fabricated_from_junk(self):
        card = QWidget()
        self.layout.addWidget(card)
        self.host.home_download_card = card
        self.host._home_dl_stage_label = QLabel()
        self.host._home_dl_detail_label = QLabel()
        self.host._brain_engine = lambda: "local"
        self.host._local_pack_wanted = lambda: True
        self.patch("downloads", types.SimpleNamespace(
            is_running=lambda: False))
        for progress in ({}, {"complete": False},
                         {"stages": [{"stage": "junk"}]},
                         {"stages": "junk"}):
            self.patch("local_assets", types.SimpleNamespace(
                pack_progress=lambda p=progress: p))
            self.host._refresh_home_download_card()
            self.assertTrue(card.isHidden(), progress)
        self.assertEqual(
            self.host._home_dl_format_eta(10 ** 30), "")
        self.assertEqual(self.host._home_dl_format_eta(True), "")
        self.assertEqual(
            self.host._home_dl_format_eta(90),
            "about 1 min 30 s left")

    def test_hands_free_switch_and_mute_button_sync(self):
        import voice_assistant.core.hands_free as hf

        switch = QCheckBox()
        switch.setChecked(True)
        self.host.home_hands_free_pill = switch
        self.host._hands_free_state = hf.new_state()
        self.host._apply_hands_free_mode()
        self.assertFalse(switch.isChecked())
        btn = QCheckBox()
        self.host.btn_mute = btn

        def boom():
            raise RuntimeError("x")

        self.host._toggle_mute = boom
        self.host._on_mute_pill_clicked()
        self.assertFalse(btn.isChecked())

    def test_weather_city_partial_save_rolls_back(self):
        import gui.window_home_hud as hud

        store = {"home/city": "Pune"}
        config = types.SimpleNamespace(home_city="Pune")
        self.patch("config", config)

        def boom(key, value):
            raise RuntimeError("disk")

        self.patch("save_env_setting", boom)
        saved_get = hud.qsettings_get
        saved_set = hud.qsettings_set
        hud.qsettings_get = lambda key, **kw: store.get(key)
        hud.qsettings_set = lambda key, value, **kw: store.__setitem__(
            key, value)
        try:
            self.assertFalse(self.host._set_home_city("Mumbai"))
        finally:
            hud.qsettings_get = saved_get
            hud.qsettings_set = saved_set
        self.assertEqual(store["home/city"], "Pune")
        self.assertEqual(config.home_city, "Pune")

    def test_weather_unknown_condition_and_stale_city(self):
        self.host._home_weather_temp = QLabel()
        self.host._home_weather_glyph = QLabel()
        self.host._home_weather_cond = QLabel()
        self.host._home_weather_block = QWidget()
        self.host._home_weather_city = "Mumbai"
        worker = types.SimpleNamespace(
            result={"ok": True, "temp_c": 20, "condition": ""},
            _home_fetch_city="Pune")
        self.host._home_weather_worker = worker
        self.host._on_home_weather_done(worker)
        self.assertEqual(self.host._home_weather_cond.text(), "")
        worker._home_fetch_city = "Mumbai"
        self.host._home_weather_worker = worker
        self.host._on_home_weather_done(worker)
        self.assertEqual(
            self.host._home_weather_cond.text(), "Unknown")

    def test_junk_rows_never_read_as_empty(self):
        body = QVBoxLayout()
        self.host._home_attention_body = body
        self.patch("TaskLedger", lambda: types.SimpleNamespace(
            all_records=lambda: ["junk", 42]))
        self.patch("scheduler", types.SimpleNamespace(
            get_all_reminders_with_epoch=lambda: []))
        self.host._refresh_home_attention()
        texts = [body.itemAt(i).widget().text()
                 for i in range(body.count())]
        self.assertTrue(any("Couldn't check" in t for t in texts))
        self.assertEqual(self.host._home_attention_real_total, 0)
        preview = QLabel()
        self.host._home_accordion_previews = {"attention": preview}
        self.host._refresh_home_previews()
        self.assertEqual(
            preview.text(), "Attention couldn't be checked.")

        abody = QVBoxLayout()
        self.host._home_alerts_body = abody
        self.patch("money_alerts", types.SimpleNamespace(
            _load_envelopes=lambda: (
                [{"key": "Food", "budget": "abc", "spent": 999}],
                0)))
        self.patch("skills_money_budget", types.SimpleNamespace(
            subscription_audit=lambda action=None: ""))
        self.host._refresh_home_alerts()
        texts = [c.text() for i in range(abody.count())
                 for c in abody.itemAt(i).widget().findChildren(
                     QLabel)]
        self.assertIn("A money envelope couldn't be read", texts)

        sbody = QVBoxLayout()
        self.host._home_sugg_body = sbody
        self.patch("suggestions", types.SimpleNamespace(
            default_registry=lambda: types.SimpleNamespace(
                pending=lambda: ["junk", {"text": ""}])))
        self.host._refresh_home_suggestions()
        self.assertIsNone(self.host._home_sugg_total)
        texts = [sbody.itemAt(i).widget().text()
                 for i in range(sbody.count())]
        self.assertIn("Suggestions couldn't be checked.", texts)

        block = QWidget()
        QVBoxLayout(block)
        self.host._home_news_block = block
        self.host._home_news_heads = []
        worker = types.SimpleNamespace(
            result=["junk", {"title": ""}])
        self.host._home_news_worker = worker
        self.host._on_home_news_done(worker)
        texts = [block.layout().itemAt(i).widget().text()
                 for i in range(block.layout().count())]
        self.assertIn("News unavailable.", texts)

    def test_previews_briefing_blank_and_attention_grammar(self):
        briefing = QLabel("old")
        attention = QLabel()
        self.host._home_accordion_previews = {
            "briefing": briefing, "attention": attention}
        self.host.briefing_summary = QLabel("")
        self.host._home_attention_total = 1
        self.host._home_attention_unchecked = False
        self.host._refresh_home_previews()
        self.assertEqual(briefing.text(), "Briefing unavailable.")
        self.assertEqual(attention.text(), "1 item needs attention")
        self.host._home_attention_total = 2
        self.host._refresh_home_previews()
        self.assertEqual(attention.text(), "2 items need attention")

    def test_update_line_junk_offer_falls_through(self):
        from gui.room_home import update_line_for

        shown = update_line_for(
            {"version": "!!!"}, None,
            whats_new=[{"version": "1.1", "text": "hi"}])
        self.assertEqual(shown["action"], "whats_new")
        shown = update_line_for(
            {"version": "2.0", "applies": "false",
             "min_version": ""}, None)
        self.assertEqual(shown["text"], "VYUK 2.0 is available.")
        shown = update_line_for(
            {"version": "2.0", "applies": False,
             "min_version": "!!!"}, None)
        self.assertNotIn("VYUK  first", shown["text"])
        shown = update_line_for(
            {"version": "2.0", "applies": True,
             "manual_install": True,
             "download_url": "https://github.com@evil.example/x"},
            None)
        self.assertNotIn("evil.example", shown["text"])

    def test_update_download_url_userinfo_refused(self):
        opened = []
        self.host.show_settings_card = opened.append
        self.patch("updater_quiet_check", types.SimpleNamespace(
            read_offer=lambda: {
                "download_url":
                    "https://github.com@evil.example/x"}))
        self.host._on_home_update_line_activated("download")
        self.assertEqual(opened, ["About"])


if __name__ == "__main__":
    unittest.main()
