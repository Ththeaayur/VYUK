"""Phase 2 slice B — voice-persistence regression + kept-page pins.

L-12: picking a voice in the wizard must survive a restart — one
save_env_setting("VOICE_NAME") at Finish (D-INST-08). This suite
pins the persist helper itself (pick -> .env file + os.environ +
running config, the same three-way sync test_gaps21 pins for
save_env_setting), so a future refactor that drops the write fails
here instead of silently losing the pick again.

The suite also pins the Phase 2 kept-page behaviour that the
disposition table changed: the first spoken test's downloading
branch, the mic-off fix path, the D1 coming-soon gate, the
pre-selected Both card, and the name page with no home-city field.

Discipline: the GUI reads the ALIASED voice_assistant.* modules,
so the alias is built here (mirrors test_first_run_onboarding)
and the .env seam is patched on BOTH the flat and the aliased
config modules (two module objects, one file). The tests build
pages on a bare PagesMixin host — never the full dialog — so
they hold whatever slice A is doing to the shell. Qt tests skip
when PySide6 is absent, following the programme's standing
optional-dependency skips.
"""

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
except Exception:  # noqa: BLE001 — lab has no PortAudio
    _fake_sd = _types_mod.ModuleType("sounddevice")
    sys.modules["sounddevice"] = _fake_sd

try:
    from PySide6.QtWidgets import QApplication as _QA
    from PySide6.QtWidgets import QLabel as _QLabel
    from PySide6.QtWidgets import QLineEdit as _QLineEdit
    from PySide6.QtWidgets import QRadioButton as _QRadioButton
    from PySide6.QtWidgets import QVBoxLayout as _QVBoxLayout
    from PySide6.QtWidgets import QWidget as _QWidget
    _QT = True
except Exception:  # noqa: BLE001 — sys interpreter has no Qt
    _QA = None
    _QT = False

_APP = None
_VA_SNAPSHOT = None
PagesMixin = None
FIRST_RUN_STEP_IDS = None
FirstRunProgress = None


def setUpModule():
    """Mirror test_first_run_onboarding's voice_assistant.* alias."""
    global _APP, _VA_SNAPSHOT, _QT
    global PagesMixin, FIRST_RUN_STEP_IDS, FirstRunProgress
    _VA_SNAPSHOT = {k: v for k, v in sys.modules.items()
                    if k == "voice_assistant"
                    or k.startswith("voice_assistant.")}
    if not _QT:
        return
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    if _QA.instance() is None:
        _APP = _QA(sys.argv)
    tree = str(ROOT)
    pkg = _types_mod.ModuleType("voice_assistant")
    pkg.__path__ = [tree]
    core = _types_mod.ModuleType("voice_assistant.core")
    core.__path__ = [os.path.join(tree, "core")]
    sys.modules["voice_assistant"] = pkg
    sys.modules["voice_assistant.core"] = core
    try:
        from gui.onboarding_pages import PagesMixin as _PM  # noqa: E402
        from gui.firstrun_g import (  # noqa: E402
            FIRST_RUN_STEP_IDS as _IDS,
            FirstRunProgress as _FRP)
        PagesMixin = _PM
        FIRST_RUN_STEP_IDS = _IDS
        FirstRunProgress = _FRP
    except Exception:  # noqa: BLE001 — GUI import failed, skip
        _QT = False


def tearDownModule():
    global _VA_SNAPSHOT
    for key in [k for k in sys.modules
                if k == "voice_assistant"
                or k.startswith("voice_assistant.")]:
        del sys.modules[key]
    if _VA_SNAPSHOT is not None:
        sys.modules.update(_VA_SNAPSHOT)
    _VA_SNAPSHOT = None


_HOST_CLS = None


