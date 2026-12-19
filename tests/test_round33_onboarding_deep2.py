import json
import os
import pathlib
import sys
import tempfile
import types as _types_mod
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
try:
    import sounddevice  # noqa: F401
except Exception:
    _fake = _types_mod.ModuleType("sounddevice")
    _fake.InputStream = object
    _fake.OutputStream = object
    _fake.default = _types_mod.SimpleNamespace(device=(0, 0))
    _fake.query_devices = lambda kind=None: (
        {"name": "Fake Mic"} if kind == "input" else
        [{"name": "Fake Mic", "max_input_channels": 2}])
    sys.modules["sounddevice"] = _fake
try:
    from PySide6.QtWidgets import QApplication as _QA
    _QT = True
except Exception:
    _QA = None
    _QT = False

_APP = None
_SNAPSHOT = None
OnboardingDialog = None
_QS_TMP = None
_QS_OLD = None
_QKEYS = (
    "onboarded", "setup/brain_choice", "setup/local_pack_wanted",
    "sounds_enabled", "theme", "firstrun/stage/hello",
    "firstrun/stage/signin", "firstrun/stage/voice",
    "firstrun/stage/first_task", "firstrun/pieces_declined",
    "changelog/last_seen_version",
)


def setUpModule():
    global _APP, _SNAPSHOT, _QT, OnboardingDialog, _QS_TMP, _QS_OLD
    _SNAPSHOT = {k: v for k, v in sys.modules.items()
                 if k == "voice_assistant"
                 or k.startswith("voice_assistant.")}
    if not _QT:
        return
    if _QA.instance() is None:
        _APP = _QA(sys.argv)
    from PySide6.QtCore import QSettings as _QS
    from PySide6.QtCore import QStandardPaths as _QSP
    _QS_TMP = tempfile.TemporaryDirectory()
    _QS_OLD = _QSP.writableLocation(
        _QSP.StandardLocation.ConfigLocation)
    _QS.setPath(_QS.Format.IniFormat, _QS.Scope.UserScope,
                _QS_TMP.name)
    pkg = _types_mod.ModuleType("voice_assistant")
    pkg.__path__ = [str(ROOT)]
    core = _types_mod.ModuleType("voice_assistant.core")
    core.__path__ = [str(ROOT / "core")]
    sys.modules["voice_assistant"] = pkg
    sys.modules["voice_assistant.core"] = core
    try:
        from gui.onboarding import OnboardingDialog as _OD
        OnboardingDialog = _OD
    except Exception:
        _QT = False


def tearDownModule():
    global _SNAPSHOT, _QS_TMP, _QS_OLD
    if _QS_TMP is not None:
        from PySide6.QtCore import QSettings as _QS
        _QS.setPath(_QS.Format.IniFormat, _QS.Scope.UserScope,
                    _QS_OLD)
        _QS_TMP.cleanup()
        _QS_TMP = None
    for key in [k for k in sys.modules
                if k == "voice_assistant"
                or k.startswith("voice_assistant.")]:
        del sys.modules[key]
    if _SNAPSHOT is not None:
        sys.modules.update(_SNAPSHOT)
    _SNAPSHOT = None


class _Mixin(unittest.TestCase):
    def setUp(self):
        super().setUp()
        from PySide6.QtCore import QSettings as _QS
        self._qs = _QS("NovaAI", "Nova")
        for k in _QKEYS:
            self._qs.remove(k)
        self._qs.sync()
        from voice_assistant.core.gui_facade import config as _cfg
        self._cfg = _cfg
        self._priors = {k: getattr(_cfg, k, None) for k in (
            "brain_engine", "voice_name", "user_name",
            "tool_profile", "preferred_language", "kokoro_voice")}
        _save = mock.patch(
            "voice_assistant.core.gui_facade.save_env_setting")
        self._save = _save.start()
        self.addCleanup(_save.stop)

    def tearDown(self):
        for k, v in self._priors.items():
            setattr(self._cfg, k, v)
        for k in _QKEYS:
            self._qs.remove(k)
        self._qs.sync()
        super().tearDown()

    def _dialog(self, **kwargs):
        dlg = OnboardingDialog(**kwargs)
        self.addCleanup(dlg.deleteLater)
        return dlg


