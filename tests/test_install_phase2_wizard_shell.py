"""Phase 2 slice A — the wizard shell: 3 steps, close/skip/resume,
the sign-in skip path, and the D1 presentational gate.

Phase 4: the wizard is 3 steps now (hello/sign-in/voice) — the
first task left the map and the Done moment lives on Home
(§2.6), so Finish is the mic page and must never mark the first
task done; that record is set only by a verified first-task
success on Home.

Covers gui/onboarding.py (stage map, header, D1 flag), the flow
side in gui/onboarding_flow.py (closeEvent + onboarded semantics,
_advance_without_signin), and the shell rule in
gui/window_shell_onboarding.py (onboarded only on Finish or
explicit Skip-with-record).

Harness mirrors tests/test_first_run_onboarding.py: the
sounddevice stub (the lab has no PortAudio), the
voice_assistant.* alias, a temp permission-grants store, and a
data/ guard. QSettings keys this suite touches are snapshotted
and restored per test (the dialog writes the live NovaAI/Nova
store), and save_env_setting is mocked so no test writes the
worktree .env. Qt tests need PySide6; without it they skip,
following the programme's standing optional-dependency skips.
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

# Lab has no PortAudio: stub sounddevice (mirrors
# test_first_run_onboarding.py / test_mic_first_use_ask.py).
try:
    import sounddevice  # noqa: F401
except Exception:  # noqa: BLE001 — lab has no PortAudio
    _fake_sd = _types_mod.ModuleType("sounddevice")
    sys.modules["sounddevice"] = _fake_sd


class _FakeStream:
    """Stand-in for sd.InputStream/OutputStream."""

    instances = []

    def __init__(self, *args, **kwargs):
        self.kwargs = kwargs
        self.started = False
        self.closed = False
        _FakeStream.instances.append(self)

    def start(self):
        self.started = True

    def stop(self):
        self.started = False

    def close(self):
        self.closed = True


class _FakeDefault:
    device = (0, 0)


class _FakeSD:
    InputStream = _FakeStream
    OutputStream = _FakeStream
    default = _FakeDefault()

    @staticmethod
    def query_devices(kind=None):
        devs = [{"name": "Fake Mic", "max_input_channels": 2},
                {"name": "Fake Speaker", "max_input_channels": 0}]
        if kind == "input":
            return {"name": "Fake Mic"}
        return devs


if "sounddevice" in sys.modules and not hasattr(
        sys.modules["sounddevice"], "InputStream"):
    sys.modules["sounddevice"].__dict__.update(_FakeSD.__dict__)

try:
    from PySide6.QtWidgets import QApplication as _QA
    from PySide6.QtWidgets import QDialog as _QDialog
    _QT = True
except Exception:  # noqa: BLE001 — sys interpreter has no Qt
    _QA = None
    _QDialog = None
    _QT = False

_APP = None
_VA_SNAPSHOT = None
OnboardingDialog = None
permission_grants = None
settings_voice = None
# QSettings isolation: the dialog reads the live NovaAI/Nova
# store, and sibling slices run their own tests concurrently in
# this shared worktree — a live-store assertion flakes whenever
# another process writes the same keys mid-test (observed: the
# close/skip tests failed intermittently, a different one each
# time, only on live-store reads). So this module points
# QSettings at a per-module temp dir for its whole run (saved
# and restored in setUpModule/tearDownModule); every store the
# dialog opens then lands in the temp dir, and no other process
# can touch it. The per-test _QKEYS snapshot/reset below still
# isolates tests from each other inside the module.
_QS_TMP = None
_QS_OLD_PATH = None

# Every QSettings key this suite (or the dialog under it) can
# write, snapshotted and restored per test through the raw
# QSettings store — the dialog reads the same NovaAI/Nova
# store, and the spec-checked helpers raise for unknown keys,
# so the raw store is the hermetic seam. Phase 4: the wizard
# no longer writes "firstrun/stage/first_task" — Finish skips
# it (§2.6) — but the key stays in the list: it still exists
# in the spec (core/config_spec.py) and the Done record
# (gui/firstrun_g.record_first_task_done) still writes it, so
# the finish test can pin that the wizard leaves it alone.
_QKEYS = (
    "onboarded", "setup/brain_choice", "setup/local_pack_wanted",
    "setup/choice_prompt_seen_v525", "sounds_enabled", "theme",
    "firstrun/stage/hello", "firstrun/stage/signin",
    "firstrun/stage/voice", "firstrun/stage/first_task",
    "firstrun/stage/interaction", "firstrun/stage/brain",
    "firstrun/stage/permissions", "firstrun/stage/first_mission",
    "firstrun/pieces_declined", "changelog/last_seen_version",
)


def setUpModule():
    """Mirror test_first_run_onboarding.setUpModule: the
    voice_assistant.* alias, then the GUI imports. Also points
    QSettings at a per-module temp dir (see _QS_TMP above) so
    the live store — shared with concurrently-running sibling
    tests in this worktree — cannot flake the assertions."""
    global _APP, _VA_SNAPSHOT, _QT
    global OnboardingDialog, permission_grants, settings_voice
    global _QS_TMP, _QS_OLD_PATH
    _VA_SNAPSHOT = {k: v for k, v in sys.modules.items()
                    if k == "voice_assistant"
                    or k.startswith("voice_assistant.")}
    if not _QT:
        return
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    if _QA.instance() is None:
        _APP = _QA(sys.argv)
    from PySide6.QtCore import QSettings as _QS
    from PySide6.QtCore import QStandardPaths as _QSP
    _QS_TMP = tempfile.TemporaryDirectory()
    # Qt exposes no getter for the current UserScope path;
    # the Linux default is the ConfigLocation (XDG_CONFIG_HOME
    # or ~/.config), which is what QSettings resolves to.
    _QS_OLD_PATH = _QSP.writableLocation(
        _QSP.StandardLocation.ConfigLocation)
    _QS.setPath(_QS.Format.IniFormat, _QS.Scope.UserScope,
                _QS_TMP.name)
    tree = str(ROOT)
    pkg = _types_mod.ModuleType("voice_assistant")
    pkg.__path__ = [tree]
    core = _types_mod.ModuleType("voice_assistant.core")
    core.__path__ = [os.path.join(tree, "core")]
    sys.modules["voice_assistant"] = pkg
    sys.modules["voice_assistant.core"] = core
    try:
        from gui.onboarding import (  # noqa: E402
            OnboardingDialog as _OD)
        from voice_assistant.core.gui_facade import (  # noqa: E402
            settings_voice as _sv,
            permission_grants as _pg)
        OnboardingDialog = _OD
        settings_voice = _sv
        permission_grants = _pg
    except Exception:  # noqa: BLE001 — GUI import failed, skip
        _QT = False


def tearDownModule():
    global _VA_SNAPSHOT, _QS_TMP, _QS_OLD_PATH
    if _QS_TMP is not None:
        try:
            from PySide6.QtCore import QSettings as _QS
            _QS.setPath(_QS.Format.IniFormat,
                        _QS.Scope.UserScope, _QS_OLD_PATH)
        except Exception:  # noqa: BLE001 — restore is best-effort
            pass
        _QS_TMP.cleanup()
        _QS_TMP = None
        _QS_OLD_PATH = None
    for key in [k for k in sys.modules
                if k == "voice_assistant"
                or k.startswith("voice_assistant.")]:
        del sys.modules[key]
    if _VA_SNAPSHOT is not None:
        sys.modules.update(_VA_SNAPSHOT)
    _VA_SNAPSHOT = None


class _DataGuard:
    """Restore data/ after a test (consumers-batch pattern)."""

    # Phase 2 finisher: data/ can hold multi-GB partial model
    # downloads — a test run once left a 2.38 GB GGUF .part here,
    # and read_bytes() on it OOMs the lab cell (the whole suite
    # died in setUp before a single assertion ran). Only snapshot
    # files up to this size (the JSON/SQLite state the guard
    # exists for); larger files are out of scope — tests must not
    # modify them, and the guard never deletes or restores them.
    _MAX_SNAPSHOT_BYTES = 64 * 1024 * 1024

    def _scan(self):
        found = {}
        for path in sorted((ROOT / "data").rglob("*")):
            if path.is_file():
                try:
                    if (path.stat().st_size
                            > self._MAX_SNAPSHOT_BYTES):
                        continue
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


class _ShellMixin(unittest.TestCase):
    """Temp grants store + data/ guard + QSettings priors +
    save_env_setting mocked (no .env writes) + config restore."""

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
        from PySide6.QtCore import QSettings as _QS
        self._qs = _QS("NovaAI", "Nova")
        self._priors = {k: self._qs.value(k) for k in _QKEYS}
        for k in _QKEYS:
            self._qs.remove(k)
        self._qs.sync()
        from voice_assistant.core.gui_facade import config as _cfg
        self._cfg = _cfg
        self._cfg_priors = {
            "brain_engine": getattr(_cfg, "brain_engine", None),
            "voice_name": getattr(_cfg, "voice_name", None),
            "user_name": getattr(_cfg, "user_name", None),
            "tool_profile": getattr(_cfg, "tool_profile", None),
        }
        _save = mock.patch(
            "voice_assistant.core.gui_facade.save_env_setting")
        self._save_mock = _save.start()
        self.addCleanup(_save.stop)

    def tearDown(self):
        for k, v in self._cfg_priors.items():
            try:
                setattr(self._cfg, k, v)
            except Exception:  # noqa: BLE001 — restore is best-effort
                pass
        for k, v in self._priors.items():
            if v is None:
                self._qs.remove(k)
            else:
                self._qs.setValue(k, v)
        self._qs.sync()
        self._guard.__exit__()
        self._pg.clear_path_override()
        self._pg.clear_session_grants()
        self._tmp.cleanup()
        super().tearDown()

    def _declines(self):
        from voice_assistant.core.gui_facade import (
            setup_pieces as _sp)
        return _sp.read_declines(
            {"firstrun/pieces_declined":
             self._qs.value("firstrun/pieces_declined")})


@unittest.skipUnless(_QT, "Qt unavailable")
class StageMapTests(_ShellMixin):
    """The 3-step map: exactly the three steps, exactly the
    seven constituent builders, no legacy stage names, no
    first task — that step left the wizard in Phase 4 (§2.6)
    and the Done moment lives on Home now."""

    @classmethod
    def setUpClass(cls):
        cls.app = _QA.instance() or _QA([])

    def _dialog(self, **kwargs):
        dlg = OnboardingDialog(**kwargs)
        self.addCleanup(dlg.deleteLater)
        return dlg

    def test_stage_pages_are_exactly_the_three_steps(self):
        dlg = self._dialog()
        self.assertEqual(
            set(dlg._STAGE_PAGES),
            {"hello", "signin", "voice"})
        self.assertEqual(
            dlg._STAGE_PAGES["hello"],
            ("_language_page", "_welcome_page", "_name_page"))
        self.assertEqual(
            dlg._STAGE_PAGES["signin"],
            ("_choice_page", "_signin_page"))
        self.assertEqual(
            dlg._STAGE_PAGES["voice"],
            ("_mic_page", "_voice_page"))
        self.assertNotIn("first_task", dlg._STAGE_PAGES)
        flat = [a for attrs in dlg._STAGE_PAGES.values()
                for a in attrs]
        self.assertEqual(len(flat), 7)
        self.assertNotIn("interaction", dlg._STAGE_PAGES)
        self.assertNotIn("brain", dlg._STAGE_PAGES)
        self.assertNotIn("permissions", dlg._STAGE_PAGES)
        self.assertNotIn("first_mission", dlg._STAGE_PAGES)

    def test_step_of_page_resolves_every_builder(self):
        dlg = self._dialog()
        for attr, step in (
                ("_language_page", "hello"),
                ("_welcome_page", "hello"),
                ("_name_page", "hello"),
                ("_hello_page", "hello"),
                ("_choice_page", "signin"),
                ("_signin_page", "signin"),
                ("_mic_page", "voice"),
                ("_voice_page", "voice")):
            self.assertEqual(dlg._step_of_page(getattr(dlg, attr)),
                             step, attr)
        # Deferred pages belong to no step.
        self.assertIsNone(dlg._step_of_page(dlg._profile_page))
        self.assertIsNone(dlg._stage_of_page(dlg._profile_page))
        # Phase 4: the Done page is gone — _done_page is a None
        # sentinel that belongs to no step (§2.6: the Done
        # moment lives on Home, not in the wizard).
        self.assertIsNone(dlg._done_page)
        self.assertIsNone(dlg._step_of_page(dlg._done_page))
        self.assertIsNone(dlg._stage_of_page(dlg._done_page))
        self.assertFalse(dlg._page_applies(dlg._done_page))
        self.assertNotIn(dlg._done_page, dlg._applicable_pages())

    def test_first_page_of_step_is_the_resume_target(self):
        dlg = self._dialog()
        self.assertIs(dlg._first_page_of_step("hello"),
                      dlg._hello_page)
        self.assertIs(dlg._first_page_of_step("signin"),
                      dlg._signin_page)
        self.assertIs(dlg._first_page_of_step("voice"),
                      dlg._mic_page)
        # Phase 4: "first_task" is no longer a step at all, so
        # it has no resume target — a resume never lands on it.
        self.assertIsNone(dlg._first_page_of_step("first_task"))

    def test_first_run_applicable_pages_are_exactly_the_three(self):
        dlg = self._dialog()
        self.assertEqual(
            dlg._applicable_pages(),
            [dlg._hello_page, dlg._signin_page,
             dlg._mic_page])

    def test_choice_only_excludes_the_deferred_pages(self):
        dlg = self._dialog(choice_only=True)
        applicable = dlg._applicable_pages()
        # The choice-only exclusion list (18 pages: the plan's
        # "15" predates the added pages): none of them applies.
        for attr in ("_welcome_page", "_hello_page", "_mic_page",
                     "_name_page", "_voice_page", "_language_page",
                     "_profile_page", "_google_page", "_theme_page",
                     "_mac_first_run_page", "_browser_page",
                     "_camera_page", "_screen_page", "_files_page",
                     "_home_devices_page", "_permissions_page",
                     "_selftest_page", "_first_try_page"):
            self.assertNotIn(getattr(dlg, attr), applicable, attr)
        # Phase 4: the Done page is gone — choice-only is the
        # choice page alone (the sign-in page needs a brain
        # choice first, and the Done moment lives on Home).
        self.assertIsNone(dlg._done_page)
        self.assertNotIn(dlg._done_page, applicable)
        self.assertFalse(dlg._page_applies(dlg._done_page))
        self.assertEqual(applicable, [dlg._choice_page])


@unittest.skipUnless(_QT, "Qt unavailable")
class StepHeaderTests(_ShellMixin):
    """Every step shows "Step N of 3" + bar + honest time."""

    @classmethod
    def setUpClass(cls):
        cls.app = _QA.instance() or _QA([])

    def _dialog(self, **kwargs):
        dlg = OnboardingDialog(**kwargs)
        self.addCleanup(dlg.deleteLater)
        return dlg

    def test_header_on_every_first_run_page(self):
        dlg = self._dialog()
        for page, n, title in (
                (dlg._hello_page, 1, "Say hello"),
                (dlg._signin_page, 2, "Sign in"),
                (dlg._mic_page, 3, "Voice")):
            dlg.pages.setCurrentWidget(page)
            dlg._sync_nav()
            self.assertIn("Step %d of 3" % n,
                          dlg._step_label.text())
            self.assertIn(title, dlg._step_label.text())
            self.assertEqual(dlg._step_bar.value(), n)
            self.assertIn("few minutes",
                          dlg._step_time.text())
            self.assertIn("download", dlg._step_time.text())


@unittest.skipUnless(_QT, "Qt unavailable")
class GateTests(_ShellMixin):
    """The brain-choice gate disables Continue with its reason
    in place — never silently."""

    @classmethod
    def setUpClass(cls):
        cls.app = _QA.instance() or _QA([])

    def _dialog(self, **kwargs):
        dlg = OnboardingDialog(**kwargs)
        self.addCleanup(dlg.deleteLater)
        return dlg

    def test_choice_gate_carries_its_reason(self):
        dlg = self._dialog(choice_only=True)
        self.assertIsNone(dlg.brain_choice)
        dlg.pages.setCurrentWidget(dlg._choice_page)
        dlg._sync_nav()
        self.assertFalse(dlg.btn_next.isEnabled())
        self.assertFalse(dlg._gate_note.isHidden())
        self.assertIn("Pick a brain to continue",
                      dlg._gate_note.text())
        dlg._select_choice("local")
        self.assertTrue(dlg.btn_next.isEnabled())
        self.assertTrue(dlg._gate_note.isHidden())

    def test_first_run_never_hits_the_choice_gate(self):
        # The first-run default brain is "both", so Continue is
        # never silently disabled on the visited pages.
        dlg = self._dialog()
        self.assertEqual(dlg.brain_choice, "both")
        for page in (dlg._hello_page, dlg._signin_page,
                     dlg._mic_page):
            dlg.pages.setCurrentWidget(page)
            dlg._sync_nav()
            self.assertTrue(dlg.btn_next.isEnabled(),
                            msg="Continue blocked on %r" % page)


@unittest.skipUnless(_QT, "Qt unavailable")
class CloseSkipResumeTests(_ShellMixin):
    """§2.5.5: close mid-way ≠ onboarded; Skip-with-record is
    the only other onboarded path; resume lands on the first
    incomplete step; the brain choice survives a close."""

    @classmethod
    def setUpClass(cls):
        cls.app = _QA.instance() or _QA([])

    def _dialog(self, **kwargs):
        dlg = OnboardingDialog(**kwargs)
        self.addCleanup(dlg.deleteLater)
        return dlg

    def test_close_mid_way_reopens_at_first_incomplete_step(self):
        dlg = self._dialog()
        # Walk to Step 2 without triggering downloads (a direct
        # show + _sync_nav marks hello done, like leaving it).
        dlg.pages.setCurrentWidget(dlg._signin_page)
        dlg._sync_nav()
        self.assertEqual(dlg._progress.state("hello"), "done")
        self.assertEqual(dlg._progress.resume_stage(), "signin")
        dlg.close()
        _QA.processEvents()
        self.assertEqual(dlg.result(), _QDialog.Rejected)
        self.assertFalse(getattr(dlg, "_skip_recorded", False))
        # The dialog never sets onboarded itself.
        self.assertIsNone(self._qs.value("onboarded"))
        # The brain choice survived the close.
        self.assertEqual(
            self._qs.value("setup/brain_choice"), "both")
        # A fresh dialog resumes at the first incomplete step.
        resumed = self._dialog()
        self.assertEqual(resumed._progress.resume_stage(), "signin")
        self.assertIs(resumed.pages.currentWidget(),
                      resumed._signin_page)

    def test_close_on_step_one_resumes_at_hello(self):
        dlg = self._dialog()
        dlg.close()
        _QA.processEvents()
        self.assertEqual(dlg.result(), _QDialog.Rejected)
        self.assertIsNone(self._qs.value("onboarded"))
        resumed = self._dialog()
        self.assertEqual(resumed._progress.resume_stage(), "hello")
        self.assertIs(resumed.pages.currentWidget(),
                      resumed._hello_page)

    def test_brain_choice_survives_a_close_choice_only(self):
        dlg = self._dialog(choice_only=True)
        dlg._select_choice("local")
        dlg.close()
        _QA.processEvents()
        self.assertEqual(dlg.result(), _QDialog.Rejected)
        self.assertEqual(
            self._qs.value("setup/brain_choice"), "local")
        # Reopening the choice shows the stored one picked.
        reopened = OnboardingDialog(choice_only=True,
                                    initial_choice="local")
        self.addCleanup(reopened.deleteLater)
        self.assertEqual(reopened.brain_choice, "local")

    def test_skip_setup_records_and_exits_without_onboarding(self):
        dlg = self._dialog()
        dlg.btn_skip.click()
        _QA.processEvents()
        self.assertEqual(dlg.result(), _QDialog.Rejected)
        self.assertTrue(getattr(dlg, "_skip_recorded", False))
        # The choice is kept; the dialog itself never sets
        # onboarded (the shell does, on the skip record).
        self.assertEqual(
            self._qs.value("setup/brain_choice"), "both")
        self.assertIsNone(self._qs.value("onboarded"))
        # Nothing was marked done — the wizard would resume at
        # hello if onboarded were ever unset again.
        self.assertEqual(dlg._progress.resume_stage(), "hello")

    def test_choice_only_skip_saves_nothing(self):
        dlg = self._dialog(choice_only=True)
        dlg._select_choice("cloud")
        dlg.btn_skip.click()
        _QA.processEvents()
        self.assertEqual(dlg.result(), _QDialog.Rejected)
        self.assertFalse(getattr(dlg, "_skip_recorded", False))
        self.assertIsNone(self._qs.value("setup/brain_choice"))

    def test_finish_marks_all_steps_done(self):
        # Phase 4: Finish is the mic page now (the last
        # applicable page) — there is no Done page to finish
        # from. The three wizard steps mark done; the first
        # task must NOT (§2.6: the Done record is set only by
        # a verified first-task success on Home, never by
        # wizard navigation).
        dlg = self._dialog()
        with mock.patch(
                "gui.onboarding_flow.set_preferred_language"):
            dlg.pages.setCurrentWidget(dlg._mic_page)
            dlg._sync_nav()
            self.assertEqual(dlg.btn_next.text(), "Finish")
            dlg.btn_next.click()
        _QA.processEvents()
        self.assertEqual(dlg.result(), _QDialog.Accepted)
        for stage in ("hello", "signin", "voice"):
            self.assertEqual(dlg._progress.state(stage), "done",
                             stage)
        self.assertIsNone(dlg._progress.resume_stage())
        self.assertEqual(dlg._progress.state("first_task"), "open")
        self.assertIsNone(
            self._qs.value("firstrun/stage/first_task"))
        self.assertEqual(
            self._qs.value("setup/brain_choice"), "both")
        # The shell's finished condition reads the dialog's own
        # stages — it holds here, so _run_onboarding would set
        # onboarded (proven at the shell level below).
        self.assertTrue(all(
            dlg._progress.state(n) == "done"
            for n in dlg._progress.stages))

    def test_finish_persists_the_voice_pick(self):
        # Phase 2 coordinator integration fix (L-12): the Finish
        # branch must call _persist_voice_choice() — the helper
        # alone is dormant. Phase 4: Finish is the mic page now,
        # not the old Done page. Finish with a voice checked and
        # the pick must reach save_env_setting("VOICE_NAME", ...)
        # in .env, not just config.voice_name in-process.
        dlg = self._dialog()
        radios = list(getattr(dlg, "ob_voice_buttons", []) or [])
        self.assertTrue(radios, "voice page built no radios")
        picked = radios[0].text()
        radios[0].setChecked(True)
        with mock.patch(
                "gui.onboarding_flow.set_preferred_language"):
            dlg.pages.setCurrentWidget(dlg._mic_page)
            dlg._sync_nav()
            dlg.btn_next.click()
        _QA.processEvents()
        self.assertEqual(dlg.result(), _QDialog.Accepted)
        self.assertIn(
            mock.call("VOICE_NAME", picked),
            self._save_mock.call_args_list)
        self.assertEqual(self._cfg.voice_name, picked)


@unittest.skipUnless(_QT, "Qt unavailable")
class SigninSkipTests(_ShellMixin):
    """The visible "Continue without signing in" button — one
    press, decline recorded, consequence stated. Continue alone
    never advances an unsigned user (no double-press)."""

    @classmethod
    def setUpClass(cls):
        cls.app = _QA.instance() or _QA([])

    def _dialog(self, **kwargs):
        dlg = OnboardingDialog(**kwargs)
        self.addCleanup(dlg.deleteLater)
        return dlg

    def _on_signin(self, dlg):
        dlg.pages.setCurrentWidget(dlg._signin_page)
        dlg._sync_nav()
        return dlg

    def test_continue_alone_never_advances_unsigned(self):
        dlg = self._on_signin(self._dialog())
        self.assertFalse(dlg._advance_from_signin_page())
        self.assertFalse(dlg._advance_from_signin_page())
        self.assertIs(dlg.pages.currentWidget(), dlg._signin_page)

    def test_skip_button_advances_and_records_the_decline(self):
        dlg = self._on_signin(self._dialog())
        self.assertFalse(dlg.ob_btn_signin_skip.isHidden())
        dlg.ob_btn_signin_skip.click()
        _QA.processEvents()
        self.assertIs(dlg.pages.currentWidget(), dlg._mic_page)
        self.assertIn("google", self._declines())

    def test_advance_without_signin_is_the_named_path(self):
        # The flow-side method slice B's button calls: one press
        # records the decline, states the consequence, advances.
        dlg = self._on_signin(self._dialog())
        dlg._advance_without_signin()
        _QA.processEvents()
        self.assertIs(dlg.pages.currentWidget(), dlg._mic_page)
        self.assertIn("google", self._declines())
        self.assertIn("Continuing without signing in",
                      dlg.ob_signin_status.text())
        self.assertIn("on this PC", dlg.ob_signin_status.text())


@unittest.skipUnless(_QT, "Qt unavailable")
class D1GateTests(_ShellMixin):
    """The D1 presentational gate: default True (test users can
    sign in); False shows "coming soon" instead of a real
    Google consent. No OAuth code is touched."""

    @classmethod
    def setUpClass(cls):
        cls.app = _QA.instance() or _QA([])

    def _dialog(self, **kwargs):
        dlg = OnboardingDialog(**kwargs)
        self.addCleanup(dlg.deleteLater)
        return dlg

    def test_flag_defaults_true_and_reader_agrees(self):
        dlg = self._dialog()
        self.assertTrue(dlg._google_signin_available)
        self.assertTrue(dlg._google_signin_is_available())

    def test_flag_false_shows_coming_soon_not_consent(self):
        dlg = self._dialog()
        from voice_assistant.core.gui_facade import (
            gemini_oauth as _oauth)
        from voice_assistant.core.gui_facade import (
            google_signin as _signin)
        with mock.patch.object(_oauth, "is_signed_in",
                               return_value=False), \
            mock.patch.object(_signin, "client_available",
                              return_value=True):
            dlg._google_signin_available = False
            self.assertFalse(dlg._google_signin_is_available())
            dlg._refresh_signin_page()
            self.assertFalse(dlg.ob_btn_signin.isHidden())
            self.assertFalse(dlg.ob_btn_signin.isEnabled())
            self.assertEqual(dlg.ob_btn_signin.text(),
                             "Google sign-in — coming soon")
            self.assertIn("coming soon",
                          dlg.ob_signin_status.text())
            # The way on without signing in stays live.
            self.assertFalse(dlg.ob_btn_signin_skip.isHidden())
            # And the click itself never opens a consent while
            # the gate is shut.
            dlg.ob_btn_signin.click()
            self.assertFalse(
                getattr(dlg, "_ob_signin_running", False))


# ------------------------------------------------------------- shell rule
class _FakeSignal:
    def __init__(self):
        self._slots = []

    def connect(self, slot):
        self._slots.append(slot)


class _FakeProgress:
    def __init__(self, stages, states):
        self.stages = tuple(stages)
        self._states = dict(states)

    def state(self, name):
        return self._states.get(name, "open")

    def summary(self):
        return {name: self.state(name) for name in self.stages}

    def mark_done(self, name):
        if name in self.stages:
            self._states[name] = "done"

    def skip_stage(self, name):
        if name in self.stages:
            self._states[name] = "skipped"


class _FakeDialog:
    """Stands in for OnboardingDialog in the shell tests: a
    canned exec() result, a canned progress, the skip record."""

    def __init__(self, result, stages, states, skip_recorded=False):
        self._result = result
        self._skip_recorded = skip_recorded
        self._progress = _FakeProgress(stages, states)
        self.open_permissions_requested = _FakeSignal()
        self.finished = _FakeSignal()

    def deleteLater(self):
        pass

    def exec(self):
        return self._result

    def _first_page_of_step(self, step):
        return None


@unittest.skipUnless(_QT, "Qt unavailable")
class ShellOnboardedRuleTests(_ShellMixin):
    """window_shell_onboarding._run_onboarding sets onboarded
    only on Finish or explicit Skip-with-record — never on a
    window-X close. Driven through the real mixin method on a
    bare namespace (no MainWindow): the Terms gate is mocked
    open, the dialog is faked, and the first-open prompt /
    coach marks are stubbed so nothing blocks offscreen."""

    @classmethod
    def setUpClass(cls):
        cls.app = _QA.instance() or _QA([])

    def _run(self, fake):
        import types as _t

        from gui.window_shell_onboarding import (
            ShellOnboardingMixin as _Mixin)

        class _FakeCombo:
            def setCurrentText(self, _text):
                return None

            def findData(self, _data):
                return -1

            def setCurrentIndex(self, _idx):
                return None

        class _FakeLabel:
            def setText(self, _text):
                return None

        ns = _t.SimpleNamespace()
        ns.settings = self._qs
        ns._first_open_calls = []
        ns._coach_calls = []
        ns._run_first_open_prompt = lambda: \
            ns._first_open_calls.append(True)
        ns._run_g_coach_marks = lambda: \
            ns._coach_calls.append(True)
        # _run_onboarding re-syncs the main window's widgets
        # after the dialog closes (unguarded for the combos);
        # the stubs stand in for them.
        ns.combo_voice = _FakeCombo()
        ns.combo_brain_engine = _FakeCombo()
        ns.combo_language = _FakeCombo()
        ns.home_greeting = _FakeLabel()
        ns._brain_engine = lambda: "gemini"
        ns._sync_think_card = lambda: None
        ns._maybe_auto_provision = lambda: None
        ns._refresh_setup_banner = lambda: None
        ns._apply_kokoro_voice = lambda _v: None
        ns._apply_appearance = lambda: None
        ns._apply_theme_to_orb = lambda: None
        ns._refresh_setup_cards = lambda: None
        ns._maybe_show_mini_orb = lambda: None
        with mock.patch(
                "gui.window_shell_onboarding.OnboardingDialog",
                lambda *a, **k: fake), \
            mock.patch(
                "voice_assistant.core.terms.may_proceed",
                return_value=True):
            _Mixin._run_onboarding(ns)
        return ns

    def test_finish_sets_onboarded(self):
        # Phase 4: the finished store is the 3-step one —
        # hello/signin/voice, all done by Finish on the mic
        # page. first_task is not a wizard stage any more
        # (§2.6): it is never part of the finished check.
        fake = _FakeDialog(
            _QDialog.Accepted,
            ("hello", "signin", "voice"),
            {s: "done" for s in
             ("hello", "signin", "voice")})
        ns = self._run(fake)
        self.assertTrue(self._qs.value("onboarded"))
        self.assertEqual(len(ns._first_open_calls), 1)
        self.assertEqual(len(ns._coach_calls), 1)

    def test_skip_with_record_sets_onboarded_without_prompt(self):
        fake = _FakeDialog(
            _QDialog.Rejected,
            ("hello", "signin", "voice"),
            {"hello": "done", "signin": "open",
             "voice": "open"},
            skip_recorded=True)
        ns = self._run(fake)
        self.assertTrue(self._qs.value("onboarded"))
        # A skip is not a finished first run: no first-open
        # prompt, no coach marks.
        self.assertEqual(ns._first_open_calls, [])
        self.assertEqual(ns._coach_calls, [])

    def test_close_without_record_leaves_onboarded_unset(self):
        fake = _FakeDialog(
            _QDialog.Rejected,
            ("hello", "signin", "voice"),
            {"hello": "done", "signin": "open",
             "voice": "open"},
            skip_recorded=False)
        ns = self._run(fake)
        self.assertIsNone(self._qs.value("onboarded"))
        self.assertEqual(ns._first_open_calls, [])
        self.assertEqual(ns._coach_calls, [])

    def test_accept_without_finished_stages_is_not_a_finish(self):
        # B6: the dialog can accept without finishing (the mic
        # row's "Open Settings → Permissions" press) — that
        # accept must not set onboarded.
        fake = _FakeDialog(
            _QDialog.Accepted,
            ("hello", "signin", "voice"),
            {"hello": "done", "signin": "open",
             "voice": "open"})
        ns = self._run(fake)
        self.assertIsNone(self._qs.value("onboarded"))
        self.assertEqual(ns._first_open_calls, [])
        self.assertEqual(ns._coach_calls, [])


if __name__ == "__main__":
    unittest.main()
