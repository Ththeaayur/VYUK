import os
import pathlib
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import settings_search as ss

try:
    import PySide6
    from tests.test_chat_ui import WindowBase
    _QT = True
except Exception:
    _QT = False
    WindowBase = object

_TITLES = list(ss.CARD_SYNONYMS)


class SearchRankingTests(unittest.TestCase):
    def test_mid_word_substrings_do_not_match(self):
        self.assertEqual(ss.rank_cards("phone", _TITLES)[0], "Devices")
        self.assertNotIn("Microphone", ss.rank_cards("phone", _TITLES))
        self.assertEqual(ss.rank_cards("face", _TITLES), [])
        self.assertEqual(ss.rank_cards("pen", _TITLES), [])
        self.assertEqual(ss.rank_cards("notes", _TITLES), [])
        self.assertEqual(ss.rank_cards("date", _TITLES), [])
        self.assertNotIn(
            "How VYUK thinks", ss.rank_cards("keyboard", _TITLES))

    def test_plain_words_find_their_card_first(self):
        cases = {
            "lock": "Privacy & security",
            "voice pin": "Privacy & security",
            "private mode": "Privacy & security",
            "google": "How VYUK thinks",
            "sign in": "How VYUK thinks",
            "account": "How VYUK thinks",
            "shortcut key": "Keyboard shortcuts",
            "watchers": "Notices",
            "phone": "Devices",
        }
        for query, title in cases.items():
            self.assertEqual(
                ss.rank_cards(query, _TITLES)[0], title, query)

    def test_prefix_typing_and_phrases_still_match(self):
        self.assertIn("Microphone", ss.rank_cards("micr", _TITLES))
        self.assertIn(
            "Whisper hours",
            ss.rank_cards("make her quieter please", _TITLES))
        self.assertEqual(
            ss.rank_cards("theme", _TITLES)[0], "Appearance")


class VoiceAndEffectHonestyTests(unittest.TestCase):
    def test_no_voice_example_the_router_refuses(self):
        for title in ("Whisper hours", "Briefing voice",
                      "Voice bridge", "Notices"):
            line = ss.card_voice_line(title)
            self.assertNotIn("You can also say", line, title)
            self.assertIn("Settings only", line, title)

    def test_privacy_line_names_private_mode_exception(self):
        self.assertIn(
            "private mode", ss.card_voice_line("Privacy & security"))

    def test_session_only_and_reference_effect_lines(self):
        self.assertIn(
            "this session only",
            ss.card_effect_line("Screen watching"))
        self.assertIn(
            "this session only", ss.card_effect_line("Voice bridge"))
        self.assertIn(
            "boot screen", ss.card_effect_line("Appearance"))
        self.assertEqual(ss.card_effect_line("About"), "")
        self.assertEqual(ss.card_effect_line("What's new"), "")

    def test_help_copy_matches_the_page(self):
        src = (ROOT / "gui" / "pf_settings_help.py").read_text(
            encoding="utf-8")
        self.assertNotIn("wiring step", src)
        self.assertNotIn("matching cards stay visible", src)
        self.assertIn("Connections", src)

    def test_doctor_reset_names_home_city_and_hud_as_reset(self):
        src = (ROOT / "gui" / "window_pages_system.py").read_text(
            encoding="utf-8")
        self.assertNotIn("home-city and HUD-profile choices stay", src)
        self.assertIn("Home city and HUD profile", src)


@unittest.skipUnless(_QT, "Qt unavailable")
class SettingsGuiDeep2Tests(WindowBase):
    def test_stale_controls_sync_on_open(self):
        w = self.window
        w._ensure_page(4)
        from voice_assistant.core.gui_facade import qsettings_set
        qsettings_set("watchers/enabled", True, settings=w.settings)
        qsettings_set("watchers/battery", False, settings=w.settings)
        qsettings_set("presence/connect_on_launch", True,
                      settings=w.settings)
        qsettings_set("presence/briefing_enabled", True,
                      settings=w.settings)
        qsettings_set("presence/briefing_time", "06:15",
                      settings=w.settings)
        qsettings_set("ears/pause_while_media", True,
                      settings=w.settings)
        qsettings_set("sounds/cue_wake", False, settings=w.settings)
        w.chk_watch_master.blockSignals(True)
        w.chk_watch_master.setChecked(False)
        w.chk_watch_master.blockSignals(False)
        w._refresh_settings_on_open()
        self.assertTrue(w.chk_watch_master.isChecked())
        self.assertFalse(w.chk_watch_battery.isChecked())
        self.assertTrue(w.chk_watch_battery.isEnabled())
        self.assertTrue(w.chk_connect_launch.isChecked())
        self.assertTrue(w.chk_briefing.isChecked())
        self.assertEqual(
            w.time_briefing.time().toString("HH:mm"), "06:15")
        self.assertTrue(w.chk_media_pause.isChecked())
        if "wake" in w.cue_checks:
            self.assertFalse(w.cue_checks["wake"].isChecked())

    def test_toggle_save_failure_reverts_and_names(self):
        w = self.window
        w._ensure_page(4)
        import voice_assistant.core.gui_facade as facade
        old = facade.qsettings_set_noted
        facade.qsettings_set_noted = lambda *a, **k: False
        try:
            before = w.chk_suggestions_enabled.isChecked()
            w.chk_suggestions_enabled.setChecked(not before)
            self.assertEqual(
                w.chk_suggestions_enabled.isChecked(), before)
            self.assertIn(
                "Couldn't save", w.settings_feedback_label.text())
            before = w.chk_watch_master.isChecked()
            w.chk_watch_master.setChecked(not before)
            self.assertEqual(w.chk_watch_master.isChecked(), before)
            before = w.chk_media_pause.isChecked()
            w.chk_media_pause.setChecked(not before)
            self.assertEqual(w.chk_media_pause.isChecked(), before)
        finally:
            facade.qsettings_set_noted = old
            w._refresh_settings_on_open()

    def test_search_query_renders_as_plain_text(self):
        w = self.window
        w._ensure_page(4)
        from PySide6.QtCore import Qt
        w._on_settings_search("<b>zebra</b>")
        self.assertEqual(
            w._settings_search_count.textFormat(),
            Qt.TextFormat.PlainText)
        self.assertIn("<b>zebra</b>", w._settings_search_count.text())
        w._on_settings_search("")

    def test_card_values_for_readable_cards(self):
        w = self.window
        w._ensure_page(4)
        w._refresh_settings_card_values()
        self.assertIn(
            "passphrase",
            w._settings_card_value_labels[
                "Backup passphrase"].text().lower())
        self.assertIn(
            "Summon hotkey",
            w._settings_card_value_labels[
                "Keyboard shortcuts"].text())
        self.assertTrue(
            w._settings_card_value_labels[
                "A choice about watching what you do"].text())

    def test_store_reset_theme_removes_the_key(self):
        w = self.window
        w._ensure_page(4)
        from voice_assistant.core.gui_facade import (
            qsettings_contains, qsettings_set)
        qsettings_set("theme", "Sunset", settings=w.settings)
        w._refresh_settings_store_rows()
        btn = w._w9_model_reset_btns.get("theme")
        self.assertIsNotNone(btn)
        btn.click()
        self.assertFalse(
            qsettings_contains("theme", settings=w.settings))


if __name__ == "__main__":
    unittest.main()
