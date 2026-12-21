import os
import pathlib
import sys
import unittest
from unittest import mock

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


class VoiceLineHonestyTests(unittest.TestCase):
    def test_usage_line_names_voice_caps(self):
        line = ss.card_voice_line("Usage & cost")
        self.assertNotIn("can't touch", line)
        self.assertIn("caps", line)

    def test_think_line_names_voice_brain_switch(self):
        line = ss.card_voice_line("How VYUK thinks")
        self.assertIn("cloud brain", line)
        self.assertIn("typing", line)

    def test_search_shapes_do_not_forge_or_crash(self):
        self.assertEqual(ss.fold_search_text(b"theme"), "")
        self.assertEqual(ss.fold_search_text(123), "")
        self.assertIsNone(ss.match_tier("theme", None, None))
        self.assertEqual(
            ss.rank_cards("theme", ["Appearance"],
                          {"Appearance": 123}), ["Appearance"])
        self.assertEqual(ss.match_cards("theme", "Appearance"), [])


@unittest.skipUnless(_QT, "Qt unavailable")
class SettingsGuiDeep3Tests(WindowBase):
    def setUp(self):
        super().setUp()
        self.w = self.window
        self.w._ensure_page(4)
        import voice_assistant.core.gui_facade as facade
        self.facade = facade

    def _fail_noted(self):
        import contextlib
        import voice_assistant.gui.window_settings_appearance as appearance
        stack = contextlib.ExitStack()
        stack.enter_context(mock.patch.object(
            self.facade, "qsettings_set_noted",
            lambda *a, **k: False))
        stack.enter_context(mock.patch.object(
            appearance, "qsettings_set_noted",
            lambda *a, **k: False))
        return stack

    def test_appearance_writes_name_failure_not_raise(self):
        w = self.w
        with self._fail_noted():
            w._on_font_scale_selected(1.25)
            self.assertIn(
                "session only", w.settings_feedback_label.text())
            w._on_density_selected("compact")
            self.assertIn(
                "density", w.settings_feedback_label.text())
            w._on_density_selected("spacious")
            w._on_font_scale_selected(float("nan"))

    def test_motion_failure_reverts_buttons(self):
        w = self.w
        before = w._motion_level()
        with self._fail_noted():
            w._on_motion_selected(
                "off" if before != "off" else "full")
        self.assertIn(
            "could not be saved", w.settings_feedback_label.text())
        for level, btn in w.motion_buttons.items():
            self.assertEqual(btn.isChecked(), level == before, level)

    def test_checked_shapes_never_write_true(self):
        w = self.w
        seen = []
        import voice_assistant.gui.window_settings_appearance as appearance
        recorder = lambda k, v, settings=None: seen.append((k, v)) or True
        with mock.patch.object(
                self.facade, "qsettings_set_noted", recorder), \
                mock.patch.object(
                    appearance, "qsettings_set_noted", recorder):
            w._on_glass_toggled("false")
            w._on_particles_toggled("false")
            w._settings_toggle_saved(
                "suggestions/enabled", "false",
                w.chk_suggestions_enabled, "suggestions")
        self.assertTrue(seen)
        self.assertTrue(all(v is False for _k, v in seen), seen)

    def test_hud_apply_failure_keeps_preview_open(self):
        w = self.w
        w._hud_preview_before = "Cinematic"
        w._hud_preview_current = "Minimal"
        with self._fail_noted():
            w._on_hud_profile_apply()
        self.assertEqual(w._hud_preview_current, "Minimal")
        self.assertIn(
            "could not be saved", w.settings_feedback_label.text())
        w._hud_preview_before = None
        w._hud_preview_current = None

    def test_city_and_verbosity_failure_named(self):
        w = self.w
        edit = getattr(w, "home_city_edit", None)
        if edit is not None:
            edit.setText("Pune")
            with self._fail_noted():
                w._on_home_city_edit_finished()
            self.assertIn(
                "session only", w.settings_feedback_label.text())
        with mock.patch.object(
                w, "_persist_config_setting", lambda *a: False):
            w._on_verbosity_selected("brief")
        self.assertIn(
            "session only", w.settings_feedback_label.text())

    def test_pulse_failure_reverts_combo(self):
        w = self.w
        combo = getattr(w, "pulse_cadence_combo", None)
        if combo is None or combo.count() < 2:
            self.skipTest("no pulse combo")
        before = combo.currentIndex()
        other = 1 - before if before in (0, 1) else 0
        combo.blockSignals(True)
        combo.setCurrentIndex(other)
        combo.blockSignals(False)
        with self._fail_noted():
            w._on_pulse_cadence_selected(other)
        self.assertEqual(combo.currentIndex(), before)
        self.assertIn(
            "could not be saved", w.settings_feedback_label.text())

    def test_summary_voices_alone_not_brain_ready(self):
        w = self.w
        label = w.settings_summary_label
        with mock.patch.object(w, "_brain_engine", lambda: "local"), \
                mock.patch.object(
                    self.facade, "storage_report",
                    lambda: {"total_bytes": 5000,
                             "models_bytes": 0,
                             "voices_bytes": 5000,
                             "partial_bytes": 0}):
            w._refresh_settings_summary()
        self.assertNotIn("ready", label.text())
        with mock.patch.object(w, "_brain_engine", lambda: "local"), \
                mock.patch.object(
                    self.facade, "storage_report",
                    lambda: {"total_bytes": 5000,
                             "models_bytes": 5000,
                             "voices_bytes": 0,
                             "partial_bytes": 5000}):
            w._refresh_settings_summary()
        self.assertNotIn("ready", label.text())

    def test_card_value_shapes_and_host_bounded(self):
        w = self.w
        from voice_assistant.core.gui_facade import config
        old = config.private_mode
        try:
            config.private_mode = "false"
            self.assertEqual(
                w._settings_card_value("Privacy & security"),
                "Private mode off")
        finally:
            config.private_mode = old
        with mock.patch.object(
                self.facade, "home_assistant_config") as hac:
            hac.load_ha_config.return_value = {
                "host": "evil\u202e" + "x" * 500,
                "allowlist": [], "has_token": False}
            value = w._settings_card_value("Home hub")
        self.assertNotIn("\u202e", value)
        self.assertLess(len(value), 200)

    def test_sounds_store_write_before_live(self):
        w = self.w
        from voice_assistant.gui.window_settings_voice import _SoundsEnabledStore
        store = _SoundsEnabledStore(w)
        before = w.earcons.enabled
        with mock.patch(
                "voice_assistant.gui.window_settings_voice.qsettings_set",
                side_effect=RuntimeError("read only")), mock.patch(
                "voice_assistant.gui.window_settings_voice.qsettings_remove",
                side_effect=RuntimeError("read only")):
            with self.assertRaises(RuntimeError):
                store["sounds_enabled"] = not before
            with self.assertRaises(RuntimeError):
                del store["sounds_enabled"]
        self.assertEqual(w.earcons.enabled, before)


if __name__ == "__main__":
    unittest.main()
