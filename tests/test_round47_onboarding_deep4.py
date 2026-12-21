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
    "sounds_enabled", "theme", "home/city",
    "firstrun/stage/hello", "firstrun/stage/signin",
    "firstrun/stage/voice", "firstrun/stage/first_task",
    "firstrun/pieces_declined", "changelog/last_seen_version",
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
    gui = _types_mod.ModuleType("voice_assistant.gui")
    gui.__path__ = [str(ROOT / "gui")]
    sys.modules["voice_assistant"] = pkg
    sys.modules["voice_assistant.core"] = core
    sys.modules["voice_assistant.gui"] = gui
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
        if not _QT:
            self.skipTest("Qt unavailable")
        from PySide6.QtCore import QSettings as _QS
        self._qs = _QS("NovaAI", "Nova")
        for k in _QKEYS:
            self._qs.remove(k)
        self._qs.sync()
        from voice_assistant.core.gui_facade import config as _cfg
        self._cfg = _cfg
        self._priors = {k: getattr(_cfg, k, None) for k in (
            "brain_engine", "voice_name", "user_name",
            "tool_profile", "preferred_language", "kokoro_voice",
            "home_city")}
        _save = mock.patch(
            "voice_assistant.core.gui_facade.save_env_setting")
        self._save = _save.start()
        self.addCleanup(_save.stop)

    def tearDown(self):
        if _QT:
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


def _driver():
    from voice_assistant.core.setup_voice import VoiceSetupDriver
    said, shown, finished = [], [], []
    driver = VoiceSetupDriver(
        speak=said.append, show_stage=shown.append,
        on_finish=finished.append, on_cloud=lambda: None)
    return driver, said, shown, finished


class ResumeAdvanceTests(unittest.TestCase):
    def test_done_ahead_not_reasked_or_overwritten(self):
        driver, _said, shown, finished = _driver()
        driver.start({"interaction": "done", "brain": "open",
                      "permissions": "done",
                      "first_mission": "open"})
        self.assertEqual(driver.stage, "brain")
        driver.answer("local")
        self.assertEqual(driver.stage, "first_mission")
        self.assertEqual(driver.states["permissions"], "done")
        driver.answer("what can i say")
        self.assertIsNone(driver.stage)
        self.assertEqual(finished[0]["permissions"], "done")
        self.assertNotIn("permissions", shown)

    def test_skipped_ahead_not_reasked(self):
        driver, _said, _shown, _fin = _driver()
        driver.start({"hello": "open", "signin": "skipped",
                      "voice": "open", "first_task": "open"})
        driver.answer("yes")
        self.assertEqual(driver.stage, "permissions")


class FirstMissionTests(unittest.TestCase):
    def test_filler_reasks_and_task_is_recorded(self):
        driver, _said, _shown, finished = _driver()
        driver.start()
        for answer in ("yes", "local", "yes"):
            driver.answer(answer)
        for filler in ("um", "help", "hello", "never mind"):
            driver.answer(filler)
            self.assertEqual(driver.stage, "first_mission", filler)
        driver.answer("what is on my calendar today")
        self.assertIsNone(driver.stage)
        self.assertEqual(driver.first_task,
                         "what is on my calendar today")
        self.assertEqual(
            finished[0]["first_mission"], "done")


class PermissionWordingTests(unittest.TestCase):
    def test_voice_yes_names_always_and_way_back(self):
        from voice_assistant.core.setup_voice import SPOKEN_FORMS
        form = SPOKEN_FORMS["permissions"]
        self.assertIn("always allow", form["question"])
        self.assertIn("Settings", form["question"])
        self.assertIn("always allow", form["help"])


class CloudWaitEscapeTests(unittest.TestCase):
    def test_local_and_no_escape_the_wait(self):
        driver, _said, _shown, _fin = _driver()
        driver.start()
        driver.answer("yes")
        driver.answer("cloud")
        driver.answer("local")
        self.assertEqual(driver.stage, "permissions")
        self.assertEqual(driver.brain_choice, "local")
        self.assertEqual(driver.states["brain"], "done")
        driver2, _s, _sh, _f = _driver()
        driver2.start()
        driver2.answer("yes")
        driver2.answer("cloud")
        driver2.answer("no")
        self.assertEqual(driver2.stage, "permissions")
        self.assertEqual(driver2.states["brain"], "skipped")
        self.assertEqual(driver2.brain_choice, "both")


