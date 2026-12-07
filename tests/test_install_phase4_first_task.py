"""Installer Phase 4, slice A — guided first task + Done moment.

Covers gui/firstrun_g.py (the Done record: FirstRunProgress
"first_task", set on verified success only), gui/window_home_hud.py
(Home's OWN first-task chip, the Done-moment card, the refresh
that records Done on the user's Yes), and gui/onboarding_pages.py
(the Done page's removal + the Wave-9 proof-widget check).

Harness mirrors tests/test_install_phase3_degradation.py: the
sounddevice stub (the lab has no PortAudio), the
voice_assistant.* alias, and offscreen Qt. No data/ guard is
needed here — nothing in this file scans data/: every live read
(QSettings, the I4 chain, can_serve) is injected through the
refresh method's seams, and the Done store is a plain dict.

What the gates pin, per the slice brief:

- first-task funnel test: the chip sends "Open Notepad and type
  my name" through the existing typed-chat send, and the Yes
  answer on the visible result records Done and shows the Done
  moment (orb flare, one line, "Start talking").
- skip-and-card-persists: doing nothing leaves the card up and
  records nothing.
- Done-recorded-only-on-success: navigation alone, dismiss, and
  "not quite" never set Done.

daily_count.py is deliberately NOT covered here: its
first-voice-success marker (core/funnel/tools_registry_helpers.py
writes "voice_task | success" when a voice turn succeeds) gates
the morning nudge, a different flag from the Done record — the
slice verified no wiring is needed and touches nothing there.
"""

import os
import pathlib
import sys
import types as _types_mod
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Lab has no PortAudio: stub sounddevice.
try:
    import sounddevice  # noqa: F401
except Exception:  # noqa: BLE001 — lab has no PortAudio
    _fake_sd = _types_mod.ModuleType("sounddevice")
    sys.modules["sounddevice"] = _fake_sd

try:
    from PySide6.QtWidgets import (  # noqa: E402
        QApplication as _QA,
        QFrame as _QFrame,
        QLabel as _QLabel,
        QLineEdit as _QLineEdit,
        QPushButton as _QPushButton,
        QVBoxLayout as _QVBoxLayout,
        QWidget as _QWidget,
    )
    _QT = True
except Exception:  # noqa: BLE001 — sys interpreter has no Qt
    _QA = None
    _QT = False

_APP = None
_VA_SNAPSHOT = None
PagesMixin = None
HomeHudMixin = None
_hud = None
_firstrun = None


def setUpModule():
    """The voice_assistant.* alias, then the GUI imports (the
    mixin methods are exercised unbound on a stub window — no
    MainWindow is ever constructed here)."""
    global _APP, _VA_SNAPSHOT, _QT, PagesMixin, HomeHudMixin, _hud, _firstrun
    _VA_SNAPSHOT = {k: v for k, v in sys.modules.items()
                    if k == "voice_assistant"
                    or k.startswith("voice_assistant.")}
    # firstrun_g needs no Qt (its Qt import is guarded), so it
    # is imported even when Qt is absent.
    try:
        from gui import firstrun_g as _fr  # noqa: E402
        _firstrun = _fr
    except Exception:  # noqa: BLE001 — Done-record tests skip
        pass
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
        from gui.onboarding_pages import (  # noqa: E402
            PagesMixin as _PM)
        from gui import window_home_hud as _hud_mod  # noqa: E402
        PagesMixin = _PM
        HomeHudMixin = _hud_mod.HomeHudMixin
        _hud = _hud_mod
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


def _fb(answer, task="open Notepad and type my name"):
    """One first-run-feedback chain row (newest-first order is
    the caller's list order). The recorded task is lowercase —
    the production writer stores "open Notepad and type my
    name" — so this also pins the case-insensitive match."""
    return {"data": {"answer": answer, "task": task}}


def _needs_gui(test):
    if _hud is None or HomeHudMixin is None:
        test.skipTest("window_home_hud did not import in this cell")
    return test


