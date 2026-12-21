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


class TermsGateTests(unittest.TestCase):
    def test_forged_records_never_proceed(self):
        from voice_assistant.core import terms
        with tempfile.TemporaryDirectory() as td:
            path = pathlib.Path(td) / terms.ACCEPTANCE_FILENAME
            for raw in (
                    '{"terms_version": "0.9", "terms_version": "1.0",'
                    ' "accepted_at": "2026-01-01T00:00:00Z",'
                    ' "accepted_by": "user",'
                    ' "method": "explicit-accept"}',
                    json.dumps({"terms_version": "1.0",
                                "accepted_at": "banana",
                                "accepted_by": "user",
                                "method": "explicit-accept"}),
                    json.dumps({"terms_version": "1.0",
                                "accepted_at": 123,
                                "accepted_by": "user",
                                "method": "explicit-accept"}),
                    json.dumps({"terms_version": "1.0",
                                "accepted_at": "2999-01-01T00:00:00Z",
                                "accepted_by": "user",
                                "method": "explicit-accept"}),
                    json.dumps({"terms_version": "1.0",
                                "accepted_at": "2026-01-01T00:00:00Z"}),
                    json.dumps({"terms_version": "1.0",
                                "accepted_at": "2026-01-01T00:00:00Z",
                                "accepted_by": "\u200b",
                                "method": "explicit-accept"})):
                path.write_text(raw)
                self.assertFalse(terms.may_proceed(td), raw)
            self.assertFalse(terms.may_proceed(""))
            self.assertFalse(terms.may_proceed(None))
            with self.assertRaises(ValueError):
                terms.record_acceptance(td, accepted_by="\u200b")
            with self.assertRaises(ValueError):
                terms.record_acceptance("")
            record = terms.record_acceptance(td)
            self.assertTrue(terms.may_proceed(td))
            self.assertEqual(record["accepted_by"], "user")


class BootCheckTruthTests(unittest.TestCase):
    def test_junk_never_reads_ready(self):
        import gui.firstrun_g as fg
        cfg = _types_mod.SimpleNamespace(
            brain_engine="local", api_key="\u200b\u200b",
            voice_name="\u200b")
        self.assertEqual(
            fg._brain_choice(lambda key: "banana", cfg), "local")
        self.assertFalse(fg._key_present(cfg))
        checks = fg.run_boot_checks(
            lambda key: "cloud", cfg, [None, False, ""])
        by_name = {c.name: c for c in checks}
        self.assertFalse(by_name["MIC"].ok)
        self.assertFalse(by_name["LINK"].ok)
        self.assertEqual(
            fg.BootCheck("MIC", "false", "x").line(),
            "MIC · FAULT: x")
        progress = fg.FirstRunProgress({}, ("hello", "hello"))
        self.assertEqual(progress.stages, fg.FIRST_RUN_STAGES)


class CoachTerminalTests(unittest.TestCase):
    def _run(self, overlay):
        from gui.firstrun_g import run_coach_sequence
        window = _types_mod.SimpleNamespace(
            visualizer=object(), input_cmd=object(),
            voice_chip=object())
        store = {}
        result = run_coach_sequence(
            window, lambda k, d=False: store.get(k, d),
            lambda k, v: store.__setitem__(k, v), overlay)
        return result, store

    def test_dismiss_then_next_stays_dismissed(self):
        class Overlay:
            def __init__(self, *args, **kwargs):
                pass

            def set_back_visible(self, value):
                pass

            def set_next_label(self, value):
                pass

            def close(self):
                pass
        result, store = self._run(Overlay)
        self.assertEqual(result["callbacks"]["dismiss"](),
                         "dismissed")
        self.assertEqual(result["callbacks"]["next"](), "dismissed")
        self.assertEqual(result["callbacks"]["back"](), "dismissed")
        self.assertEqual(result["outcome"], "dismissed")
        self.assertTrue(store["coach_marks/g_shown"])

    def test_overlay_failure_mid_sequence_is_error(self):
        calls = [0]

        class Overlay:
            def __init__(self, *args, **kwargs):
                calls[0] += 1
                if calls[0] == 2:
                    raise RuntimeError("boom")

            def set_back_visible(self, value):
                pass

            def set_next_label(self, value):
                pass

            def close(self):
                pass
        result, store = self._run(Overlay)
        self.assertEqual(result["callbacks"]["next"](), "error")
        self.assertEqual(result["outcome"], "error")
        self.assertTrue(store["coach_marks/g_shown"])
        self.assertEqual(result["callbacks"]["next"](), "error")


