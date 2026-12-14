"""Wizard polish, retargeted to the 3-step onboarding redesign.

First-run is hello, sign-in, voice. The brain-choice cards live
in the standalone choice-only dialog (Settings compares the
three brains there); the tool-profile cards, the permissions
summary page and the Done page are deleted None sentinels.
Profile is auto-filled and changed in Settings, permissions
live in the Settings PermissionsWidget, and the Done moment is
the one-line card on Home. What this suite proves, offscreen:

* Choice cards: every tagline sits at the same y within its
  card, because the RECOMMENDED pill row exists on every card
  (blank, same height, drawing nothing on the unrecommended
  ones), and the choice page is no taller than 530 px at 780.
* Deleted profile page: the sentinel, no cards, an auto-filled
  valid profile, and a first-run order of exactly three pages
  at 780 and 1280.
* Settings permissions: the card title and honest body, one
  tristate switch per permission with state and source lines,
  and taking a grant back by switching it off and applying.
* Home Done card: one emphasised line and one button, hidden
  until the moment is live, with no brain, greeting or mission
  lines, and no Done page in the wizard.
* Guards: the welcome title/body still sit fully inside the
  viewport at 780 and 760 (E-F301), the dialog size is
  unchanged, the sign-in page carries its Google button, and
  the brain-choice gate still holds Continue and explains
  itself.

Discipline: the GUI reads permission_grants / config through
the ``voice_assistant.core`` alias, while the flat test world
imports ``core.*``. These tests drive the aliased modules, the
ones the GUI code actually reads. The grants store is pointed
at a temp dir per test; the record store is guarded by
_DataGuard. First-run progress (QSettings firstrun/stage/*) is
snapshotted and reset per test and restored after, so a walk
never makes the next dialog resume mid-flow. The .env file is
snapshotted and restored per test, with config.api_key and
GEMINI_API_KEY restored too. Qt tests need PySide6; on an
interpreter without it they skip.
"""