def _host_cls():
    """The bare PagesMixin host class, built lazily: PagesMixin is
    imported in setUpModule (after the voice_assistant.* alias),
    so the subclass cannot exist at module import time. No
    dialog, no flow — only the page builders under test + the
    attributes they read. _title_block is slice A's
    (gui/onboarding.py); this stand-in renders the same title +
    body labels."""
    global _HOST_CLS
    if _HOST_CLS is None:
        class _Host(PagesMixin):
            def __init__(self):
                self.brain_choice = "both"
                self.choice_cards = {}
                self._card_markers = {}
                self.ob_voice_buttons = []
                self.mic_state = "unknown"
                self._google_signin_available = True

            def _title_block(self, title, body):
                box = _QWidget()
                lay = _QVBoxLayout(box)
                lay.setContentsMargins(0, 0, 0, 0)
                t = _QLabel(title)
                t.setObjectName("pageTitle")
                b = _QLabel(body)
                b.setObjectName("muted")
                b.setWordWrap(True)
                lay.addWidget(t)
                lay.addWidget(b)
                return box

            @staticmethod
            def _pack_size_text():
                # Stand-in for OnboardingDialog._pack_size_text
                # (slice A owns the real one): same guarded shape.
                try:
                    from voice_assistant.core.gui_facade import (
                        local_assets)

                    eff = local_assets.effective_model()
                    tier = local_assets.MODEL_TIERS.get(
                        eff.get("tier") or "")
                    if tier:
                        return (f"about {float(tier['gb']) + 0.84:.1f}"
                                " GB")
                except Exception:  # noqa: BLE001 — the fallback stands
                    pass
                return "a few GB"

        _HOST_CLS = _Host
    return _HOST_CLS


class _TempEnvMixin(unittest.TestCase):
    """Temp-dir .env (test_gaps21's seam): PROJECT_ROOT patched on
    both config module objects, env + singleton restored after."""

    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self._root = pathlib.Path(self._tmp.name)
        self._saved_env = os.environ.get("VOICE_NAME")
        from core import config as _flat_config
        import voice_assistant.core.config as _aliased_config

        self._flat_config = _flat_config
        self._aliased_config = _aliased_config
        self._saved_roots = (_flat_config.PROJECT_ROOT,
                             _aliased_config.PROJECT_ROOT)
        self._saved_voice = _aliased_config.config.voice_name
        _flat_config.PROJECT_ROOT = self._root
        _aliased_config.PROJECT_ROOT = self._root
        os.environ.pop("VOICE_NAME", None)

    def tearDown(self):
        self._flat_config.PROJECT_ROOT = self._saved_roots[0]
        self._aliased_config.PROJECT_ROOT = self._saved_roots[1]
        self._aliased_config.config.voice_name = self._saved_voice
        if self._saved_env is None:
            os.environ.pop("VOICE_NAME", None)
        else:
            os.environ["VOICE_NAME"] = self._saved_env
        self._tmp.cleanup()
        super().tearDown()

    def _env_file(self):
        return (self._root / ".env").read_text(encoding="utf-8")


@unittest.skipUnless(_QT, "Qt unavailable")
class VoicePersistTests(_TempEnvMixin):
    """L-12: the voice pick survives a restart."""

    def _host_with_pick(self, picked):
        host = _host_cls()()
        host.ob_voice_buttons = []
        for name in ("Charon", "Aoede", "Kore"):
            rb = _QRadioButton(name)
            rb.setChecked(name == picked)
            host.ob_voice_buttons.append(rb)
        return host

    def test_pick_persists_to_env_file_env_and_config(self):
        # The regression: before Phase 2 the pick was applied
        # in-process only at Done and lost on restart. Now one
        # save_env_setting("VOICE_NAME") makes it durable.
        host = self._host_with_pick("Aoede")
        host._persist_voice_choice()
        self.assertIn("VOICE_NAME=Aoede", self._env_file())
        self.assertEqual(os.environ.get("VOICE_NAME"), "Aoede")
        self.assertEqual(
            self._aliased_config.config.voice_name, "Aoede")

    def test_pick_survives_a_restart_read(self):
        # "Restart" = a fresh read of the stored file, the same
        # bytes the next launch reads. The value is there.
        host = self._host_with_pick("Kore")
        host._persist_voice_choice()
        stored = {}
        for line in self._env_file().splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                stored[key.strip()] = value.strip()
        self.assertEqual(stored.get("VOICE_NAME"), "Kore")

    def test_no_pick_writes_nothing(self):
        host = _host_cls()()
        host.ob_voice_buttons = []
        host._persist_voice_choice()
        self.assertFalse((self._root / ".env").exists())
        self.assertIsNone(os.environ.get("VOICE_NAME"))

    def test_second_pick_overwrites_the_first(self):
        host = self._host_with_pick("Aoede")
        host._persist_voice_choice()
        host2 = self._host_with_pick("Charon")
        host2._persist_voice_choice()
        self.assertIn("VOICE_NAME=Charon", self._env_file())
        self.assertNotIn("VOICE_NAME=Aoede", self._env_file())


