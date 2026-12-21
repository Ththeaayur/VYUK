import os
import pathlib
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    import PySide6
    from tests.test_chat_ui import WindowBase
    _QT = True
except Exception:
    _QT = False
    WindowBase = object

BIDI = "\u202e"
ZW = "\u200b"


class PureSettingsTextTests(unittest.TestCase):
    def test_help_lines_and_about_count_are_bounded(self):
        import types
        if "voice_assistant" not in sys.modules:
            pkg = types.ModuleType("voice_assistant")
            pkg.__path__ = [str(ROOT)]
            sys.modules["voice_assistant"] = pkg
            core_pkg = types.ModuleType("voice_assistant.core")
            core_pkg.__path__ = [str(ROOT / "core")]
            sys.modules["voice_assistant.core"] = core_pkg
        from gui.window_settings_advcards import (
            _about_hint_text, _help_details_lines)
        lines = _help_details_lines(
            "1" + BIDI + "x" * 500,
            "PASS" + BIDI + "y" * 500 + "\nFAIL two",
            {"total": -3, "newest": ["did" + BIDI + "z" * 500,
                                     123, None]})
        joined = "\n".join(lines)
        self.assertNotIn(BIDI, joined)
        self.assertTrue(all(len(line) <= 220 for line in lines), lines)
        self.assertNotIn("-3 entries", joined)
        self.assertIn("has 934 skills", _about_hint_text(934, "local"))
        for junk in (-1, True, "934", 10 ** 30):
            self.assertNotIn("skills", _about_hint_text(junk, "local"))
        self.assertIn("cloud", _about_hint_text(None, ["local"]))