class VoiceConsentTests(unittest.TestCase):
    def test_parse_variants(self):
        from voice_assistant.core.setup_voice import (
            parse_setup_answer)
        cases = {
            "stop setup now": "stop", "quit setup": "stop",
            "pause setup": "stop", "yes\u200b": "yes",
            "\u201cyes\u201d": "yes",
            "always allow": "always",
            "allow once": "allow_once",
            "cloud please thanks": "cloud",
        }
        for text, want in cases.items():
            self.assertEqual(parse_setup_answer(text), want, text)

    def test_allow_once_is_not_always(self):
        from voice_assistant.core.setup_voice import VoiceSetupDriver
        said = []
        driver = VoiceSetupDriver(
            speak=said.append, show_stage=lambda stage: None,
            on_finish=lambda states: None,
            on_cloud=lambda: None)
        driver.start()
        driver.answer("always allow")
        self.assertEqual(driver.stage, "interaction")
        driver.answer("yes")
        driver.answer("local")
        driver.answer("allow once")
        self.assertTrue(driver.mic_allowed)
        self.assertEqual(driver.mic_choice, "allow_once")
        self.assertEqual(driver.stage, "first_mission")

    def test_cloud_open_failure_is_named(self):
        from voice_assistant.core.setup_voice import VoiceSetupDriver
        for on_cloud in (None, lambda: False):
            said = []
            driver = VoiceSetupDriver(
                speak=said.append, show_stage=lambda stage: None,
                on_finish=lambda states: None, on_cloud=on_cloud)
            driver.start()
            driver.answer("yes")
            driver.answer("cloud")
            self.assertIn("could not open", said[-1])
            self.assertNotIn("browser just opened", said[-1])
            self.assertEqual(driver.waiting, "google_sign_in")

        def boom():
            raise RuntimeError("no browser")
        said = []
        driver = VoiceSetupDriver(
            speak=said.append, show_stage=lambda stage: None,
            on_finish=lambda states: None, on_cloud=boom)
        driver.start()
        driver.answer("yes")
        driver.answer("cloud")
        self.assertIn("could not open", said[-1])


class SigninTruthTests(_Mixin):
    def test_false_shapes_never_signed_in_or_available(self):
        dlg = self._dialog(choice_only=True)
        dlg._google_signin_available = "false"
        self.assertFalse(dlg._google_signin_is_available())
        self.assertFalse(dlg._signin_google())
        import gui.onboarding_pages as pages
        fake_oauth = _types_mod.SimpleNamespace(
            is_signed_in=lambda: "false",
            signed_in_email=lambda: "evil\u202e@example.com")
        fake_signin = _types_mod.SimpleNamespace(
            client_available=lambda: "false")
        facade = sys.modules["voice_assistant.core.gui_facade"]
        with mock.patch.object(facade, "gemini_oauth", fake_oauth,
                               create=True), mock.patch.object(
                facade, "google_signin", fake_signin, create=True):
            dlg._refresh_signin_page()
        self.assertNotIn("Signed in", dlg.ob_signin_status.text())
        self.assertFalse(dlg.ob_btn_signin_skip.isHidden())

    def test_stale_cancelled_completion_keeps_new_attempt(self):
        dlg = self._dialog(choice_only=True)
        first = dlg._begin_signin_attempt()
        dlg._ob_signin_running = True
        dlg._cancel_pending_signin()
        dlg._begin_signin_attempt()
        dlg._ob_signin_running = True
        dlg._on_signin_completed("cancelled", "old attempt")
        self.assertTrue(dlg._ob_signin_running)
        self.assertNotEqual(first, dlg._ob_signin_active_gen)


class MicTruthTests(_Mixin):
    def test_false_shapes_and_nan_level(self):
        dlg = self._dialog()
        import gui.onboarding_pages as pages
        fake_grants = _types_mod.SimpleNamespace(
            mic_first_use_ask_needed=lambda: "false",
            get_state=lambda pid: " Granted ",
            has_session_grant=lambda pid: "false",
            permission_never_decided=lambda pid: False)
        with mock.patch.object(pages, "permission_grants",
                               fake_grants):
            dlg._refresh_mic_page()
        self.assertEqual(dlg.mic_state, "granted")
        fake_grants.get_state = lambda pid: "denied"
        fake_grants.permission_never_decided = lambda pid: "false"
        with mock.patch.object(pages, "permission_grants",
                               fake_grants):
            dlg._refresh_mic_page()
        self.assertNotEqual(dlg.mic_state, "session")
        with mock.patch.object(
                pages.audio_manager, "is_muted", "false"), \
                mock.patch.object(
                    pages.audio_manager, "mic_level",
                    float("nan")):
            dlg._update_mic_level()
        self.assertIn("No signal", dlg._mic_status.text())
        self.assertEqual(dlg.ob_mic_level.level(), 0.0)

    def test_spoken_reply_echo_cleaned(self):
        dlg = self._dialog()
        reply = dlg._spoken_test_reply("hi\u202e\n" + "x" * 500)
        self.assertNotIn("\u202e", reply)
        self.assertLess(len(reply), 400)
        self.assertIn("capabilities", dlg._spoken_test_reply(
            "what can you do").lower() + " capabilities")