# ------------------------------------------------------------ Done record
class DoneRecordTests(unittest.TestCase):
    """gui/firstrun_g.py: the §2.6 Done record."""

    def setUp(self):
        super().setUp()
        if _firstrun is None:
            self.skipTest("firstrun_g did not import in this cell")

    def test_fresh_store_is_not_done(self):
        self.assertFalse(_firstrun.is_first_task_done({}))

    def test_record_without_verification_writes_nothing(self):
        store = {}
        self.assertFalse(
            _firstrun.record_first_task_done(store, verified=False))
        self.assertFalse(_firstrun.is_first_task_done(store))
        self.assertNotIn("firstrun/stage/first_task", store)

    def test_record_with_verification_sets_done(self):
        store = {}
        self.assertTrue(
            _firstrun.record_first_task_done(store, verified=True))
        self.assertTrue(_firstrun.is_first_task_done(store))
        self.assertEqual(store["firstrun/stage/first_task"], "done")

    def test_record_is_idempotent(self):
        store = {}
        _firstrun.record_first_task_done(store, verified=True)
        self.assertTrue(
            _firstrun.record_first_task_done(store, verified=True))
        self.assertTrue(_firstrun.is_first_task_done(store))

    def test_other_stages_do_not_set_first_task(self):
        store = {}
        progress = _firstrun.FirstRunProgress(
            store, _firstrun.FIRST_RUN_STEP_IDS)
        for stage in ("hello", "signin", "voice"):
            progress.mark_done(stage)
        self.assertFalse(_firstrun.is_first_task_done(store))
        self.assertEqual(progress.resume_stage(), "first_task")

    def test_resume_after_done_is_complete(self):
        store = {}
        progress = _firstrun.FirstRunProgress(
            store, _firstrun.FIRST_RUN_STEP_IDS)
        for stage in ("hello", "signin", "voice"):
            progress.mark_done(stage)
        self.assertEqual(progress.resume_stage(), "first_task")
        _firstrun.record_first_task_done(store, verified=True)
        self.assertIsNone(progress.resume_stage())
        self.assertTrue(progress.is_complete())

    def test_skipped_stage_is_not_done(self):
        store = {"firstrun/stage/first_task": "skipped"}
        self.assertFalse(_firstrun.is_first_task_done(store))
        self.assertFalse(
            _firstrun.record_first_task_done(store, verified=False))
        self.assertEqual(store["firstrun/stage/first_task"], "skipped")


# ------------------------------------------------------------ I4 answers
class LatestAnswerTests(unittest.TestCase):
    """window_home_hud.latest_first_run_answer: the Yes that
    records Done is the user's answer on the visible result."""

    def setUp(self):
        super().setUp()
        if _hud is None:
            self.skipTest("window_home_hud did not import in this cell")

    def test_no_entries_is_none(self):
        self.assertIsNone(_hud.latest_first_run_answer([]))
        self.assertIsNone(_hud.latest_first_run_answer(None))

    def test_yes_answer(self):
        self.assertEqual(
            _hud.latest_first_run_answer([_fb("yes")]), "yes")

    def test_not_quite_answer(self):
        self.assertEqual(
            _hud.latest_first_run_answer([_fb("not_quite")]),
            "not_quite")

    def test_another_task_never_counts(self):
        self.assertIsNone(_hud.latest_first_run_answer(
            [_fb("yes", task="open Calculator")]))

    def test_newest_answer_wins(self):
        self.assertEqual(
            _hud.latest_first_run_answer(
                [_fb("yes"), _fb("not_quite")]), "yes")
        self.assertEqual(
            _hud.latest_first_run_answer(
                [_fb("not_quite"), _fb("yes")]), "not_quite")

    def test_unrecognised_answer_is_not_a_yes(self):
        self.assertEqual(
            _hud.latest_first_run_answer([_fb("maybe")]), "not_quite")
        self.assertEqual(
            _hud.latest_first_run_answer([_fb("")]), "not_quite")

    def test_malformed_entries_never_raise(self):
        self.assertIsNone(_hud.latest_first_run_answer(
            [None, "junk", {}, {"data": None}, {"answer": "yes"}]))