class FirstOpenTruthinessTests(unittest.TestCase):
    def test_false_shaped_allowed_never_opens_gate(self):
        from voice_assistant.core import firstopen_optin as opt
        for value in ("false", "no", "0", 1, "true"):
            record = opt.build_choice_record(
                allowed=value, chooser="user",
                scope=opt.CONTINUOUS_DISPLAY_SCOPE,
                timestamp="2026-12-19T00:00:00",
                retention_rule="r", deletion_rule="d")
            self.assertFalse(record.allowed, value)
            self.assertFalse(opt.gate_continuous(record)["enabled"],
                             value)

    def test_stored_false_string_stays_off(self):
        from voice_assistant.core import firstopen_surface as surf
        stored = {surf.CHOICE_KEY: json.dumps({
            "allowed": "false", "chooser": "user",
            "scope": "continuous-display", "timestamp": "t",
            "retention_rule": "r", "deletion_rule": "d",
            "form": "f"})}
        self.assertFalse(surf.gate_from_stored(stored)["enabled"])

    def test_apply_choice_false_string_records_no(self):
        from voice_assistant.core import firstopen_surface as surf
        updated = surf.apply_choice({}, "false", "t")
        self.assertFalse(
            surf.gate_from_stored(updated)["enabled"])

    def test_existing_choice_suppresses_prompt(self):
        from voice_assistant.core import firstopen_surface as surf
        updated = surf.apply_choice({}, True, "t")
        stored = {surf.CHOICE_KEY: updated[surf.CHOICE_KEY]}
        self.assertFalse(surf.should_show_prompt(stored))
        self.assertTrue(surf.should_show_prompt({}))


class VoiceDriverShapeTests(unittest.TestCase):
    def _driver(self):
        from voice_assistant.core.setup_voice import VoiceSetupDriver
        said = []
        driver = VoiceSetupDriver(
            speak=said.append, show_stage=lambda stage: None,
            on_finish=lambda states: said.append(dict(states)))
        return driver, said

    def test_non_string_answer_never_raises(self):
        from voice_assistant.core.setup_voice import (
            parse_setup_answer)
        for value in (123, None, ["yes"], {"a": 1}):
            self.assertEqual(parse_setup_answer(value), "unknown")
        driver, _said = self._driver()
        driver.start()
        driver.answer(123)
        self.assertEqual(driver.stage, "interaction")

    def test_brain_words_outside_brain_stage_do_not_complete(self):
        driver, _said = self._driver()
        driver.start()
        driver.answer("yes")
        driver.answer("local only")
        self.assertEqual(driver.stage, "permissions")
        driver.answer("local")
        self.assertEqual(driver.stage, "permissions")
        self.assertEqual(driver.states["permissions"], "open")
        self.assertFalse(driver.mic_allowed)
        driver.answer("both")
        self.assertEqual(driver.states["permissions"], "open")

    def test_polite_forms_parse(self):
        from voice_assistant.core.setup_voice import (
            parse_setup_answer)
        cases = {
            "please skip": "skip", "skip please": "skip",
            "no thanks": "no", "no thank you": "no",
            "yeah sure": "yes", "yes please": "yes",
            "stop": "stop", "cancel": "stop",
            "stop the music": "task:stop the music",
        }
        for utterance, want in cases.items():
            self.assertEqual(parse_setup_answer(utterance), want,
                             utterance)