@unittest.skipUnless(_QT, "Qt unavailable")
class SettingsGuiDeep5Tests(WindowBase):
    def setUp(self):
        super().setUp()
        self.w = self.window
        self.w._ensure_page(4)
        import voice_assistant.core.gui_facade as facade
        self.facade = facade

    def test_toggle_string_false_never_grants(self):
        w = self.w
        calls = []
        bridge = SimpleNamespace(
            enable_voice_bridge=lambda: calls.append("bridge-on"),
            disable_voice_bridge=lambda: calls.append("bridge-off"),
            set_text_brain=lambda _v: None,
            is_voice_bridge_enabled=lambda: False,
            get_text_brain=lambda: None)
        life = SimpleNamespace(
            record_autostart_consent=lambda v: calls.append(
                ("consent", v)),
            set_autostart=lambda v: calls.append(("autostart", v))
            or SimpleNamespace(applied=True, message="done"))
        fos = SimpleNamespace(
            PROMPT_SEEN_KEY="seen", CHOICE_KEY="choice",
            apply_choice=lambda stored, enabled, _now: {
                "seen": True, "choice": str(enabled)})
        import voice_assistant.gui.window_settings_voice as voice_mod
        with mock.patch.object(self.facade, "voice_text_bridge",
                               bridge, create=True), \
                mock.patch.object(self.facade, "lifecycle", life,
                                  create=True), \
                mock.patch.object(self.facade, "firstopen_surface",
                                  fos, create=True), \
                mock.patch.object(voice_mod, "qsettings_get",
                                  lambda *a, **k: ""), \
                mock.patch.object(voice_mod, "qsettings_set_noted",
                                  lambda *a, **k: True):
            w._on_voice_bridge_toggled("false")
            w._on_autostart_toggled("false")
            w._on_continuous_display_toggled("false")
        self.assertIn("bridge-off", calls)
        self.assertNotIn("bridge-on", calls)
        self.assertIn(("autostart", False), calls)
        self.assertNotIn(("consent", True), calls)
        self.assertIn("Continuous display off",
                      w.settings_feedback_label.text())
        persisted = []
        w._persist_config_setting = lambda k, v: persisted.append(
            (k, v)) or True
        w._on_feedback_reporting_toggled("false")
        w._on_private_mode_toggled("false")
        w._on_calendar_quiet_toggled("false")
        self.assertEqual(
            [v for _k, v in persisted], ["false", "false", "false"])
        import voice_assistant.gui.window_settings_advcards as adv
        import voice_assistant.gui.window_settings_groups as groups
        self.assertFalse(adv.config.feedback_reporting_enabled
                         if hasattr(adv, "config") else
                         self.facade.config.feedback_reporting_enabled)
        self.assertFalse(groups.config.private_mode)
        self.assertFalse(voice_mod.config.calendar_quiet_enabled)
        seen = []
        with mock.patch.object(
                voice_mod, "qsettings_set_noted",
                lambda k, v, settings=None: seen.append((k, v)) or True):
            w._on_briefing_preset_toggled("false")
        self.assertEqual(seen, [("voice/briefing_preset", False)])

    def test_feedback_approval_gate_exact_and_preview_bound(self):
        w = self.w
        report = {"kind": "crash", "generated_at": "t1",
                  "turn_hash": "abc"}
        w._feedback_pending_reports = [report]
        w.lst_feedback_pending.clear()
        w.lst_feedback_pending.addItem("one")
        w.lst_feedback_pending.setCurrentRow(0)
        w._feedback_session_approved = set()
        fr = SimpleNamespace(
            report_is_approved=lambda _r: "false",
            report_preview_text=lambda _r: 1 / 0)
        with mock.patch.object(self.facade, "feedback_report", fr,
                               create=True):
            self.assertFalse(w._feedback_report_ready(report))
            w._on_feedback_pending_selected(0)
        self.assertFalse(w.btn_feedback_email.isEnabled())
        self.assertFalse(w.btn_feedback_export.isEnabled())
        fr2 = SimpleNamespace(
            report_is_approved=lambda _r: True,
            approve_pending_report=lambda *a, **k: False,
            report_key=lambda _r: ("crash", "t1", "abc"),
            delete_pending_report=lambda *a, **k: "false",
            export_report=lambda *a, **k: False)
        with mock.patch.object(self.facade, "feedback_report", fr2,
                               create=True):
            w._on_feedback_approve()
            self.assertIn("Approval failed",
                          w._feedback_action_status.text())
            w._on_feedback_delete()
            self.assertIn("Delete failed",
                          w._feedback_action_status.text())
            with mock.patch(
                    "voice_assistant.gui.design_system.dialogs."
                    "HudDialog.pick_file", return_value="/tmp/x.txt"):
                w._on_feedback_export()
            self.assertIn("Export failed",
                          w._feedback_action_status.text())
        fr3 = SimpleNamespace(
            pending_reports=lambda: 1 / 0,
            pending_report_title=lambda _r: "x")
        with mock.patch.object(self.facade, "feedback_report", fr3,
                               create=True):
            w._refresh_feedback_pending()
        self.assertIn("could not be read",
                      w._feedback_pending_label.text())

    def test_ha_staged_save_remove_truth(self):
        w = self.w
        w._ha_staged = {
            "light.kitchen": {"allow": "false", "room": "Kitchen",
                              "assist": "false"},
            "lock.door": {"allow": True, "room": "Hall",
                          "assist": True}}
        self.assertEqual(w._ha_staged_allowlist(),
                         {"lock.door": "Hall"})
        self.assertEqual(w._ha_staged_exposed(), {"lock.door"})
        hac = SimpleNamespace(
            save_ha_host=lambda _h: "false",
            clear_ha_token_file=lambda: False,
            save_ha_allowlist=lambda *a: True,
            load_ha_config=lambda: {
                "host": "http://hub", "has_token": True,
                "configured": True, "allowlist": {},
                "assist_exposed": set()})
        w._ha_config_mod = hac
        w._ha_remove_hub()
        self.assertIn("could not", w._ha_status.text())
        self.assertNotEqual(w._ha_status.text(), "Hub removed.")
        hac.load_ha_config = lambda: 1 / 0
        w._ha_host_edit.setText("http://typed")
        w._ha_token_edit.setText("typed-token")
        w._ha_refresh_card()
        self.assertIn("could not be read", w._ha_status.text())
        self.assertEqual(w._ha_host_edit.text(), "http://typed")
        self.assertEqual(w._ha_token_edit.text(), "typed-token")

    def test_allowlist_proof_passphrase_read_failures_named(self):
        w = self.w
        gate = SimpleNamespace(
            list_allowlisted=lambda: 1 / 0,
            list_paused_allowlisted=lambda: set())
        import voice_assistant.gui.window_settings_privacy as priv
        with mock.patch.object(priv, "confirm_gate", gate):
            w._refresh_allowlist()
        self.assertIn("could not be read",
                      w.allowlist_status_label.text())
        gate2 = SimpleNamespace(
            list_allowlisted=lambda: ["click", 123, "type" + BIDI],
            list_paused_allowlisted=lambda: "click")
        with mock.patch.object(priv, "confirm_gate", gate2):
            w._refresh_allowlist()
        texts = [w.allowlist_list.item(i).text()
                 for i in range(w.allowlist_list.count())]
        self.assertEqual(texts, ["click"])
        backup = SimpleNamespace(
            has_backup_passphrase=lambda _d: "false")
        with mock.patch.object(self.facade, "backup", backup,
                               create=True):
            w._refresh_backup_passphrase_status()
        self.assertIn("No backup passphrase",
                      w.backup_passphrase_label.text())
        backup.set_backup_passphrase = lambda *a: 1 / 0
        with mock.patch.object(self.facade, "backup", backup,
                               create=True):
            w._clear_backup_passphrase()
        self.assertIn("could not", w.backup_passphrase_label.text())

    def test_search_echo_bounded_and_junk_safe(self):
        w = self.w
        w._on_settings_search(123)
        w._render_settings_search_results(
            "theme" + BIDI + "x" * 500,
            ["Appearance", "Appearance", 123, None])
        desc = w._settings_section_desc.text()
        self.assertNotIn(BIDI, desc)
        self.assertLessEqual(len(desc), 220)
        self.assertIn("1 setting matches",
                      w._settings_search_count.text())
        w._note_settings_feedback("note" + BIDI + "y" * 500)
        self.assertNotIn(BIDI, w.settings_feedback_label.text())
        self.assertLessEqual(
            len(w.settings_feedback_label.text()), 320)
        w.show_settings_card(["Appearance"], section=["x"])

    def test_card_values_summary_truth_bounded(self):
        w = self.w
        w.home_city_edit.setText("City" + BIDI + "x" * 500)
        value = w._settings_card_value("Your world")
        self.assertNotIn(BIDI, value)
        self.assertLessEqual(len(value), 140)
        self.facade.config.api_key = "   "
        self.facade.config.groq_api_key = ZW
        w._refresh_settings_summary()
        self.assertNotIn("key saved", w.settings_summary_label.text())
        w._brain_fallback_active = "false"
        with mock.patch.object(
                self.facade, "_stored_env_file_value",
                lambda _k: "gemini", create=True):
            w._refresh_brain_truth()
        self.assertNotIn("cloud connection failed",
                         w.brain_truth_lbl.text())
        with mock.patch.object(
                self.facade, "_stored_env_file_value",
                lambda _k: 1 / 0, create=True):
            w._refresh_brain_truth()
        self.assertIn("could not be read", w.brain_truth_lbl.text())
        w._refresh_provider_truth(w.cloud_provider_truth_lbl,
                                  lambda _k: ["groq"])
        self.assertIn("could not be read",
                      w.cloud_provider_truth_lbl.text())

    def test_volume_and_refresh_slider_bounds(self):
        w = self.w
        seen = []
        import voice_assistant.gui.window_settings_voice as voice_mod
        with mock.patch.object(
                voice_mod, "qsettings_set_noted",
                lambda k, v, settings=None: seen.append(v) or True):
            w._on_volume_changed("50")
            w._on_volume_changed(float("nan"))
            w._on_volume_changed(500)
            w._on_volume_changed(-5)
        self.assertEqual(seen, [1.0, 0.0])
        self.assertEqual(w.lbl_volume.text(), "0%")
        import voice_assistant.gui.window_settings_privacy as priv

        def fake_get(key, settings=None):
            if key == "sounds_volume":
                return float("nan")
            if key == "voice/briefing_speed":
                return 10 ** 30
            raise KeyError(key)
        with mock.patch.object(priv, "qsettings_get", fake_get):
            w._refresh_settings_on_open()
        self.assertFalse(w.slider_volume.signalsBlocked())
        self.assertLessEqual(
            int(w.lbl_volume.text().rstrip("%")), 100)

    def test_appearance_writes_bounded(self):
        w = self.w
        seen = []
        import voice_assistant.gui.window_settings_appearance as app
        with mock.patch.object(
                app, "qsettings_set_noted",
                lambda k, v, settings=None: seen.append((k, v)) or True), \
                mock.patch.object(w, "_apply_appearance", lambda: None), \
                mock.patch.object(w, "_apply_theme_to_orb", lambda: None):
            w._on_font_scale_selected(10 ** 30)
            w._on_font_scale_selected(-2)
            w._on_font_scale_selected(True)
            w._on_theme_selected("Nope" + BIDI)
            w._on_density_selected("spacious")
        scales = [v for k, v in seen
                  if k == "appearance/font_scale"]
        self.assertTrue(all(0.5 <= v <= 3.0 for v in scales), seen)
        themes = [v for k, v in seen if k == "theme"]
        self.assertTrue(themes and all(BIDI not in str(v)
                                       for v in themes), seen)
        w.home_city_edit.setText("City\nINJECTED=1" + "x" * 500)
        persisted = []
        w._persist_config_setting = lambda k, v: persisted.append(
            (k, v)) or True
        with mock.patch.object(
                app, "qsettings_set_noted",
                lambda k, v, settings=None: True):
            w._on_home_city_edit_finished()
        self.assertTrue(persisted)
        self.assertNotIn("\n", persisted[0][1])
        self.assertLessEqual(len(persisted[0][1]), 120)
        w.home_city_edit.setText("   ")
        w._on_home_city_edit_finished()
        self.assertIn("city", w.settings_feedback_label.text().lower())

    def test_export_import_models_truth(self):
        w = self.w
        backup = SimpleNamespace(
            get_backup_passphrase=lambda _d: "pw",
            export_my_data=lambda *a, **k: {"settings_keys": -1},
            import_my_data=lambda *a, **k: {
                "sentence": "done" + BIDI + "x" * 500})
        with mock.patch.object(self.facade, "backup", backup,
                               create=True), mock.patch(
                "voice_assistant.gui.design_system.dialogs."
                "HudDialog.pick_file", return_value="/tmp/b.vyukbak"):
            w._w10_export_data()
            self.assertIn("Exported", w._w10_port_status.text())
            self.assertNotIn("-1", w._w10_port_status.text())
            w._w10_import_data()
            self.assertNotIn(BIDI, w._w10_port_status.text())
            self.assertLessEqual(len(w._w10_port_status.text()), 320)
        mm = SimpleNamespace(
            discover_models=lambda _d: {"models": [
                {"id": "a" + BIDI, "size_bytes": -5},
                {"id": "a" + BIDI, "size_bytes": 10},
                {"id": "b", "size_bytes": "junk"}]},
            remove_model=lambda *a: False)
        with mock.patch.object(self.facade, "model_manager", mm,
                               create=True):
            w._w10_refresh_models()
            label = w._w10_models_label.text()
            self.assertNotIn(BIDI, label)
            self.assertNotIn("-5", label)
            w._w10_model_combo.setCurrentIndex(0)
            with mock.patch(
                    "voice_assistant.gui.design_system.dialogs."
                    "HudDialog.confirm", return_value=True):
                w._w10_remove_model()
            self.assertIn("could not", w._w10_models_label.text())


if __name__ == "__main__":
    unittest.main()