# ------------------------------------------------------------ pure state
class FirstTaskHomeStateTests(unittest.TestCase):
    """window_home_hud.first_task_home_state: visibility + copy."""

    def setUp(self):
        super().setUp()
        if _hud is None:
            self.skipTest("window_home_hud did not import in this cell")

    def test_fresh_onboarded_user_sees_the_card(self):
        state = _hud.first_task_home_state(
            onboarded=True, guided_done=False, done=False,
            can_serve=True)
        self.assertTrue(state["show_task_card"])
        self.assertFalse(state["show_done_moment"])
        self.assertIn("Open Notepad and type my name",
                      state["task_body"])

    def test_not_onboarded_shows_nothing(self):
        state = _hud.first_task_home_state(
            onboarded=False, guided_done=False, done=False,
            can_serve=True)
        self.assertFalse(state["show_task_card"])
        self.assertFalse(state["show_done_moment"])

    def test_dismissed_shows_nothing_and_is_not_done(self):
        state = _hud.first_task_home_state(
            onboarded=True, guided_done=True, done=False,
            can_serve=True)
        self.assertFalse(state["show_task_card"])
        self.assertFalse(state["show_done_moment"])

    def test_done_shows_the_moment_not_the_card(self):
        state = _hud.first_task_home_state(
            onboarded=True, guided_done=True, done=True,
            can_serve=True)
        self.assertFalse(state["show_task_card"])
        self.assertTrue(state["show_done_moment"])

    def test_cannot_serve_says_so_honestly(self):
        reason = ("gemini engine: no API key is configured and not "
                  "signed in with Google")
        state = _hud.first_task_home_state(
            onboarded=True, guided_done=False, done=False,
            can_serve=False, serve_reason=reason)
        self.assertTrue(state["show_task_card"])
        self.assertFalse(state["show_done_moment"])
        self.assertIn(reason, state["task_body"])
        self.assertIn("Settings", state["task_body"])
        self.assertNotIn("Open Notepad and type my name",
                         state["task_body"])

    def test_unknown_serve_makes_no_claim(self):
        state = _hud.first_task_home_state(
            onboarded=True, guided_done=False, done=False,
            can_serve=None)
        self.assertTrue(state["show_task_card"])
        self.assertIn("Open Notepad and type my name",
                      state["task_body"])
        self.assertNotIn("Not ready yet", state["task_body"])


# ------------------------------------------------------------ Done page
class DonePageRemovalTests(unittest.TestCase):
    """gui/onboarding_pages.py: the Done page is gone from the
    wizard (the Done moment lives on Home now)."""

    def test_done_page_builder_is_gone(self):
        if PagesMixin is None:
            self.skipTest("onboarding_pages did not import")
        self.assertFalse(hasattr(PagesMixin, "_page_done"))

    def test_no_proof_widget_remnant_and_mic_peak_stays(self):
        # The Wave-9 proof widget was already absent from the
        # Done page (P5 removed it — Phase 2 log §2): the
        # removal must not resurrect it, and the mic-page
        # _w9_mic_peak counter is evidence collection, not a
        # widget, and must survive (it is not on the Done page).
        source = (ROOT / "gui" / "onboarding_pages.py").read_text(
            encoding="utf-8")
        self.assertNotIn("def _page_done", source)
        self.assertIn("_w9_mic_peak", source)

    def test_chat_suggestion_chips_stay_on_chat(self):
        # Home gets its OWN first-task chip (in window_home_hud);
        # the three Chat-page suggestion chips are not moved.
        chat = (ROOT / "gui" / "window_chat_nav.py").read_text(
            encoding="utf-8")
        self.assertIn("_refresh_chip_row", chat)
        self.assertIn("chipSuggest", chat)
        hud = (ROOT / "gui" / "window_home_hud.py").read_text(
            encoding="utf-8")
        self.assertIn("FIRST_TASK_COMMAND", hud)