class ParseVariantTests(unittest.TestCase):
    def test_variants_and_negations(self):
        from voice_assistant.core.setup_voice import (
            parse_setup_answer)
        cases = {
            "skip it": "skip", "skip this": "skip",
            "allow": "yes", "allow microphone": "yes",
            "cloud brain": "cloud", "google cloud": "cloud",
            "on this pc": "local", "offline": "local",
            "local only thanks": "local",
            "done thanks": "done", "cancel that": "stop",
            "don't skip": "unknown", "not yes": "unknown",
            "never mind": "unknown", "not now": "no",
        }
        for text, want in cases.items():
            self.assertEqual(parse_setup_answer(text), want, text)


class ProgressShapeTests(unittest.TestCase):
    def test_stored_shapes_and_skip_never_overwrites_done(self):
        from gui.firstrun_g import (
            FirstRunProgress, configured_without_onboarded_flag)
        store = {"firstrun/stage/hello": " Done ",
                 "firstrun/stage/signin": "SKIPPED",
                 "firstrun/stage/voice": "done"}
        progress = FirstRunProgress(
            store, ("hello", "signin", "voice"))
        self.assertEqual(progress.summary(),
                         {"hello": "done", "signin": "skipped",
                          "voice": "done"})
        self.assertTrue(progress.is_complete())
        progress.skip_stage("voice")
        self.assertEqual(progress.state("voice"), "done")
        store["setup/brain_choice"] = "local"
        self.assertTrue(
            configured_without_onboarded_flag(store))


class FirstOpenStrictTests(unittest.TestCase):
    def test_duplicate_extra_and_undated_refuse(self):
        from voice_assistant.core import firstopen_surface as surf
        record = surf.choice_record_dict(True, "2026-01-01")
        self.assertTrue(surf.gate_from_stored(
            {surf.CHOICE_KEY: json.dumps(record)})["enabled"])
        duplicate = (
            '{"allowed": false, "allowed": true, '
            '"chooser": "user", "scope": "continuous-display", '
            '"timestamp": "t", "retention_rule": "r", '
            '"deletion_rule": "d", "form": "f"}')
        self.assertFalse(surf.gate_from_stored(
            {surf.CHOICE_KEY: duplicate})["enabled"])
        extra = dict(record, evil=1)
        self.assertFalse(surf.gate_from_stored(
            {surf.CHOICE_KEY: extra})["enabled"])
        undated = dict(record, timestamp="  ")
        self.assertFalse(surf.gate_from_stored(
            {surf.CHOICE_KEY: undated})["enabled"])


class DialogPersistShapeTests(_Mixin):
    def test_invalid_choice_and_false_shapes(self):
        dlg = self._dialog(choice_only=True)
        dlg.brain_choice = "banana"
        dlg._persist_brain_choice(finishing=True)
        self.assertIsNone(self._qs.value("setup/brain_choice"))
        dlg.brain_choice = "local"
        dlg._download_consent = "false"
        dlg._persist_brain_choice(finishing="false")
        self.assertEqual(
            self._qs.value("setup/brain_choice"), "local")
        self.assertIn(self._qs.value("setup/local_pack_wanted"),
                      (False, "false"))
        import gui.onboarding_flow as flow
        with mock.patch.object(
                flow.gemini_oauth, "is_signed_in",
                return_value="false"):
            self.assertFalse(dlg._cloud_auth_ready())
        dlg._cancel_pending_signin = lambda: "false"
        dlg._signin_skip_armed = False
        with mock.patch.object(dlg, "_next"), mock.patch.object(
                dlg, "_cloud_auth_ready", return_value=False):
            dlg._advance_without_signin()
        self.assertNotIn("you are signed in",
                         dlg.ob_signin_status.text())

    def test_name_and_city_cleaned_and_capped(self):
        dlg = self._dialog(choice_only=True)
        dlg._pending_name = "  Aayur\u202e\n" + "x" * 100
        dlg._persist_name_choice()
        saved = self._save.call_args[0][1]
        self.assertNotIn("\u202e", saved)
        self.assertLessEqual(len(saved), 60)
        dlg._pending_home_city = "Evil\u202eCity\n" + "y" * 500
        dlg._persist_home_city_choice()
        city = self._save.call_args[0][1]
        self.assertNotIn("\u202e", city)
        self.assertNotIn("\n", city)
        self.assertLessEqual(len(city), 120)


class ResumeLandingTests(_Mixin):
    def test_local_resume_does_not_mark_signin_done(self):
        self._qs.setValue("setup/brain_choice", "local")
        self._qs.setValue("firstrun/stage/hello", "done")
        self._qs.sync()
        dlg = self._dialog()
        self.assertIs(dlg.pages.currentWidget(), dlg._mic_page)
        self.assertEqual(dlg._progress.state("signin"), "open")


if __name__ == "__main__":
    unittest.main()
