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

    def _wanted(self):
        self._qs.sync()
        return self._qs.value("setup/local_pack_wanted")


@unittest.skipUnless(_QT, "Qt unavailable")
class SkipCloseConsentTests(_Mixin):
    def test_skip_on_hello_does_not_want_pack(self):
        dlg = self._dialog()
        dlg.btn_skip.click()
        _QA.processEvents()
        self.assertIn(self._wanted(), (None, False, "false"))

    def test_close_on_hello_does_not_want_pack(self):
        dlg = self._dialog()
        dlg.close()
        _QA.processEvents()
        self.assertIn(self._wanted(), (None, False, "false"))

    def test_skip_after_continue_keeps_pack_wanted(self):
        dlg = self._dialog()
        with mock.patch.object(dlg, "_maybe_start_downloads",
                               wraps=dlg._maybe_start_downloads), \
                mock.patch(
                    "voice_assistant.core.gui_facade.downloads") as dl:
            dlg._next()
            self.assertIs(dlg.pages.currentWidget(),
                          dlg._signin_page)
        dlg.btn_skip.click()
        _QA.processEvents()
        self.assertIn(self._wanted(), (True, "true"))

    def test_stored_brain_choice_honoured_on_rerun(self):
        self._qs.setValue("setup/brain_choice", "local")
        self._qs.sync()
        dlg = self._dialog()
        self.assertEqual(dlg.brain_choice, "local")
        dlg.btn_skip.click()
        _QA.processEvents()
        self._qs.sync()
        self.assertEqual(
            self._qs.value("setup/brain_choice"), "local")

    def test_invalid_stored_brain_choice_defaults_both(self):
        self._qs.setValue("setup/brain_choice", "banana")
        self._qs.sync()
        dlg = self._dialog()
        self.assertEqual(dlg.brain_choice, "both")


@unittest.skipUnless(_QT, "Qt unavailable")
class StagedPickTests(_Mixin):
    def test_hello_continue_saves_name_for_resume(self):
        dlg = self._dialog()
        dlg._name_edit.setText("Aayur")
        with mock.patch(
                "voice_assistant.core.gui_facade.downloads"):
            dlg._next()
        calls = [c.args for c in self._save.call_args_list]
        self.assertIn(("USER_NAME", "Aayur"), calls)
        dlg.close()
        _QA.processEvents()

    def test_clearing_stored_name_deletes_it(self):
        self._cfg.user_name = "Aayur"
        dlg = self._dialog()
        self.assertEqual(dlg._name_edit.text(), "Aayur")
        dlg._name_edit.setText("")
        dlg.pages.setCurrentWidget(dlg._mic_page)
        dlg._sync_nav()
        with mock.patch(
                "gui.onboarding_flow.set_preferred_language"):
            dlg._next()
        calls = [c.args for c in self._save.call_args_list]
        self.assertIn(("USER_NAME", ""), calls)
        self.assertEqual(self._cfg.user_name, "")

    def test_skip_restores_session_language(self):
        self._cfg.preferred_language = "en-gb"
        dlg = self._dialog()
        for rb in dlg.ob_language_buttons:
            if rb.property("language_code") != "en-gb":
                rb.setChecked(True)
                picked = rb.property("language_code")
                break
        self.assertEqual(self._cfg.preferred_language, picked)
        dlg.btn_skip.click()
        _QA.processEvents()
        self.assertEqual(self._cfg.preferred_language, "en-gb")

    def test_close_restores_session_language(self):
        self._cfg.preferred_language = "en-gb"
        dlg = self._dialog()
        for rb in dlg.ob_language_buttons:
            if rb.property("language_code") != "en-gb":
                rb.setChecked(True)
                break
        dlg.close()
        _QA.processEvents()
        self.assertEqual(self._cfg.preferred_language, "en-gb")


