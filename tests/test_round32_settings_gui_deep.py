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


class SearchCompletenessTests(unittest.TestCase):
    def test_nested_cards_in_registry(self):
        for title in ("A choice about watching what you do",
                      "Folders VYUK may use", "Your stored facts",
                      "Desktop citizenship"):
            self.assertIn(title, ss.CARD_SYNONYMS)
            self.assertIn(title, ss.CARD_VOICE)
            self.assertTrue(ss.card_effect_line(title), title)
            self.assertNotIn("Settings only", ss.card_voice_line(
                "Folders VYUK may use"))

    def test_plain_queries_find_cards(self):
        cases = {
            "hey vyuk": "Microphone",
            "wake word": "Microphone",
            "start on boot": "Presence",
            "autostart": "Presence",
            "budget": "Usage & cost",
            "daily limit": "Usage & cost",
            "accessibility": "Appearance",
            "animations": "Appearance",
            "accent": "Appearance",
            "uninstall": "Desktop citizenship",
            "allowed folders": "Folders VYUK may use",
            "wipe facts": "Your stored facts",
            "continuous display": "A choice about watching what you do",
        }
        for query, title in cases.items():
            self.assertEqual(
                ss.rank_cards(query, _TITLES)[0], title, query)

    def test_body_match_needs_word_start(self):
        self.assertIsNone(ss.match_tier(
            "reset", "Briefing voice", "briefing voice preset"))
        self.assertIsNone(ss.match_tier(
            "gain", "Privacy & security", "against the rules"))
        self.assertEqual(ss.match_tier(
            "pin", "Privacy & security", "voice pin set"),
            ss.TIER_SYNONYM_EXACT)
        self.assertEqual(ss.match_tier(
            "lock", "Privacy & security", "session locked"),
            ss.TIER_SYNONYM_EXACT)

    def test_multi_word_query_matches_scattered_words(self):
        self.assertEqual(ss.match_tier(
            "sounds night", "Whisper hours",
            "she speaks softer at night; sounds"),
            ss.TIER_BODY)
        self.assertIsNone(ss.match_tier(
            "interface zebra", "Sounds", "interface sounds"))


@unittest.skipUnless(_QT, "Qt unavailable")
class SettingsGuiTests(WindowBase):
    def test_search_map_and_values_and_stale_sync(self):
        w = self.window
        w._ensure_page(4)
        self.assertNotIn("Device", w._settings_card_titles)
        self.assertIn("Folders VYUK may use", w._settings_card_titles)
        self.assertIn("Your stored facts", w._settings_card_titles)
        self.assertEqual(
            w._settings_card_voice_labels[
                "A choice about watching what you do"].text(),
            ss.card_voice_line("A choice about watching what you do"))
        self.assertNotIn(
            "unknown",
            w._settings_card_value_labels["Screen watching"].text())
        self.assertNotIn(
            "granted",
            w._settings_card_value_labels["Browser control"].text())
        self.assertNotIn(
            "\u2014", w._settings_card_value_labels["Microphone"].text())
        self.assertIn(
            "Meeting quiet",
            w._settings_card_value_labels["Quiet hours"].text())
        w._settings_card_titles["Sounds"] = "sounds zzzstale"
        w._on_settings_search("zzzstale")
        self.assertIn("No setting matches",
                      w._settings_search_count.text())
        w._on_settings_search("")
        config = sys.modules[
            w._refresh_settings_on_open.__module__].config
        old = config.private_mode
        try:
            config.private_mode = True
            w._refresh_settings_on_open()
            self.assertTrue(w.chk_private_mode.isChecked())
            config.private_mode = False
            w._refresh_settings_on_open()
            self.assertFalse(w.chk_private_mode.isChecked())
            self.assertIn("Private mode",
                          w.private_mode_label.text())
        finally:
            config.private_mode = old
            w._refresh_settings_on_open()

    def test_store_rows_refresh_and_reset_sync(self):
        w = self.window
        w._ensure_page(4)
        from voice_assistant.core.gui_facade import (
            qsettings_get, qsettings_set)
        qsettings_set("sounds_enabled", False, settings=w.settings)
        qsettings_set("suggestions/enabled", False,
                      settings=w.settings)
        w._refresh_settings_store_rows()
        self.assertIn("(changed)",
                      w._w9_model_rows["sounds_enabled"].text())
        self.assertTrue(
            w._w9_model_reset_btns["sounds_enabled"].isVisibleTo(
                w._w9_model_rows["sounds_enabled"].parentWidget())
            or not w._w9_model_reset_btns["sounds_enabled"].isHidden())
        w._w9_model_reset_btns["sounds_enabled"].click()
        self.assertTrue(qsettings_get(
            "sounds_enabled", settings=w.settings))
        self.assertTrue(w.chk_sounds.isChecked())
        self.assertTrue(w.earcons.enabled)
        self.assertNotIn("(changed)",
                         w._w9_model_rows["sounds_enabled"].text())
        qsettings_set("suggestions/enabled", True,
                      settings=w.settings)

    def test_toggle_save_failure_is_named(self):
        w = self.window
        w._ensure_page(4)
        config = sys.modules[
            w._refresh_settings_on_open.__module__].config
        old_private = config.private_mode
        old_persist = w._persist_config_setting
        try:
            w._persist_config_setting = lambda k, v: False
            w._on_private_mode_toggled(not old_private)
            self.assertIn("could not be saved",
                          w.settings_feedback_label.text())
            w._on_calendar_quiet_toggled(True)
            self.assertIn("could not be saved",
                          w.settings_feedback_label.text())
        finally:
            w._persist_config_setting = old_persist
            config.private_mode = old_private
            w._refresh_settings_on_open()


if __name__ == "__main__":
    unittest.main()