class FirstrunShapeTests(unittest.TestCase):
    def test_boot_checks_string_inputs_not_counted(self):
        from gui.firstrun_g import run_boot_checks
        cfg = _types_mod.SimpleNamespace(api_key=123,
                                         voice_name=123)
        checks = {c.name: c for c in run_boot_checks(
            settings_get=lambda key: "both", config_obj=cfg,
            audio_inputs="mic")}
        self.assertFalse(checks["MIC"].ok)
        self.assertFalse(checks["LINK"].ok)
        self.assertFalse(checks["VOICE"].ok)

    def test_setup_incomplete_false_string_not_onboarded(self):
        from gui.firstrun_g import setup_incomplete
        self.assertFalse(setup_incomplete({"onboarded": "false"}))
        self.assertTrue(setup_incomplete({"onboarded": True}))

    def test_progress_stages_string_not_characters(self):
        from gui.firstrun_g import FIRST_RUN_STAGES, FirstRunProgress
        progress = FirstRunProgress({}, stages="hello")
        self.assertEqual(progress.stages, FIRST_RUN_STAGES)
        self.assertEqual(progress.resume_stage(), "interaction")

    def test_coach_seen_false_string_still_shows(self):
        from gui.firstrun_g import run_coach_sequence

        class _Overlay:
            def __init__(self, *args, **kwargs):
                pass

            def close(self):
                pass

            def set_back_visible(self, visible):
                pass

            def set_next_label(self, text):
                pass

        window = _types_mod.SimpleNamespace(
            visualizer=object(), input_cmd=object(),
            voice_chip=object())
        state = run_coach_sequence(
            window, lambda key, default=False: "false",
            lambda key, value: None, overlay_cls=_Overlay)
        self.assertEqual(state["outcome"], "running")


@unittest.skipUnless(_QT, "Qt unavailable")
class ResumeLandingTests(_Mixin):
    def test_local_resume_skips_inapplicable_signin(self):
        self._qs.setValue("setup/brain_choice", "local")
        self._qs.setValue("firstrun/stage/hello", "done")
        self._qs.sync()
        dlg = self._dialog()
        self.assertIs(dlg.pages.currentWidget(), dlg._mic_page)
        self.assertIn("Step 3 of 3", dlg._step_label.text())

    def test_resume_continue_skips_done_voice_step(self):
        self._qs.setValue("firstrun/stage/hello", "done")
        self._qs.setValue("firstrun/stage/voice", "done")
        self._qs.sync()
        dlg = self._dialog()
        self.assertIs(dlg.pages.currentWidget(), dlg._signin_page)
        self.assertEqual(dlg.btn_next.text(), "Finish")
        with mock.patch.object(dlg, "_cloud_auth_ready",
                               return_value=True):
            dlg._next()
        from PySide6.QtWidgets import QDialog
        self.assertEqual(dlg.result(), QDialog.Accepted)

    def test_resume_continue_skips_done_signin_step(self):
        self._qs.setValue("firstrun/stage/signin", "done")
        self._qs.sync()
        dlg = self._dialog()
        self.assertIs(dlg.pages.currentWidget(), dlg._hello_page)
        with mock.patch(
                "gui.onboarding_flow.set_preferred_language"):
            dlg._next()
        self.assertIs(dlg.pages.currentWidget(), dlg._mic_page)

    def test_all_done_resume_lands_on_finish(self):
        for step in ("hello", "signin", "voice"):
            self._qs.setValue(f"firstrun/stage/{step}", "done")
        self._qs.sync()
        dlg = self._dialog()
        self.assertIs(dlg.pages.currentWidget(), dlg._mic_page)
        self.assertEqual(dlg.btn_next.text(), "Finish")

    def test_back_then_continue_walks_normally(self):
        self._qs.setValue("firstrun/stage/hello", "done")
        self._qs.setValue("firstrun/stage/signin", "done")
        self._qs.sync()
        dlg = self._dialog()
        self.assertIs(dlg.pages.currentWidget(), dlg._mic_page)
        dlg._back()
        self.assertIs(dlg.pages.currentWidget(), dlg._signin_page)
        with mock.patch.object(dlg, "_cloud_auth_ready",
                               return_value=True):
            dlg._next()
        self.assertIs(dlg.pages.currentWidget(), dlg._mic_page)


@unittest.skipUnless(_QT, "Qt unavailable")
class SigninSkipTests(_Mixin):
    def test_skip_while_signed_in_records_no_declines(self):
        dlg = self._dialog()
        declines = []
        with mock.patch.object(dlg, "_cloud_auth_ready",
                               return_value=True), \
                mock.patch(
                    "voice_assistant.core.gui_facade."
                    "setup_pieces.record_declines",
                    side_effect=lambda pieces: declines.append(
                        set(pieces))):
            dlg.pages.setCurrentWidget(dlg._signin_page)
            dlg._advance_without_signin()
        self.assertEqual(declines, [])
        self.assertIs(dlg.pages.currentWidget(), dlg._mic_page)