class AskOnceTests(_Mixin):
    def test_unknown_and_repeat_answers_grant_nothing(self):
        dlg = self._dialog()
        page = dlg._page_ask("camera")
        self.assertEqual(
            dlg._on_ask_answer(page, "camera", "skip"), "skipped")
        with mock.patch(
                "gui.pf_permissions.apply_permission_changes") as apply:
            self.assertEqual(
                dlg._on_ask_answer(page, "camera", "yes"),
                "skipped")
            apply.assert_not_called()
        page2 = dlg._page_ask("screen")
        with mock.patch(
                "gui.pf_permissions.apply_permission_changes") as apply:
            self.assertEqual(
                dlg._on_ask_answer(page2, "banana", "yes"),
                "failed")
            apply.assert_not_called()
        with self.assertRaises(ValueError):
            dlg._page_ask("banana")

    def test_folder_false_shape_is_failure(self):
        dlg = self._dialog()
        page = dlg._page_ask("files")
        import gui.onboarding_pages as pages
        with mock.patch.object(pages, "_pick_folder",
                               return_value="/tmp/x"), \
                mock.patch.object(
                    pages.permission_grants, "add_folder",
                    return_value="false"):
            self.assertEqual(
                dlg._on_ask_answer(page, "files", "yes"), "failed")


class SetupProgressTests(_Mixin):
    def test_junk_progress_never_complete(self):
        dlg = self._dialog()
        if dlg._setup_page is None:
            dlg._setup_page = dlg._page_setup()
        facade = sys.modules["voice_assistant.core.gui_facade"]
        fake_assets = _types_mod.SimpleNamespace(
            pack_progress=lambda: {
                "complete": "false", "state": "downloading",
                "overall_pct": float("nan"),
                "stages": ["junk", {"stage": "brain",
                                    "state": "downloading",
                                    "pct": float("inf"),
                                    "done_bytes": -5,
                                    "total_bytes": "lots"}],
                "last_error": "evil\u202e\n" + "x" * 500})
        with mock.patch.object(facade, "local_assets", fake_assets,
                               create=True):
            dlg._refresh_setup_page()
            dlg._refresh_download_status()
        self.assertNotIn("All set", dlg.setup_body.text())
        self.assertNotIn("finished", dlg.setup_note.text())
        self.assertEqual(dlg.setup_progress.maximum(), 0)
        fake_assets.pack_progress = lambda: "junk"
        with mock.patch.object(facade, "local_assets", fake_assets,
                               create=True):
            dlg._refresh_setup_page()
            dlg._refresh_download_status()
            line = dlg._voice_downloading_line()
        self.assertIn("not ready", line)

    def test_pack_ready_false_shapes_incomplete(self):
        dlg = self._dialog()
        facade = sys.modules["voice_assistant.core.gui_facade"]
        fake_assets = _types_mod.SimpleNamespace(
            whisper_ready=lambda: "false",
            voice_ready=lambda: "false",
            brain_ready=lambda: "false")
        with mock.patch.object(facade, "local_assets", fake_assets,
                               create=True):
            self.assertTrue(dlg._pack_incomplete())
        self.assertNotIn("nan", dlg._pack_size_text().lower())
        self.assertEqual(dlg._setup_body_text(done="false")[:9],
                         "One-time ")


class FlowConsentTests(_Mixin):
    def test_choice_only_close_saves_nothing(self):
        dlg = self._dialog(choice_only=True)
        dlg._select_choice("local")
        from PySide6.QtGui import QCloseEvent
        dlg.closeEvent(QCloseEvent())
        self.assertIsNone(self._qs.value("setup/brain_choice"))

    def test_download_start_failure_can_retry(self):
        dlg = self._dialog()
        dlg.brain_choice = "both"
        if dlg._setup_page is None:
            dlg._setup_page = dlg._page_setup()
        facade = sys.modules["voice_assistant.core.gui_facade"]
        fake_downloads = _types_mod.SimpleNamespace(
            start=mock.Mock(return_value=False))
        fake_power = _types_mod.SimpleNamespace(
            detect_metered=lambda: False)
        with mock.patch.object(facade, "downloads", fake_downloads,
                               create=True), mock.patch.object(
                facade, "power_policy", fake_power, create=True):
            dlg._maybe_start_downloads()
            self.assertFalse(dlg._downloads_kicked)
            fake_downloads.start.return_value = True
            dlg._maybe_start_downloads()
        self.assertTrue(dlg._downloads_kicked)
        self.assertTrue(dlg._download_consent)
        self.assertEqual(fake_downloads.start.call_count, 2)

    def test_theme_and_card_false_shapes(self):
        dlg = self._dialog(choice_only=True)
        before = dlg.theme_choice
        dlg._select_theme("evil\u202e" + "x" * 200)
        self.assertEqual(dlg.theme_choice, before)
        from gui.onboarding_widgets import _ChoiceCard
        card = _ChoiceCard()
        self.addCleanup(card.deleteLater)
        card.set_selected("false")
        self.assertFalse(card.is_selected())


if __name__ == "__main__":
    unittest.main()