import os
import pathlib
import sys
import tempfile
import time
import types as _types_mod
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Lab has no PortAudio: stub sounddevice (mirrors
# test_mic_first_use_ask.py / test_micfix.py).
try:
    import sounddevice  # noqa: F401
except Exception:  # noqa: BLE001 — lab has no PortAudio
    _fake_sd = _types_mod.ModuleType("sounddevice")
    sys.modules["sounddevice"] = _fake_sd

try:
    from PySide6.QtCore import QPoint as _QPoint
    from PySide6.QtCore import Qt as _Qt
    from PySide6.QtWidgets import QApplication as _QA
    from PySide6.QtWidgets import QLabel as _QLabel
    from PySide6.QtWidgets import QVBoxLayout as _QVBoxLayout
    from PySide6.QtWidgets import QWidget as _QWidget
    _QT = True
except Exception:  # noqa: BLE001 — sys interpreter has no Qt
    _QA = None
    _QPoint = None
    _Qt = None
    _QLabel = None
    _QVBoxLayout = None
    _QWidget = None
    _QT = False

_APP = None
_VA_SNAPSHOT = None
OnboardingDialog = None
PermissionsWidget = None
HomeHudMixin = None
FIRST_TASK_DONE_LINE = None
config = None
permission_grants = None
settings_voice = None

STAGES = ("hello", "signin", "voice", "interaction", "brain",
          "permissions", "first_mission", "first_task")
PERM_IDS = ("microphone", "camera", "screen", "files",
            "browser", "home_devices")


def setUpModule():
    """Mirror test_first_run_onboarding's voice_assistant.* alias."""
    global _APP, _VA_SNAPSHOT, _QT
    global OnboardingDialog, PermissionsWidget, HomeHudMixin
    global FIRST_TASK_DONE_LINE, config
    global permission_grants, settings_voice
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
        from gui.onboarding import (
            OnboardingDialog as _OD)
        from voice_assistant.core.gui_facade import (
            config as _cfg,
            permission_grants as _pg,
            settings_voice as _sv)
        OnboardingDialog = _OD
        config = _cfg
        permission_grants = _pg
        settings_voice = _sv
    except Exception:  # noqa: BLE001 — GUI import failed, skip
        _QT = False
        return
    try:
        from gui.pf_permissions import (
            PermissionsWidget as _PW)
        PermissionsWidget = _PW
    except Exception:
        PermissionsWidget = None
    try:
        from gui import window_home_hud as _hud
        HomeHudMixin = _hud.HomeHudMixin
        FIRST_TASK_DONE_LINE = _hud.FIRST_TASK_DONE_LINE
    except Exception:
        HomeHudMixin = None
        FIRST_TASK_DONE_LINE = None


def tearDownModule():
    global _VA_SNAPSHOT
    for key in [k for k in sys.modules
                if k == "voice_assistant"
                or k.startswith("voice_assistant.")]:
        del sys.modules[key]
    if _VA_SNAPSHOT is not None:
        sys.modules.update(_VA_SNAPSHOT)
    _VA_SNAPSHOT = None


class _DataGuard:
    """Restore data/ after a test (consumers-batch pattern)."""

    def _scan(self):
        found = {}
        for path in sorted((ROOT / "data").rglob("*")):
            if path.is_file():
                try:
                    found[path.relative_to(ROOT / "data")] = \
                        path.read_bytes()
                except OSError:
                    pass
        return found

    def __enter__(self):
        self._saved = self._scan()
        return self

    def __exit__(self, *exc):
        current = self._scan()
        for rel in current:
            if rel not in self._saved:
                try:
                    ((ROOT / "data") / rel).unlink()
                except OSError:
                    pass
        for rel, data in self._saved.items():
            path = (ROOT / "data") / rel
            try:
                if not path.exists() or path.read_bytes() != data:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(data)
            except OSError:
                pass
        return False


class _ProgressGuard:
    """Snapshot + reset the first-run progress (QSettings
    firstrun/stage/*): walking marks stages done, so a second
    dialog in this process would otherwise resume mid-flow."""

    def __init__(self):
        self._saved = {}

    def reset(self):
        try:
            from PySide6.QtCore import QSettings
        except ImportError:
            return  # no Qt, no dialog, nothing to reset
        s = QSettings("NovaAI", "Nova")
        for stage in STAGES:
            key = f"firstrun/stage/{stage}"
            self._saved[key] = s.value(key)
            s.remove(key)
        self._saved["sounds_enabled"] = s.value("sounds_enabled")
        s.sync()

    def restore(self):
        try:
            from PySide6.QtCore import QSettings
        except ImportError:
            return  # no Qt, no dialog, nothing to restore
        s = QSettings("NovaAI", "Nova")
        for key, value in self._saved.items():
            if value is None:
                s.remove(key)
            else:
                s.setValue(key, value)
        s.sync()


class _EnvGuard:
    """Snapshot + restore .env, config.api_key and the
    GEMINI_API_KEY env var."""

    def __enter__(self):
        self._env_path = ROOT / ".env"
        self._had = self._env_path.exists()
        self._saved = (self._env_path.read_bytes()
                       if self._had else None)
        self._orig_api_key = (str(getattr(config, "api_key", "") or "")
                              if config is not None else "")
        self._orig_env = os.environ.get("GEMINI_API_KEY")
        if config is not None:
            config.api_key = ""
        os.environ.pop("GEMINI_API_KEY", None)
        return self

    def __exit__(self, *exc):
        if self._had:
            self._env_path.write_bytes(self._saved)
        else:
            try:
                self._env_path.unlink()
            except OSError:
                pass
            try:
                (ROOT / ".env.tmp").unlink()
            except OSError:
                pass
        if config is not None:
            config.api_key = self._orig_api_key
        if self._orig_env is None:
            os.environ.pop("GEMINI_API_KEY", None)
        else:
            os.environ["GEMINI_API_KEY"] = self._orig_env
        return False


class _StoreMixin(unittest.TestCase):
    """Temp-dir grants store + data/ guard + settings_voice
    reset + progress reset + .env guard (mirrors
    test_r3oauth_build's _StoreMixin)."""

    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self._store = pathlib.Path(self._tmp.name) \
            / "permission_grants.json"
        pg = permission_grants
        if pg is None:
            from core import permission_grants as _flat_pg
            pg = _flat_pg
        self._pg = pg
        pg.set_path_override(self._store)
        pg.clear_session_grants()
        self._guard = _DataGuard()
        self._guard.__enter__()
        if settings_voice is not None:
            settings_voice.reset_for_tests()
        self._progress = _ProgressGuard()
        self._progress.reset()
        self._env = _EnvGuard()
        self._env.__enter__()

    def tearDown(self):
        self._env.__exit__()
        self._progress.restore()
        self._guard.__exit__()
        self._pg.clear_path_override()
        self._pg.clear_session_grants()
        self._tmp.cleanup()
        super().tearDown()

    # -- wizard driving -------------------------------------------
    def _pump(self, seconds=0.1):
        end = time.time() + seconds
        while time.time() < end:
            _QA.instance().processEvents()
            time.sleep(0.02)

    def _dialog(self, w, h, choice_only=False):
        dlg = OnboardingDialog(choice_only=choice_only)
        self.addCleanup(dlg.deleteLater)
        dlg.show()
        self._pump()
        dlg.resize(w, h)
        self._pump(0.2)
        return dlg

    def _show_page(self, dlg, page):
        dlg.pages.setCurrentWidget(page)
        dlg._sync_nav()
        self._pump()

    def _tagline_spread(self, cards):
        """Max-min tagline y within its card, over the cards."""
        ys = {}
        for key, card in cards.items():
            labels = [w for w in card.findChildren(_QLabel)
                      if w.objectName() == "muted" and w.wordWrap()]
            self.assertTrue(labels, f"card {key} must have a tagline")
            ys[key] = labels[0].mapTo(card, _QPoint(0, 0)).y()
        return max(ys.values()) - min(ys.values()), ys

    def _assert_first_run_cut(self, dlg):
        self.assertEqual(
            list(dlg._page_order),
            [dlg._hello_page, dlg._signin_page, dlg._mic_page])
        self.assertEqual(
            dlg._applicable_pages(),
            [dlg._hello_page, dlg._signin_page, dlg._mic_page])

    def _permissions_widget(self):
        self.assertIsNotNone(
            PermissionsWidget,
            "the Settings permissions widget must import")
        widget = PermissionsWidget()
        self.addCleanup(widget.deleteLater)
        widget.resize(780, 560)
        widget.show()
        self._pump(0.2)
        return widget

    def _done_card(self):
        self.assertIsNotNone(
            HomeHudMixin, "the Home HUD mixin must import")
        stub = _types_mod.SimpleNamespace(
            _home_columns_widget=None,
            _on_first_task_done_start=lambda: None)
        stage = _QWidget()
        self.addCleanup(stage.deleteLater)
        layout = _QVBoxLayout(stage)
        HomeHudMixin._build_first_task_done_card(
            stub, stage, layout,
            {"surface_2": "#0C1D28", "text": "#E8F4F8",
             "text_muted": "#8AA5B1"})
        stage.resize(780, 200)
        stage.show()
        self._pump(0.2)
        return stub, stage


@unittest.skipUnless(_QT, "Qt unavailable")
class WizardPolishTests(_StoreMixin):
    """The polish contract on the current surfaces, pinned
    structurally (no pixel pins)."""

    def test_choice_taglines_aligned_780(self):
        dlg = self._dialog(780, 560, choice_only=True)
        self.assertIs(dlg.pages.currentWidget(), dlg._choice_page)
        dlg._select_choice("both")
        self._pump()
        spread, ys = self._tagline_spread(dlg.choice_cards)
        self.assertLessEqual(
            spread, 1, f"choice taglines must start at the same y "
                       f"(spread={spread} ys={ys})")

    def test_profile_page_deleted_and_autofilled_780(self):
        dlg = self._dialog(780, 560)
        self.assertIs(dlg.pages.currentWidget(), dlg._hello_page)
        self.assertIsNone(dlg._profile_page)
        self.assertEqual(dlg.profile_cards, {})
        self.assertIn(dlg.selected_profile(),
                      ("assistant", "desktop", "full"))
        self._assert_first_run_cut(dlg)
        self.assertIn("Step 1 of 3", dlg._step_label.text())
        dlg._select_profile("full")
        self.assertEqual(dlg.selected_profile(), "full")
        self.assertEqual(dlg.profile_cards, {})

    def test_choice_taglines_aligned_1280(self):
        dlg = self._dialog(1280, 560, choice_only=True)
        self.assertIs(dlg.pages.currentWidget(), dlg._choice_page)
        dlg._select_choice("both")
        self._pump()
        spread, ys = self._tagline_spread(dlg.choice_cards)
        self.assertLessEqual(
            spread, 1, f"choice taglines must start at the same y "
                       f"at 1280 (spread={spread} ys={ys})")

    def test_profile_page_deleted_and_autofilled_1280(self):
        dlg = self._dialog(1280, 560)
        self.assertIs(dlg.pages.currentWidget(), dlg._hello_page)
        self.assertIsNone(dlg._profile_page)
        self.assertEqual(dlg.profile_cards, {})
        self.assertIn(dlg.selected_profile(),
                      ("assistant", "desktop", "full"))
        self._assert_first_run_cut(dlg)
        self.assertEqual(dlg._step_bar.maximum(), 3)
        self.assertEqual(dlg.width(), 1280)

    def test_blank_pill_same_height_as_real_pill(self):
        """The alignment mechanism: the blank pill on the
        unrecommended cards is the same height as the
        RECOMMENDED pill, so the rows below start together. It
        carries no text and draws nothing (transparent fill and
        transparent 2px border, because QLabel is a QFrame
        subclass and the card border rule would otherwise draw
        an empty box)."""
        dlg = self._dialog(780, 560, choice_only=True)
        dlg._select_choice("both")
        self._pump()
        real = None
        blanks = []
        for key, card in dlg.choice_cards.items():
            for w in card.findChildren(_QLabel):
                if w.text() == "RECOMMENDED":
                    real = w
                elif w.text() == "":
                    blanks.append(w)
        self.assertIsNotNone(real, "the recommended pill must exist")
        self.assertEqual(len(blanks), 2,
                         "the two unrecommended cards must each carry "
                         "one blank pill")
        for blank in blanks:
            self.assertEqual(blank.height(), real.height(),
                             "the blank pill must be the same height "
                             "as the real pill")
            self.assertIn("transparent", blank.styleSheet(),
                          "the blank pill must draw nothing")

    def test_choice_page_not_taller(self):
        dlg = self._dialog(780, 560, choice_only=True)
        dlg._select_choice("both")
        self._pump()
        self.assertLessEqual(
            dlg._choice_page.sizeHint().height(), 530,
            "the pill rows must be offset by the tightening "
            "(baseline 523)")

    def test_first_run_has_no_profile_page_to_grow(self):
        dlg = self._dialog(780, 560)
        self.assertIsNone(dlg._profile_page)
        self._assert_first_run_cut(dlg)
        self.assertEqual(dlg._step_bar.maximum(), 3)
        self.assertEqual((dlg.width(), dlg.height()), (780, 560))
        for page in dlg._applicable_pages():
            self.assertIsNotNone(page)
            self.assertLessEqual(
                page.sizeHint().width(),
                dlg._pages_scroll.viewport().width() + 40,
                "no first-run page may blow out the dialog width")

    def test_perm_body_present_and_title_unchanged(self):
        dlg = self._dialog(780, 560)
        self.assertIsNone(dlg._permissions_page)
        self._assert_first_run_cut(dlg)
        widget = self._permissions_widget()
        texts = [w.text() for w in widget.findChildren(_QLabel)]
        self.assertIn("Permissions", texts,
                      "the Settings card keeps its title")
        self.assertTrue(
            any(t.startswith("Everything VYUK can touch, on one "
                             "page.") for t in texts),
            "the Settings card needs its honest body")
        self.assertIn("Microphone and Camera start OFF",
                      widget.defaults_label.text())
        self.assertIn("Screen, Files, Browser control and Home "
                      "devices start ON",
                      widget.defaults_label.text())
        self.assertTrue(widget.defaults_label.wordWrap())

    def test_perm_switches_cover_every_permission(self):
        widget = self._permissions_widget()
        self.assertEqual(
            tuple(e.permission_id for e in widget.entries),
            PERM_IDS)
        self.assertEqual(set(widget._switches), set(PERM_IDS))
        self.assertEqual(set(widget._state_labels), set(PERM_IDS))
        self.assertEqual(set(widget._source_labels), set(PERM_IDS))
        expected = {
            "granted": _Qt.CheckState.Checked,
            "denied": _Qt.CheckState.Unchecked,
            "unknown": _Qt.CheckState.PartiallyChecked,
        }
        for entry in widget.entries:
            switch = widget._switches[entry.permission_id]
            self.assertTrue(switch.isTristate(),
                            "unknown must read as neither on nor off")
            self.assertEqual(switch.checkState(),
                             expected[entry.state])
            self.assertEqual(
                widget._state_labels[entry.permission_id].text(),
                entry.state_line())
            self.assertTrue(
                widget._source_labels[entry.permission_id]
                .text().startswith("Source: "))
        self.assertEqual(widget.apply_btn.text(), "Apply")

    def test_perm_takeback_switches_the_grant_off(self):
        permission_grants.set_permission_state(
            "microphone", "granted", via="settings")
        self.assertEqual(
            permission_grants.get_state("microphone"), "granted")
        widget = self._permissions_widget()
        switch = widget._switches["microphone"]
        self.assertEqual(switch.checkState(),
                         _Qt.CheckState.Checked)
        switch.setCheckState(_Qt.CheckState.Unchecked)
        widget.apply_btn.click()
        self._pump()
        self.assertEqual(
            permission_grants.get_state("microphone"), "denied")
        self.assertEqual(switch.checkState(),
                         _Qt.CheckState.Unchecked)
        self.assertIn("Applied: Microphone off.",
                      widget.result_label.text())
        self.assertFalse(widget.mic_notice.isHidden())

    def test_done_moment_is_one_line_on_home(self):
        dlg = self._dialog(780, 560)
        self.assertIsNone(dlg._done_page)
        self._assert_first_run_cut(dlg)
        self.assertFalse(hasattr(dlg, "done_brain_line"))
        self.assertFalse(hasattr(dlg, "done_greeting_line"))
        self.assertFalse(hasattr(dlg, "done_mission_line"))
        stub, stage = self._done_card()
        card = stub.first_task_done_card
        self.assertTrue(card.isHidden(),
                        "the Done card waits for the live moment")
        texts = [w.text() for w in card.findChildren(_QLabel)]
        self.assertEqual(texts, [FIRST_TASK_DONE_LINE],
                         "the Done moment is exactly one line")
        self.assertTrue(
            FIRST_TASK_DONE_LINE.startswith("You're all set"))
        self.assertIn("font-weight: 600",
                      stub._first_task_done_line.styleSheet(),
                      "the Done line is emphasised, not muted")
        self.assertTrue(stub._first_task_done_line.wordWrap())
        self.assertEqual(stub._first_task_done_btn.text(),
                         "Start talking")
        card.setVisible(True)
        self._pump()
        self.assertLessEqual(card.width(), stage.width())

    def test_welcome_title_body_visible_780(self):
        dlg = self._dialog(780, 560)
        self.assertIs(dlg.pages.currentWidget(), dlg._hello_page)
        self._show_page(dlg, dlg._welcome_page)
        page = dlg._welcome_page
        self.assertIs(dlg.pages.currentWidget(), page)
        vp = dlg._pages_scroll.viewport()
        title = body = None
        for w in page.findChildren(_QLabel):
            if w.text().startswith("Meet "):
                title = w
            elif w.text().startswith("A calm voice"):
                body = w
        self.assertIsNotNone(title)
        self.assertIsNotNone(body)
        tb = title.mapTo(vp, _QPoint(0, title.height())).y()
        bb = body.mapTo(vp, _QPoint(0, body.height())).y()
        self.assertLessEqual(tb, vp.height(),
                             "the welcome title must sit in the viewport")
        self.assertLessEqual(bb, vp.height(),
                             "the welcome body must sit in the viewport")

    def test_welcome_title_body_visible_760(self):
        dlg = self._dialog(760, 560)
        self.assertIs(dlg.pages.currentWidget(), dlg._hello_page)
        self._show_page(dlg, dlg._welcome_page)
        page = dlg._welcome_page
        vp = dlg._pages_scroll.viewport()
        title = body = None
        for w in page.findChildren(_QLabel):
            if w.text().startswith("Meet "):
                title = w
            elif w.text().startswith("A calm voice"):
                body = w
        self.assertIsNotNone(title)
        self.assertIsNotNone(body)
        tb = title.mapTo(vp, _QPoint(0, title.height())).y()
        bb = body.mapTo(vp, _QPoint(0, body.height())).y()
        self.assertLessEqual(tb, vp.height(),
                             "the welcome title must sit in the viewport "
                             "at 760 wide")
        self.assertLessEqual(bb, vp.height(),
                             "the welcome body must sit in the viewport "
                             "at 760 wide")

    def test_choice_gate_intact(self):
        dlg = self._dialog(780, 560, choice_only=True)
        self.assertIs(dlg.pages.currentWidget(), dlg._choice_page)
        self.assertIsNone(dlg.brain_choice)
        self.assertFalse(dlg.btn_next.isEnabled(),
                         "Continue must stay disabled until a card is "
                         "picked")
        self.assertTrue(dlg._gate_note.isVisible(),
                        "the gate must explain itself")
        self.assertIn("Pick a brain to continue",
                      dlg._gate_note.text())
        dlg._select_choice("cloud")
        self._pump()
        self.assertTrue(dlg.btn_next.isEnabled())
        self.assertFalse(dlg._gate_note.isVisible())

    def test_signin_page_present(self):
        dlg = self._dialog(780, 560)
        self._assert_first_run_cut(dlg)
        self._show_page(dlg, dlg._signin_page)
        self.assertIs(dlg.pages.currentWidget(), dlg._signin_page)
        self.assertIn("Step 2 of 3", dlg._step_label.text())
        self.assertIsNotNone(getattr(dlg, "ob_btn_signin", None))
        self.assertEqual(dlg.ob_btn_signin.text(),
                         "Continue with Google")
        self.assertEqual(dlg.ob_btn_signin_skip.text(),
                         "Continue without signing in")

    def test_dialog_size_unchanged(self):
        dlg = self._dialog(780, 560)
        self.assertEqual((dlg.width(), dlg.height()), (780, 560),
                         "the dialog size must not change")
        dlg2 = self._dialog(760, 560)
        self.assertEqual((dlg2.width(), dlg2.height()), (760, 560),
                         "the dialog size must not change")


if __name__ == "__main__":
    unittest.main()