# ------------------------------------------------------------ Qt harness
class _FakeOrb:
    """The Home orb stand-in: records flares and state writes.
    The Done moment must flare (full glow) and must NEVER
    rewrite the orb's state — the state belongs to the live
    session."""

    def __init__(self):
        self.flares = 0
        self.states = []

    def ack_flare(self):
        self.flares += 1

    def set_state(self, state):
        self.states.append(state)


class _StubBase:
    """Mimics the base _refresh_setup_cards
    (window_shell_assistant): the task card hides while the
    Phase 18 guided_task_done flag is set."""

    def _refresh_setup_cards(self):
        self.base_refresh_called = True
        card = getattr(self, "first_task_card", None)
        if card is not None:
            card.setVisible(
                not bool(getattr(self, "_stub_guided_done", False)))


def _make_stub_home_class():
    """Build the stub Home class lazily (HomeHudMixin is bound
    in setUpModule, after this module imports). Minimal Home
    stand-in: the real first-task card (Phase 18 shape) + a
    real Done card, fake orb/connect/composer. The mixin methods
    run unbound on it — no MainWindow."""

    class _StubHome(HomeHudMixin):
        def __init__(self):
            self.width_value = 1280
            self.sent_commands = []
            self.connect_clicks = 0
            self._connected = False
            self._stub_guided_done = False
            self.first_task_card = _QFrame()
            lay = _QVBoxLayout(self.first_task_card)
            lay.setContentsMargins(16, 12, 16, 12)
            lay.setSpacing(4)
            lay.addWidget(_QLabel("Try your first task"))
            self._first_task_body = _QLabel(
                "Ask VYUK to open Notepad and type your name \u2014 say "
                "it out loud, or tap Try it.")
            self._first_task_body.setWordWrap(True)
            lay.addWidget(self._first_task_body)
            lay.addWidget(_QWidget())  # Try it / Not now row
            lay.addWidget(_QWidget())  # examples row
            self._first_task_ask_row = _QWidget()
            lay.addWidget(self._first_task_ask_row)
            self.visualizer = _FakeOrb()
            self.btn_connect = _QPushButton("Connect")
            self.btn_connect.clicked.connect(self._record_connect_click)
            self.input_cmd = _QLineEdit()
            self._stage = _QWidget()
            self._stage_layout = _QVBoxLayout(self._stage)
            self._build_first_task_done_card(
                self._stage, self._stage_layout,
                {"surface_2": "#0C1D28", "text": "#E8F4F8",
                 "text_muted": "#8AA5B1"})

        def width(self):  # noqa: D102 — the narrow-tier rule reads this
            return self.width_value

        def _send_home_command(self, text):
            self.sent_commands.append(text)

        def _record_connect_click(self):
            self.connect_clicks += 1

    return _StubHome