@unittest.skipUnless(_QT, "Qt unavailable")
class AskAndLabelTests(_Mixin):
    def test_unknown_ask_answer_grants_nothing(self):
        dlg = self._dialog()
        page = dlg._page_ask("camera")
        self.addCleanup(page.deleteLater)
        with mock.patch(
                "gui.pf_permissions.apply_permission_changes") as apply:
            result = dlg._on_ask_answer(page, "camera", "banana")
        self.assertEqual(result, "failed")
        apply.assert_not_called()
        self.assertFalse(page._yes_button.isHidden())

    def test_untrusted_text_labels_are_plain(self):
        from PySide6.QtCore import Qt
        dlg = self._dialog()
        for name in ("ob_signin_status", "ob_signin_test_label",
                     "_mic_note", "_mic_status", "_hearback_status",
                     "_mic_off_note", "_voice_sample_status",
                     "_spoken_test_status", "_download_status"):
            label = getattr(dlg, name)
            self.assertEqual(label.textFormat(),
                             Qt.TextFormat.PlainText, name)
        page = dlg._page_ask("files")
        self.addCleanup(page.deleteLater)
        self.assertEqual(page._confirm_label.textFormat(),
                         Qt.TextFormat.PlainText)

    def test_mic_meter_nan_inf_bool_read_zero(self):
        from gui.onboarding_widgets import _MicSegments
        meter = _MicSegments()
        self.addCleanup(meter.deleteLater)
        for value in (float("nan"), float("inf"), True, "loud"):
            meter.set_level(value)
            self.assertEqual(meter.level(), 0.0, value)
        meter.set_level(0.5)
        self.assertEqual(meter.level(), 0.5)


@unittest.skipUnless(_QT, "Qt unavailable")
class PersistHonestyTests(_Mixin):
    def test_name_newlines_and_length_sanitised(self):
        dlg = self._dialog()
        dlg._pending_name = "Evil\nBRAIN_ENGINE=local " + "x" * 200
        dlg._persist_name_choice()
        self.assertNotIn("\n", self._cfg.user_name)
        self.assertLessEqual(len(self._cfg.user_name), 60)
        saved = [call.args for call in self._save.call_args_list
                 if call.args and call.args[0] == "USER_NAME"]
        self.assertTrue(saved)
        self.assertNotIn("\n", saved[-1][1])

    def test_brain_choice_write_failure_named(self):
        dlg = self._dialog()
        with mock.patch("gui.onboarding_flow.qsettings_set_noted",
                        return_value=False):
            dlg._persist_brain_choice(finishing=True)
        self.assertIn("brain choice", dlg._persist_failures)
        self.assertIn("brain choice",
                      dlg.persist_failure_message())

    def test_theme_and_sound_write_failures_named(self):
        dlg = self._dialog()
        with mock.patch("gui.onboarding_flow.qsettings_set_noted",
                        return_value=False):
            dlg._persist_theme_choice()
            dlg._sound_checkbox = _types_mod.SimpleNamespace(
                isChecked=lambda: True)
            dlg._persist_sound_choice()
        self.assertIn("theme", dlg._persist_failures)
        self.assertIn("sound choice", dlg._persist_failures)


@unittest.skipUnless(_QT, "Qt unavailable")
class FirstOpenDialogTests(_Mixin):
    def test_no_keeps_default_and_initial_focus(self):
        from gui.firstopen_prompt import FirstOpenPromptDialog
        dlg = FirstOpenPromptDialog()
        self.addCleanup(dlg.deleteLater)
        self.assertTrue(dlg.btn_no.isDefault())
        self.assertFalse(dlg.btn_yes.isDefault())
        self.assertIs(dlg._initial_focus, dlg.btn_no)
        self.assertFalse(dlg.choice_yes)


if __name__ == "__main__":
    unittest.main()