@unittest.skipUnless(_QT, "Qt unavailable")
class SpokenTestTests(unittest.TestCase):
    """Step 3's first spoken test: honest branches, no fake turn."""

    @classmethod
    def setUpClass(cls):
        cls.app = _QA.instance() or _QA([])

    def _mic_host(self):
        host = _host_cls()()
        # Temp grants store, like the other wizard suites: the
        # mic page only reads it, but the read must not touch a
        # real store.
        self._store_tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._store_tmp.cleanup)
        from voice_assistant.core.gui_facade import (
            permission_grants as _pg)

        _pg.set_path_override(
            pathlib.Path(self._store_tmp.name) / "grants.json")
        self.addCleanup(_pg.clear_path_override)
        self.addCleanup(_pg.clear_session_grants)
        page = host._page_mic()
        self.addCleanup(page.deleteLater)
        return host

    def test_mic_off_names_the_exact_fix_path(self):
        host = self._mic_host()
        host.mic_state = "denied"
        result = host._run_spoken_test()
        self.assertEqual(result, "mic-off")
        self.assertIn("Settings → Privacy → Microphone",
                      host._spoken_test_status.text())

    def test_downloading_answers_in_text(self):
        # This cell has no Whisper/voice pack, so the ears-or-
        # voice-not-ready branch is the live one: a real text
        # answer plus the downloading line, never silence and
        # never a fake voice turn.
        host = self._mic_host()
        host.mic_state = "granted"
        result = host._run_spoken_test()
        self.assertEqual(result, "downloading")
        text = host._spoken_test_status.text()
        self.assertIn("Voice is still downloading", text)
        self.assertIn("I can open apps", text)

    def test_downloading_line_names_real_pack_state(self):
        line = _host_cls()._voice_downloading_line()
        self.assertIn("Voice is still downloading", line)
        self.assertNotIn("%", line)

    def test_spoken_reply_answers_what_can_you_do(self):
        reply = _host_cls()._spoken_test_reply("What can you do?")
        self.assertIn("I can open apps", reply)

    def test_mic_page_shows_the_download_status_line(self):
        host = self._mic_host()
        # The pack is incomplete in this cell, so the one-line
        # background status shows real numbers, not a spinner.
        self.assertFalse(host._download_status.isHidden())
        self.assertIn("Downloading in the background",
                      host._download_status.text())


@unittest.skipUnless(_QT, "Qt unavailable")
class JustInTimeAskTests(unittest.TestCase):
    """_page_ask survives as the just-in-time helper, not a wizard
    page: it builds, answers, and skips cleanly on its own."""

    @classmethod
    def setUpClass(cls):
        cls.app = _QA.instance() or _QA([])

    def _host_with_store(self):
        host = _host_cls()()
        self._store_tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._store_tmp.cleanup)
        from voice_assistant.core.gui_facade import (
            permission_grants as _pg)

        _pg.set_path_override(
            pathlib.Path(self._store_tmp.name) / "grants.json")
        self.addCleanup(_pg.clear_path_override)
        self.addCleanup(_pg.clear_session_grants)
        return host

    def test_ask_builds_with_yes_and_skip(self):
        host = self._host_with_store()
        page = host._page_ask("camera")
        self.addCleanup(page.deleteLater)
        self.assertEqual(page.permission_id, "camera")
        self.assertEqual(page.ask_result, "unanswered")
        self.assertEqual(page._yes_button.text(), "Yes")
        self.assertEqual(page._skip_button.text(), "Not now")

    def test_ask_skip_writes_nothing(self):
        host = self._host_with_store()
        from voice_assistant.core.gui_facade import (
            permission_grants as _pg)

        page = host._page_ask("camera")
        self.addCleanup(page.deleteLater)
        result = host._on_ask_answer(page, "camera", "skip")
        self.assertEqual(result, "skipped")
        self.assertEqual(page.ask_result, "skipped")
        self.assertFalse(
            (pathlib.Path(self._store_tmp.name) / "grants.json")
            .exists())
        self.assertEqual(_pg.get_state("camera"), "denied")

    def test_ask_copy_is_neutral(self):
        host = self._host_with_store()
        page = host._page_ask("screen")
        self.addCleanup(page.deleteLater)
        host._on_ask_answer(page, "screen", "yes")
        self.assertIn("what is on screen",
                      page._confirm_label.text())


