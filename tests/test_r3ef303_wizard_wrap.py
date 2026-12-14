"""Wizard warning wrap (E-F303), retargeted to the 3-step
onboarding redesign.

The original finding: an unwrapped ~200-character warning
label blew out the shared QStackedWidget minimum width and
every later wizard page rendered cut off at the right edge.
The key page that carried it is deleted. The same lesson now
lives on the sign-in page: its status label carries the long
no-sign-in warning and wraps, so hello, sign-in and voice all
fit inside the dialog. The profile, browser, permissions and
Done pages are deleted None sentinels, so none of them can
blow out the stack either; the Done moment is the one-line
card on Home and must fit there.

What this suite proves, on the real dialog offscreen:

* Continue on the sign-in page without signing in stays,
  warns in the exact words, and the warning wraps.
* After the warning, the sign-in page and then the voice
  (mic) page fit inside the visible width, controls included.
* The deleted pages are None sentinels outside the first-run
  order, which is exactly hello, sign-in, voice.
* The Home Done card, its line and its button fit a 780-wide
  stage.

Discipline: the GUI reads permission_grants / config through
the ``voice_assistant.core`` alias, while the flat test world
imports ``core.*``. These tests drive the aliased modules.
The grants store is pointed at a temp dir per test; the
record store is guarded by _DataGuard. First-run progress
(QSettings firstrun/stage/*) is snapshotted and reset per
test and restored after. The .env file is snapshotted and
restored per test, with config.api_key and GEMINI_API_KEY
restored too. Downloads are stubbed on the dialog instance
where a walk would trigger them. Qt tests need PySide6; on
an interpreter without it they skip.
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
    from PySide6.QtWidgets import QApplication as _QA
    from PySide6.QtWidgets import QLabel as _QLabel
    from PySide6.QtWidgets import QPushButton as _QPushButton
    from PySide6.QtWidgets import QVBoxLayout as _QVBoxLayout
    from PySide6.QtWidgets import QWidget as _QWidget
    _QT = True
except Exception:  # noqa: BLE001 — sys interpreter has no Qt
    _QA = None
    _QPoint = None
    _QLabel = None
    _QPushButton = None
    _QVBoxLayout = None
    _QWidget = None
    _QT = False

_APP = None
_VA_SNAPSHOT = None
OnboardingDialog = None
HomeHudMixin = None
FIRST_TASK_DONE_LINE = None
config = None
permission_grants = None
settings_voice = None

STAGES = ("hello", "signin", "voice", "interaction", "brain",
          "permissions", "first_mission", "first_task")
WARNING_TEXT = (
    "You haven't signed in yet — VYUK will think on "
    "this PC until you sign in, in Settings. Use "
    "'Continue without signing in' below to go on, or "
    "sign in with Google above.")


def setUpModule():
    """Mirror test_first_run_onboarding's voice_assistant.* alias."""
    global _APP, _VA_SNAPSHOT, _QT
    global OnboardingDialog, HomeHudMixin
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
    test_cloudkey_wizard's _StoreMixin)."""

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

    def _dialog(self):
        dlg = OnboardingDialog()
        self.addCleanup(dlg.deleteLater)
        dlg.show()
        self._pump()
        dlg.resize(780, 560)
        self._pump()
        return dlg

    def _cur(self, dlg):
        return dlg.pages.currentWidget()

    def _go_next(self, dlg):
        dlg.btn_next.click()
        self._pump()

    def _stub_downloads(self, dlg):
        calls = []
        dlg._maybe_start_downloads = lambda: calls.append(True)
        return calls

    def _viewport(self, dlg):
        return dlg._pages_scroll.viewport().width()

    def _right_edge(self, widget, page):
        return widget.mapTo(page, _QPoint(widget.width(), 0)).x()

    def _assert_page_fits(self, dlg, page):
        self.assertIs(self._cur(dlg), page)
        vw = self._viewport(dlg)
        self.assertLessEqual(
            page.width(), vw + 1,
            f"the page is wider than the viewport "
            f"(page={page.width()} viewport={vw})")
        for widget in page.findChildren(_QWidget):
            if not widget.isVisible():
                continue
            if isinstance(widget, (_QLabel, _QPushButton)):
                self.assertLessEqual(
                    self._right_edge(widget, page), page.width() + 1,
                    f"{widget.__class__.__name__} "
                    f"{getattr(widget, 'text', lambda: '')()!r} "
                    f"is cut off at the right edge")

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
class WizardWrapTests(_StoreMixin):
    """E-F303: the long warning must not blow out the dialog."""

    def test_signin_warning_wraps_and_pages_fit(self):
        dlg = self._dialog()
        for attr in ("_profile_page", "_browser_page",
                     "_permissions_page", "_done_page"):
            self.assertIsNone(getattr(dlg, attr), attr)
        self.assertEqual(dlg.profile_cards, {})
        dlg._select_profile("full")
        self.assertEqual(dlg.selected_profile(), "full")
        self.assertEqual(
            dlg._applicable_pages(),
            [dlg._hello_page, dlg._signin_page, dlg._mic_page])
        calls = self._stub_downloads(dlg)
        self._assert_page_fits(dlg, dlg._hello_page)
        self._go_next(dlg)
        self.assertEqual(len(calls), 1)
        self._assert_page_fits(dlg, dlg._signin_page)
        self._go_next(dlg)
        self.assertIs(self._cur(dlg), dlg._signin_page,
                      "Continue unsigned must stay and warn")
        self.assertEqual(dlg.ob_signin_status.text(), WARNING_TEXT)
        self.assertTrue(dlg.ob_signin_status.wordWrap(),
                        "the warning label must wrap (E-F303)")
        self._pump(0.3)
        self._assert_page_fits(dlg, dlg._signin_page)
        self.assertLessEqual(
            self._right_edge(dlg.ob_signin_status,
                             dlg._signin_page),
            self._viewport(dlg) + 1,
            "the wrapped warning is cut off")
        self._go_next(dlg)
        self.assertIs(self._cur(dlg), dlg._signin_page,
                      "a second Continue must not advance unsigned")
        dlg.ob_btn_signin_skip.click()
        self._pump(0.3)
        self._assert_page_fits(dlg, dlg._mic_page)

    def test_done_moment_card_fits_on_home(self):
        dlg = self._dialog()
        self.assertIsNone(dlg._done_page)
        self.assertNotIn(None, dlg._applicable_pages())
        stub, stage = self._done_card()
        card = stub.first_task_done_card
        self.assertTrue(card.isHidden())
        card.setVisible(True)
        self._pump(0.3)
        self.assertEqual(stub._first_task_done_line.text(),
                         FIRST_TASK_DONE_LINE)
        self.assertTrue(stub._first_task_done_line.wordWrap())
        self.assertLessEqual(card.width(), stage.width(),
                             "the Done card is cut off")
        self.assertLessEqual(
            self._right_edge(stub._first_task_done_line, stage),
            stage.width() + 1,
            "the Done line is cut off")
        self.assertLessEqual(
            self._right_edge(stub._first_task_done_btn, stage),
            stage.width() + 1,
            "the Done button is cut off")


if __name__ == "__main__":
    unittest.main()