class VoiceResumeTests(unittest.TestCase):
    def test_step_keyed_states_resume(self):
        from core.setup_voice import VoiceSetupDriver
        spoken = []
        shown = []
        driver = VoiceSetupDriver(
            speak=spoken.append, show_stage=shown.append,
            on_finish=lambda states: None)
        driver.start({"hello": "done", "signin": "skipped",
                      "voice": "open", "first_task": "open"})
        self.assertEqual(driver.stage, "permissions")
        self.assertEqual(shown, ["permissions"])

    def test_first_launch_false_when_partially_done(self):
        from core.setup_voice import first_launch_voice_setup
        self.assertFalse(first_launch_voice_setup(
            {"hello": "done", "signin": "open",
             "voice": "open", "first_task": "open"}))
        self.assertTrue(first_launch_voice_setup(
            {"hello": "open", "signin": "open",
             "voice": "open", "first_task": "open"}))

    def test_garbage_state_values_read_open(self):
        from core.setup_voice import VoiceSetupDriver
        driver = VoiceSetupDriver(
            speak=lambda t: None, show_stage=lambda s: None,
            on_finish=lambda states: None)
        driver.start({"interaction": "banana", "brain": True})
        self.assertEqual(driver.stage, "interaction")

    def test_brain_answer_recorded(self):
        from core.setup_voice import VoiceSetupDriver
        driver = VoiceSetupDriver(
            speak=lambda t: None, show_stage=lambda s: None,
            on_finish=lambda states: None)
        driver.start()
        driver.answer("yes")
        driver.answer("local only")
        self.assertEqual(driver.brain_choice, "local")
        self.assertEqual(driver.stage, "permissions")


class ShapeTests(unittest.TestCase):
    def test_configured_rejects_invalid_brain_choice(self):
        from gui.firstrun_g import configured_without_onboarded_flag
        store = {"setup/brain_choice": "banana",
                 "firstrun/stage/hello": "done",
                 "firstrun/stage/signin": "skipped",
                 "firstrun/stage/voice": "done"}
        self.assertFalse(configured_without_onboarded_flag(store))
        store["setup/brain_choice"] = "both"
        self.assertTrue(configured_without_onboarded_flag(store))

    def test_setup_incomplete_invalid_choice(self):
        from gui.firstrun_g import setup_incomplete
        self.assertTrue(setup_incomplete(
            {"onboarded": True, "setup/brain_choice": "banana"}))
        self.assertFalse(setup_incomplete(
            {"onboarded": True, "setup/brain_choice": "local"}))

    def test_first_task_verified_must_be_true(self):
        from gui.firstrun_g import record_first_task_done
        store = {}
        self.assertFalse(
            record_first_task_done(store, verified="false"))
        self.assertEqual(store, {})
        self.assertTrue(
            record_first_task_done(store, verified=True))

    def test_setup_card_state_never_raises_on_shapes(self):
        from core.setup_pieces import setup_card_state
        out = setup_card_state(onboarded=True, signals=["google"],
                               declines=None, snoozed_until=123)
        self.assertTrue(out["visible"])
        self.assertEqual(len(out["unfinished"]), 5)
        out = setup_card_state(onboarded=True, signals=None,
                               declines="google",
                               snoozed_until=None)
        self.assertIn("visible", out)

    def test_snooze_shapes(self):
        from core.setup_pieces import is_snoozed, snooze_until
        self.assertFalse(is_snoozed(12345))
        self.assertTrue(snooze_until(days=float("inf")))
        self.assertTrue(snooze_until(days="x"))


class AutoProvisionConsentTests(unittest.TestCase):
    def test_auto_provision_does_not_record_consent(self):
        from gui.window_brain_local import BrainLocalMixin

        class Fake(BrainLocalMixin):
            def __init__(self):
                self.calls = []

            def _local_pack_wanted(self):
                return True

            def _setup_local_brain(self, record_consent=True):
                self.calls.append(record_consent)

        fake = Fake()
        assets = _types_mod.SimpleNamespace(
            brain_ready=lambda: False, voice_ready=lambda: False,
            whisper_ready=lambda: False,
            downloads=_types_mod.SimpleNamespace(
                is_running=lambda: False),
            pack_progress=lambda: {"state": "idle"},
            auto_start_allowed=lambda: True)
        facade = _types_mod.ModuleType("facade")
        facade.local_assets = assets
        facade.power_policy = _types_mod.SimpleNamespace(
            detect_metered=lambda: False)
        with mock.patch.dict(sys.modules, {
                "voice_assistant.core.gui_facade": facade}):
            fake._maybe_auto_provision()
        self.assertEqual(fake.calls, [False])


if __name__ == "__main__":
    unittest.main()