@unittest.skipUnless(_QT, "Qt unavailable")
class SigninGateTests(unittest.TestCase):
    """D1: the coming-soon gate never opens a real consent."""

    @classmethod
    def setUpClass(cls):
        cls.app = _QA.instance() or _QA([])

    def test_coming_soon_when_flag_false(self):
        host = _host_cls()()
        host._google_signin_available = False
        page = host._page_signin()
        self.addCleanup(page.deleteLater)
        self.assertEqual(host.ob_btn_signin.text(),
                         "Google sign-in — coming soon")
        self.assertFalse(host.ob_btn_signin.isEnabled())
        # The way on without signing in stays live.
        self.assertTrue(host.ob_btn_signin_skip.isEnabled())

    def test_signin_button_live_when_flag_true(self):
        host = _host_cls()()
        host._google_signin_available = True
        page = host._page_signin()
        self.addCleanup(page.deleteLater)
        self.assertEqual(host.ob_btn_signin.text(),
                         "Continue with Google")

    def test_signin_flow_is_a_noop_when_flag_false(self):
        host = _host_cls()()
        host._google_signin_available = False
        page = host._page_signin()
        self.addCleanup(page.deleteLater)
        host._signin_google()
        self.assertFalse(
            getattr(host, "_ob_signin_running", False))

    def test_skip_button_states_the_consequence(self):
        host = _host_cls()()
        page = host._page_signin()
        self.addCleanup(page.deleteLater)
        labels = [lbl.text() for lbl in page.findChildren(_QLabel)]
        self.assertTrue(any(
            "You'll use the on-PC brain until you sign in" in t
            and "Settings → Your world to sign in later" in t
            for t in labels))


@unittest.skipUnless(_QT, "Qt unavailable")
class KeptPageTests(unittest.TestCase):
    """Step 1/2 kept pages: pre-selected Both, no home city."""

    @classmethod
    def setUpClass(cls):
        cls.app = _QA.instance() or _QA([])

    def test_both_card_preselected(self):
        host = _host_cls()()
        host.brain_choice = "both"
        page = host._page_choice()
        self.addCleanup(page.deleteLater)
        self.assertTrue(host.choice_cards["both"].is_selected())
        self.assertFalse(host.choice_cards["local"].is_selected())
        self.assertFalse(host.choice_cards["cloud"].is_selected())
        self.assertFalse(host._card_markers["both"].isHidden())

    def test_no_choice_leaves_cards_unpicked(self):
        host = _host_cls()()
        host.brain_choice = None
        page = host._page_choice()
        self.addCleanup(page.deleteLater)
        for card in host.choice_cards.values():
            self.assertFalse(card.is_selected())

    def test_name_page_has_no_home_city_field(self):
        host = _host_cls()()
        page = host._page_name()
        self.addCleanup(page.deleteLater)
        titles = [lbl.text() for lbl in page.findChildren(_QLabel)]
        self.assertIn("What should VYUK call you?", titles)
        cities = [w for w in page.findChildren(_QLineEdit)
                  if w.accessibleName() == "Your home city"
                  or w.objectName() == "wizardHomeCity"]
        self.assertEqual(cities, [])

    def test_language_page_has_no_pronouns(self):
        host = _host_cls()()
        page = host._page_language()
        self.addCleanup(page.deleteLater)
        text = " ".join(lbl.text() for lbl in
                        page.findChildren(_QLabel))
        lowered = text.lower()
        for word in (" she ", " her ", " hers "):
            self.assertNotIn(word, " " + lowered + " ")


@unittest.skipUnless(_QT, "Qt unavailable")
class FirstRunStepsTests(unittest.TestCase):
    """firstrun_g: progress walks the new 4-step map."""

    def test_resume_walks_hello_signin_voice_first_task(self):
        self.assertEqual(
            FIRST_RUN_STEP_IDS,
            ("hello", "signin", "voice", "first_task"))
        progress = FirstRunProgress(
            {}, stages=FIRST_RUN_STEP_IDS)
        self.assertEqual(progress.resume_stage(), "hello")
        progress.mark_done("hello")
        progress.mark_done("signin")
        self.assertEqual(progress.resume_stage(), "voice")
        progress.skip_stage("voice")
        self.assertEqual(progress.resume_stage(), "first_task")
        progress.mark_done("first_task")
        self.assertTrue(progress.is_complete())
        self.assertIsNone(progress.resume_stage())


if __name__ == "__main__":
    unittest.main()
