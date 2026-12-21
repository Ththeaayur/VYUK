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
            "tool_profile", "preferred_language", "kokoro_voice")}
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


class GenericAdvanceTests(unittest.TestCase):
    def test_brain_yes_next_done_do_not_choose(self):
        for answer in ("yes", "next", "done", "no"):
            driver, said, _shown, finished = _driver()
            driver.start()
            driver.answer("yes")
            driver.answer(answer)
            self.assertEqual(driver.stage, "brain", answer)
            self.assertEqual(driver.states["brain"], "open", answer)
            self.assertIsNone(driver.brain_choice, answer)
            self.assertEqual(finished, [], answer)

    def test_permissions_next_done_do_not_grant(self):
        for answer in ("next", "done"):
            driver, _said, _shown, _fin = _driver()
            driver.start()
            driver.answer("yes")
            driver.answer("local")
            driver.answer(answer)
            self.assertEqual(driver.stage, "permissions", answer)
            self.assertEqual(driver.states["permissions"], "open")
            self.assertFalse(driver.mic_allowed, answer)

    def test_permissions_no_declines_and_advances(self):
        driver, _said, _shown, _fin = _driver()
        driver.start()
        driver.answer("yes")
        driver.answer("local")
        driver.answer("no")
        self.assertEqual(driver.stage, "first_mission")
        self.assertEqual(driver.states["permissions"], "skipped")
        self.assertFalse(driver.mic_allowed)

    def test_mission_generic_answers_do_not_complete(self):
        for answer in ("yes", "next", "done", "no"):
            driver, _said, _shown, finished = _driver()
            driver.start()
            driver.answer("yes")
            driver.answer("local")
            driver.answer("yes")
            driver.answer(answer)
            self.assertEqual(driver.stage, "first_mission", answer)
            self.assertEqual(
                driver.states["first_mission"], "open", answer)
            self.assertEqual(finished, [], answer)


class ParseShapeTests(unittest.TestCase):
    def test_punctuation_and_curly_forms(self):
        from voice_assistant.core.setup_voice import (
            parse_setup_answer)
        cases = {
            "yes.": "yes", "Yes!": "yes",
            "skip sign in": "skip", "skip sign-in.": "skip",
            "I’m done": "done", "local-only": "local",
            "cloud please.": "cloud", "stop setup.": "stop",
            "please please yes": "yes",
        }
        for text, want in cases.items():
            self.assertEqual(parse_setup_answer(text), want, text)

    def test_next_stage_shapes_never_raise(self):
        from voice_assistant.core.setup_voice import next_stage
        for action in (None, 123, ["yes"], "task:", "task:  "):
            self.assertEqual(next_stage("brain", action), "brain")


class ResumeStateTests(unittest.TestCase):
    def test_conflicting_keys_reask_regardless_of_order(self):
        from voice_assistant.core.setup_voice import normalize_states
        for states in ({"brain": "done", "signin": "open"},
                       {"signin": "open", "brain": "done"},
                       {"brain": "done", "signin": "banana"}):
            self.assertEqual(
                normalize_states(states)["brain"], "open", states)

    def test_state_case_and_space_normalise(self):
        from voice_assistant.core.setup_voice import normalize_states
        states = normalize_states(
            {"hello": " Done ", "signin": "SKIPPED"})
        self.assertEqual(states["interaction"], "done")
        self.assertEqual(states["brain"], "skipped")

    def test_voice_requested_truthiness(self):
        from voice_assistant.core.setup_voice import (
            first_launch_voice_setup, voice_setup_requested)
        begun = {"hello": "done"}
        for value in ("false", "no", 1, "true"):
            self.assertFalse(
                first_launch_voice_setup(
                    begun, voice_requested=value), value)
        self.assertTrue(first_launch_voice_setup(
            begun, voice_requested=True))
        self.assertTrue(voice_setup_requested(
            argv="--voice-setup", environ={}))
        self.assertFalse(voice_setup_requested(
            argv=123, environ=[]))
        self.assertTrue(voice_setup_requested(
            argv=[], environ={"VYUK_VOICE_SETUP": True}))