@unittest.skipUnless(_QT, "PySide6 is required for the Home tests")
class HomeFirstTaskQtTests(unittest.TestCase):
    """The Home card, chip, Done moment, and refresh — Qt,
    offscreen, on the stub window."""

    def setUp(self):
        super().setUp()
        if _hud is None or HomeHudMixin is None:
            self.skipTest("window_home_hud did not import")
        self.stub = _make_stub_home_class()()

    def _refresh(self, stub=None, **seams):
        stub = stub if stub is not None else self.stub
        stub._refresh_first_task_done(
            _feedback_entries=seams.get("entries", []),
            _done_store=seams.get("store", {}),
            _guided_done=seams.get("guided_done", False),
            _onboarded=seams.get("onboarded", True),
            _can_serve=seams.get("can_serve", (True, "")))

    def test_chip_is_inserted_once_with_the_command(self):
        self.stub._ensure_first_task_chip()
        self.stub._ensure_first_task_chip()
        lay = self.stub.first_task_card.layout()
        chips = [lay.itemAt(i).widget() for i in range(lay.count())]
        chips = [w for w in chips
                 if isinstance(w, _QPushButton)
                 and w.text() == _hud.FIRST_TASK_COMMAND]
        self.assertEqual(len(chips), 1)
        self.assertEqual(lay.itemAt(2).widget(), chips[0])

    def test_chip_click_sends_the_command_through_the_funnel(self):
        self.stub._ensure_first_task_chip()
        lay = self.stub.first_task_card.layout()
        chip = lay.itemAt(2).widget()
        chip.click()
        self.assertEqual(self.stub.sent_commands,
                         [_hud.FIRST_TASK_COMMAND])

    def test_funnel_yes_records_done_and_shows_moment(self):
        # The funnel gate, end to end on the stub: the chip sends
        # the command, the Yes answer on the visible result
        # records Done, the Done moment shows, the orb flares
        # without its state being rewritten.
        self.stub._ensure_first_task_chip()
        lay = self.stub.first_task_card.layout()
        lay.itemAt(2).widget().click()
        self.assertEqual(self.stub.sent_commands,
                         [_hud.FIRST_TASK_COMMAND])
        store = {}
        self.stub._stub_guided_done = True
        self._refresh(entries=[_fb("yes")], store=store,
                      guided_done=True)
        self.assertEqual(store.get("firstrun/stage/first_task"), "done")
        self.assertFalse(self.stub.first_task_done_card.isHidden())
        self.assertEqual(self.stub.visualizer.flares, 1)
        self.assertEqual(self.stub.visualizer.states, [])
        self.assertEqual(self.stub._first_task_body.text(),
                         _hud.FIRST_TASK_BODY_READY)

    def test_second_refresh_keeps_moment_without_reflaring(self):
        store = {}
        self.stub._stub_guided_done = True
        self._refresh(entries=[_fb("yes")], store=store,
                      guided_done=True)
        self.assertFalse(self.stub.first_task_done_card.isHidden())
        self._refresh(entries=[_fb("yes")], store=store,
                      guided_done=True)
        self.assertFalse(self.stub.first_task_done_card.isHidden())
        self.assertEqual(self.stub.visualizer.flares, 1)

    def test_start_talking_presses_connect_and_ends_moment(self):
        store = {}
        self.stub._stub_guided_done = True
        self._refresh(entries=[_fb("yes")], store=store,
                      guided_done=True)
        self.assertFalse(self.stub.first_task_done_card.isHidden())
        with mock.patch.object(
                HomeHudMixin, "_first_task_is_connected",
                lambda self: False):
            self.stub._first_task_done_btn.click()
        self.assertEqual(self.stub.connect_clicks, 1)
        self.assertTrue(self.stub.first_task_done_card.isHidden())
        self.assertEqual(store.get("firstrun/stage/first_task"), "done")
        self._refresh(entries=[_fb("yes")], store=store,
                      guided_done=True)
        self.assertTrue(self.stub.first_task_done_card.isHidden())

    def test_start_talking_does_not_press_connect_when_connected(self):
        store = {}
        self.stub._stub_guided_done = True
        self._refresh(entries=[_fb("yes")], store=store,
                      guided_done=True)
        with mock.patch.object(
                HomeHudMixin, "_first_task_is_connected",
                lambda self: True):
            self.stub._first_task_done_btn.click()
        self.assertEqual(self.stub.connect_clicks, 0)
        self.assertTrue(self.stub.first_task_done_card.isHidden())

    def test_skip_keeps_card_and_records_nothing(self):
        store = {}
        self.stub.first_task_card.setVisible(True)
        self._refresh(entries=[], store=store, guided_done=False)
        self.assertNotIn("firstrun/stage/first_task", store)
        self.assertTrue(self.stub.first_task_done_card.isHidden())
        self.assertEqual(self.stub._first_task_body.text(),
                         _hud.FIRST_TASK_BODY_READY)

    def test_navigation_alone_records_nothing(self):
        store = {}
        self._refresh(entries=[], store=store, guided_done=False)
        self._refresh(entries=[_fb("yes", task="open Calculator")],
                      store=store, guided_done=False)
        self._refresh(entries=[], store=store, guided_done=False)
        self.assertNotIn("firstrun/stage/first_task", store)
        self.assertTrue(self.stub.first_task_done_card.isHidden())
        self.assertEqual(self.stub.visualizer.flares, 0)

    def test_dismiss_records_nothing_and_hides_card(self):
        store = {}
        self._refresh(entries=[], store=store, guided_done=True)
        self.assertNotIn("firstrun/stage/first_task", store)
        self.assertTrue(self.stub.first_task_done_card.isHidden())
        self.assertEqual(self.stub.visualizer.flares, 0)

    def test_not_quite_records_nothing(self):
        store = {}
        self._refresh(entries=[_fb("not_quite")], store=store,
                      guided_done=True)
        self.assertNotIn("firstrun/stage/first_task", store)
        self.assertTrue(self.stub.first_task_done_card.isHidden())
        self.assertEqual(self.stub.visualizer.flares, 0)

    def test_cannot_serve_says_so_honestly(self):
        store = {}
        reason = ("gemini engine: no API key is configured and not "
                  "signed in with Google")
        self._refresh(entries=[], store=store, guided_done=False,
                      can_serve=(False, reason))
        self.assertNotIn("firstrun/stage/first_task", store)
        self.assertIn(reason, self.stub._first_task_body.text())
        self.assertIn("Settings", self.stub._first_task_body.text())
        self.assertTrue(self.stub.first_task_done_card.isHidden())
        self.stub._ensure_first_task_chip()
        self.assertIsNotNone(
            getattr(self.stub, "_first_task_chip", None))

    def test_done_already_recorded_shows_no_moment(self):
        store = {"firstrun/stage/first_task": "done"}
        self._refresh(entries=[], store=store, guided_done=True)
        self.assertTrue(self.stub.first_task_done_card.isHidden())
        self.assertEqual(self.stub.visualizer.flares, 0)

    def test_done_card_builder(self):
        stage = _QWidget()
        layout = _QVBoxLayout(stage)
        stub = _types_mod.SimpleNamespace(
            _on_first_task_done_start=lambda: None)
        HomeHudMixin._build_first_task_done_card(
            stub, stage, layout,
            {"surface_2": "#0C1D28", "text": "#E8F4F8",
             "text_muted": "#8AA5B1"})
        card = stub.first_task_done_card
        self.assertEqual(card.objectName(), "firstTaskDoneCard")
        self.assertTrue(card.isHidden())
        self.assertEqual(stub._first_task_done_line.text(),
                         _hud.FIRST_TASK_DONE_LINE)
        self.assertEqual(stub._first_task_done_btn.text(),
                         "Start talking")

    def test_override_calls_base_and_refresh_and_narrow_hides(self):
        class _OverrideHarness(HomeHudMixin, _StubBase):
            pass

        harness = _OverrideHarness()
        harness.first_task_card = _QFrame()
        harness.first_task_done_card = _QFrame()
        harness.first_task_done_card.setVisible(True)
        harness.width = lambda: 1280
        with mock.patch.object(
                HomeHudMixin, "_refresh_first_task_done",
                autospec=True) as recorded:
            harness._refresh_setup_cards()
        self.assertTrue(getattr(harness, "base_refresh_called", False))
        recorded.assert_called_once()
        self.assertFalse(harness.first_task_done_card.isHidden())
        harness.width = lambda: 640
        with mock.patch.object(
                HomeHudMixin, "_refresh_first_task_done",
                autospec=True):
            harness._refresh_setup_cards()
        self.assertTrue(harness.first_task_done_card.isHidden())


if __name__ == "__main__":
    unittest.main()