class DriverLifecycleTests(unittest.TestCase):
    def test_double_start_and_restart_after_finish(self):
        driver, said, shown, finished = _driver()
        driver.start()
        driver.start()
        self.assertEqual(shown, ["interaction"])
        self.assertEqual(len(said), 1)
        driver.answer("stop setup")
        driver.answer("stop setup")
        self.assertEqual(len(finished), 1)
        driver.start()
        self.assertEqual(driver.stage, "interaction")
        self.assertEqual(driver.states["interaction"], "open")

    def test_callback_failures_never_raise(self):
        from voice_assistant.core.setup_voice import VoiceSetupDriver

        def boom(_value):
            raise RuntimeError("boom")

        driver = VoiceSetupDriver(
            speak=boom, show_stage=boom, on_finish=boom)
        driver.start()
        driver.answer("yes")
        driver.answer("stop setup")
        self.assertIsNone(driver.stage)

    def test_back_then_skip_clears_stale_choice_and_grant(self):
        driver, _said, _shown, _fin = _driver()
        driver.start()
        driver.answer("yes")
        driver.answer("local")
        driver.answer("yes")
        self.assertTrue(driver.mic_allowed)
        driver.answer("go back")
        driver.answer("skip")
        self.assertFalse(driver.mic_allowed)
        driver.answer("go back")
        driver.answer("go back")
        driver.answer("skip")
        self.assertIsNone(driver.brain_choice)
        self.assertEqual(driver.states["brain"], "skipped")

    def test_back_from_cloud_wait_reasks_brain(self):
        driver, said, _shown, _fin = _driver()
        driver.start()
        driver.answer("yes")
        driver.answer("cloud")
        self.assertEqual(driver.waiting, "google_sign_in")
        driver.answer("go back")
        self.assertIsNone(driver.waiting)
        self.assertIsNone(driver.brain_choice)
        self.assertEqual(driver.stage, "brain")
        self.assertIn("How should I think", said[-1])


class FirstOpenShapeTests(unittest.TestCase):
    def test_apply_choice_non_dict_stored(self):
        from voice_assistant.core import firstopen_surface as surf
        for stored in (None, [], "x", 123):
            updated = surf.apply_choice(stored, False, "t")
            self.assertTrue(updated[surf.PROMPT_SEEN_KEY])
            self.assertFalse(
                surf.gate_from_stored(updated)["enabled"])

    def test_choice_from_stored_shapes(self):
        from voice_assistant.core import firstopen_surface as surf
        updated = surf.apply_choice({}, True, "t")
        record = json.loads(updated[surf.CHOICE_KEY])
        self.assertIsNotNone(surf.choice_from_stored(
            {surf.CHOICE_KEY: record}))
        self.assertIsNone(surf.choice_from_stored(
            {surf.CHOICE_KEY: "x" * 100001}))
        self.assertIsNone(surf.choice_from_stored(
            {surf.CHOICE_KEY: 123}))


class DialogShapeTests(_Mixin):
    def test_initial_choice_normalises(self):
        dlg = self._dialog(choice_only=True,
                           initial_choice=" Local ")
        self.assertEqual(dlg.brain_choice, "local")

    def test_invalid_selects_ignored(self):
        dlg = self._dialog(choice_only=True)
        dlg._select_choice("banana")
        self.assertIsNone(dlg.brain_choice)
        prior = dlg.profile_choice
        dlg._select_profile("banana")
        self.assertEqual(dlg.profile_choice, prior)

    def test_choice_only_not_now_saves_nothing(self):
        dlg = self._dialog(choice_only=True)
        dlg._select_choice("local")
        dlg.btn_skip.click()
        self.assertIsNone(self._qs.value("setup/brain_choice"))

    def test_name_field_caps_and_collapses_stored(self):
        self._cfg.user_name = "  Aayur\n\n" + "x" * 100
        dlg = self._dialog()
        self.assertLessEqual(len(dlg._name_edit.text()), 60)
        self.assertNotIn("\n", dlg._name_edit.text())
        self.assertEqual(dlg._name_edit.maxLength(), 60)

    def test_title_block_plain_text(self):
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QLabel
        dlg = self._dialog()
        block = dlg._title_block("<b>Hi</b>", "<i>Body</i>")
        labels = block.findChildren(QLabel)
        self.assertEqual(len(labels), 2)
        for label in labels:
            self.assertEqual(
                label.textFormat(), Qt.TextFormat.PlainText)


if __name__ == "__main__":
    unittest.main()
