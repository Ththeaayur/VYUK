"""Installer Phase 4, slice B — the small honest surfaces (I1/I3/I4).

* I1 — first-run crash dialog: plain-language, "send report /
  start fresh", opt-in report only. The export path is REUSED
  (``HudDialog.pick_file`` + ``export_frozen_report`` — verified,
  not rebuilt); what is new is the first-run surfacing: the
  unclean-exit marker (a first run that vanishes leaves no
  opt-in signature, so the marker is the only record it leaves)
  and the Start fresh choice.
* I3 — in-app Help entry: the Settings About card gains "Get
  help", opening the support page with the real app version
  prefilled (``core/support_link``).
* I4 — "Did it do what you asked?": one question, once, after
  the first task — never during it, never before any task, never
  twice. The reveal rides the Home refresh after the milestone
  lands; Try alone never shows it.

Harness notes (Phase 2/3 hazards, do not repeat): the
``voice_assistant.*`` alias loads SECOND copies of the core
modules, so GUI code reads the VA copy — milestone overrides
and crash-dialog patches below are applied to the VA copy the
GUI consults, and core-logic tests use injected inputs (never
the real ``data/`` dir, which holds a 2.38 GB GGUF ``.part``
that must never be copied, deleted, or committed). No suite
here navigates the real dialog past hello/choice. QSettings
priors are saved and restored per test (the Phase 18 pattern).
"""

import os
import pathlib
import sys
import tempfile
import types as _types_mod
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

TREE = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TREE))
if str(TREE.parent) not in sys.path:
    sys.path.insert(0, str(TREE.parent))

# Synthesise the voice_assistant package alias (F2 shape) BEFORE
# any voice_assistant.* import.
if "voice_assistant" not in sys.modules:
    _pkg = _types_mod.ModuleType("voice_assistant")
    _pkg.__path__ = [str(TREE)]
    sys.modules["voice_assistant"] = _pkg
if "voice_assistant.core" not in sys.modules:
    _core = _types_mod.ModuleType("voice_assistant.core")
    _core.__path__ = [str(TREE / "core")]
    sys.modules["voice_assistant.core"] = _core
if "voice_assistant.gui" not in sys.modules:
    _gui = _types_mod.ModuleType("voice_assistant.gui")
    _gui.__path__ = [str(TREE / "gui")]
    sys.modules["voice_assistant.gui"] = _gui

try:
    import sounddevice  # noqa: F401
except Exception:  # noqa: BLE001 — lab has no PortAudio
    _fake_sd = _types_mod.ModuleType("sounddevice")
    sys.modules["sounddevice"] = _fake_sd

from core import crash_dialog as cd_core  # noqa: E402
from core import first_run_feedback as frf  # noqa: E402
from core import support_link as sl  # noqa: E402
from core.version import VERSION as _REAL_VERSION  # noqa: E402

try:
    from PySide6.QtWidgets import QApplication as _QA
    from PySide6.QtWidgets import QLabel as _QLabel
    from PySide6.QtWidgets import QPushButton as _QPushButton
    from PySide6.QtWidgets import QWidget as _QWidget
    _QT = True
except Exception:  # noqa: BLE001 — PySide6 absent on sys
    _QA = None
    _QLabel = None
    _QPushButton = None
    _QWidget = None
    _QT = False

_APP = None
_VA_SNAPSHOT = None
_MS_TMP = None
_MS_PATH = None


def _point_milestones_at_temp():
    """Point the milestone log at a temp file for the whole module
    run — BOTH copies (the bare ``core.milestones`` and the VA
    alias copy the GUI reads). Set once here, before any window
    builds: importing the VA submodule now caches it in
    ``sys.modules``, and the WindowBase shim only replaces the
    *package* entries, so the cached submodule — override and
    all — survives every setUp. That covers boot-time writes
    too: a MainWindow boot can execute a real funnel tool, and
    its success would otherwise record first_task_completed in
    the real data/ log (observed once: a boot wrote
    ``access_record_preference`` there). A per-test override
    cannot work — the previous test's tearDown pops the VA
    packages, so a pre-super().setUp() import fails, and a
    post-super() one is too late for the boot."""
    global _MS_TMP, _MS_PATH
    _MS_TMP = tempfile.TemporaryDirectory(prefix="p4_milestones_")
    _MS_PATH = pathlib.Path(_MS_TMP.name) / "milestones.jsonl"
    from voice_assistant.core import milestones as _va_ms
    from core import milestones as _bare_ms

    _va_ms._path_override = _MS_PATH
    _bare_ms._path_override = _MS_PATH


def _restore_milestones():
    global _MS_TMP, _MS_PATH
    for _mod in ("voice_assistant.core.milestones",
                 "core.milestones"):
        try:
            sys.modules[_mod]._path_override = None
        except Exception:  # noqa: BLE001 — restore is best-effort
            pass
    if _MS_TMP is not None:
        _MS_TMP.cleanup()
    _MS_TMP = None
    _MS_PATH = None


def setUpModule():
    """Mirror test_mic_first_use_ask's QApplication + alias setup."""
    global _APP, _VA_SNAPSHOT
    _VA_SNAPSHOT = {k: v for k, v in sys.modules.items()
                    if k == "voice_assistant"
                    or k.startswith("voice_assistant.")}
    if not _QT:
        return
    if _QA.instance() is None:
        _APP = _QA(sys.argv)
    _point_milestones_at_temp()


def tearDownModule():
    global _VA_SNAPSHOT
    _restore_milestones()
    for key in [k for k in sys.modules
                if k == "voice_assistant"
                or k.startswith("voice_assistant.")]:
        del sys.modules[key]
    if _VA_SNAPSHOT is not None:
        sys.modules.update(_VA_SNAPSHOT)
    _VA_SNAPSHOT = None


# ---------------------------------------------------------------------------
# I3 — the support link (no Qt)
# ---------------------------------------------------------------------------

class SupportLinkTests(unittest.TestCase):
    """The Help entry's destination: version prefilled, never typed."""

    def test_support_url_prefills_the_real_version(self):
        url = sl.support_url()
        self.assertTrue(url.startswith(sl.SUPPORT_URL + "/new?"))
        self.assertIn("title=", url)
        self.assertIn("body=", url)
        # The prefill carries the real constant — decode the query
        # and read the version back out of it.
        from urllib.parse import parse_qs, urlparse

        query = parse_qs(urlparse(url).query)
        self.assertIn(_REAL_VERSION, query["title"][0])
        self.assertIn(_REAL_VERSION, query["body"][0])

    def test_support_url_uses_the_passed_version(self):
        url = sl.support_url("9.9.9")
        self.assertIn("9.9.9", url)
        self.assertNotIn(_REAL_VERSION, url)

    def test_support_url_without_a_version_links_bare(self):
        self.assertEqual(sl.support_url("unknown"), sl.SUPPORT_URL)
        self.assertEqual(sl.support_page_url(), sl.SUPPORT_URL)

    def test_no_hardcoded_version_in_the_module(self):
        # The version must come from core.version.VERSION — a
        # literal in this file would drift from the real one.
        source = (TREE / "core" / "support_link.py").read_text(
            encoding="utf-8")
        self.assertNotIn(_REAL_VERSION, source)
        self.assertIn("from .version import VERSION", source)


# ---------------------------------------------------------------------------
# I4 — the due decision (no Qt)
# ---------------------------------------------------------------------------

class FirstRunFeedbackTests(unittest.TestCase):
    """feedback_due: once, after the first task, never during."""

    def test_due_only_when_onboarded_and_undone_and_completed(self):
        self.assertTrue(frf.feedback_due(
            onboarded=True, guided_task_done=False, completed=True))
        self.assertFalse(frf.feedback_due(
            onboarded=True, guided_task_done=False, completed=False))
        self.assertFalse(frf.feedback_due(
            onboarded=True, guided_task_done=True, completed=True))
        self.assertFalse(frf.feedback_due(
            onboarded=False, guided_task_done=False, completed=True))

    def test_first_task_completed_reads_the_milestone(self):
        self.assertTrue(frf.first_task_completed(events=[
            {"event": "first_launch"},
            {"event": "first_task_completed", "tool": "notepad"}]))
        self.assertFalse(frf.first_task_completed(events=[
            {"event": "first_launch"}]))
        self.assertFalse(frf.first_task_completed(events=[]))
        # The live-log read never raises and never claims a task
        # it cannot see — with no injected events it reads the
        # real log, which in this cell has no milestone.

    def test_feedback_due_reads_the_milestone_when_uninjected(self):
        self.assertTrue(frf.feedback_due(
            onboarded=True, guided_task_done=False,
            events=[{"event": "first_task_completed"}]))
        self.assertFalse(frf.feedback_due(
            onboarded=True, guided_task_done=False, events=[]))

    def test_try_again_only_when_old_and_uncompleted(self):
        from datetime import datetime, timedelta

        now = datetime.now().astimezone()
        old = (now - timedelta(seconds=frf.TRY_AGAIN_AFTER_S + 60)
               ).isoformat(timespec="seconds")
        recent = (now - timedelta(seconds=10)
                  ).isoformat(timespec="seconds")
        self.assertTrue(frf.try_again_due(old, now=now))
        self.assertFalse(frf.try_again_due(recent, now=now))
        self.assertFalse(frf.try_again_due(old, now=now,
                                           completed=True))
        self.assertFalse(frf.try_again_due(None, now=now))
        self.assertFalse(frf.try_again_due("not-a-date", now=now))
        # A naive (tz-less) stamp never re-enables on a guess.
        self.assertFalse(frf.try_again_due(
            "2026-12-07T00:00:00", now=now))


def _fb_entry(answer, ts, task="open Notepad and type my name"):
    """One first-run-feedback chain row, newest-first order is
    the caller's list order. The chain stamp is naive UTC
    ("%Y-%m-%dT%H:%M:%S", core/audit_chain.py); a missing ts
    is a timestamp-less row."""
    row = {"data": {"answer": answer, "task": task}}
    if ts is not None:
        row["ts"] = ts
    return row


class FirstRunFeedbackRetryTests(unittest.TestCase):
    """feedback_due retry rule (Phase 4 coordinator
    integration): a "not quite" answer does not end the offer
    — the question is due again only for a NEW attempt, i.e.
    the latest Try tap is newer than the latest I4 answer.
    Chain stamps are naive UTC; Try stamps carry their offset
    — the comparison is absolute, never lexical."""

    def test_no_answer_is_due_on_completion(self):
        self.assertTrue(frf.feedback_due(
            onboarded=True, guided_task_done=False, completed=True))
        self.assertIsNone(frf.latest_answer_ts([]))

    def test_newer_try_after_not_quite_is_due(self):
        entries = [_fb_entry("not_quite", "2026-12-07T10:00:00")]
        self.assertEqual(
            frf.latest_answer_ts(entries), "2026-12-07T10:00:00")
        self.assertTrue(frf.feedback_due(
            onboarded=True, guided_task_done=False, completed=True,
            last_answer_ts="2026-12-07T10:00:00",
            last_sent_at="2026-12-07T10:05:00+00:00"))

    def test_older_try_than_answer_is_not_due(self):
        self.assertFalse(frf.feedback_due(
            onboarded=True, guided_task_done=False, completed=True,
            last_answer_ts="2026-12-07T10:00:00",
            last_sent_at="2026-12-07T09:55:00+00:00"))

    def test_voice_retry_without_a_try_tap_is_not_due(self):
        # A voice retry has no Try tap and no sent stamp, so it
        # does not re-ask — Try is the retry path.
        self.assertFalse(frf.feedback_due(
            onboarded=True, guided_task_done=False, completed=True,
            last_answer_ts="2026-12-07T10:00:00",
            last_sent_at=None))

    def test_unparseable_stamp_is_not_due(self):
        self.assertFalse(frf.feedback_due(
            onboarded=True, guided_task_done=False, completed=True,
            last_answer_ts="not-a-date",
            last_sent_at="2026-12-07T10:05:00+00:00"))
        self.assertFalse(frf.feedback_due(
            onboarded=True, guided_task_done=False, completed=True,
            last_answer_ts="2026-12-07T10:00:00",
            last_sent_at="not-a-date"))

    def test_mixed_format_comparison_is_absolute_not_lexical(self):
        # The chain stamp is naive UTC; the Try stamp carries
        # its offset. 12:05+02:00 IS 10:05 UTC (newer — due),
        # but 10:05+02:00 is only 08:05 UTC (older — not due),
        # even though "10:05" reads newer than "10:00"
        # lexically.
        self.assertTrue(frf.feedback_due(
            onboarded=True, guided_task_done=False, completed=True,
            last_answer_ts="2026-12-07T10:00:00",
            last_sent_at="2026-12-07T12:05:00+02:00"))
        self.assertFalse(frf.feedback_due(
            onboarded=True, guided_task_done=False, completed=True,
            last_answer_ts="2026-12-07T10:00:00",
            last_sent_at="2026-12-07T10:05:00+02:00"))

    def test_latest_answer_ts_picks_the_newest_guided_answer(self):
        entries = [
            _fb_entry("yes", "2026-12-07T11:00:00",
                      task="open Calculator"),
            _fb_entry("not_quite", "2026-12-07T10:30:00"),
            _fb_entry("yes", "2026-12-07T10:00:00"),
        ]
        self.assertEqual(
            frf.latest_answer_ts(entries), "2026-12-07T10:30:00")
        # Case-insensitive task match, and an unrecognised
        # answer never counts as the latest.
        self.assertEqual(
            frf.latest_answer_ts([
                _fb_entry("maybe", "2026-12-07T12:00:00"),
                _fb_entry("yes", "2026-12-07T11:00:00",
                          task="OPEN NOTEPAD AND TYPE MY NAME"),
            ]), "2026-12-07T11:00:00")
        self.assertIsNone(frf.latest_answer_ts([
            _fb_entry("yes", "2026-12-07T11:00:00",
                      task="open Calculator")]))
        # A matching row with no stamp reads as no answer, and
        # malformed rows never raise.
        self.assertIsNone(frf.latest_answer_ts([
            _fb_entry("yes", None)]))
        self.assertIsNone(frf.latest_answer_ts(
            [None, "junk", {}, {"data": None}]))


# ---------------------------------------------------------------------------
# I1 — the unclean-exit marker + first-run text (no Qt)
# ---------------------------------------------------------------------------

class CrashMarkerTests(unittest.TestCase):
    """The marker: a vanished run leaves a record the opt-in
    signature path cannot leave on a first run."""

    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory(
            prefix="p4_crash_marker_")
        self._path = pathlib.Path(self._tmp.name) / "marker"
        cd_core.clear_unclean_marker(path=self._path)

    def tearDown(self):
        cd_core.clear_unclean_marker(path=self._path)
        self._tmp.cleanup()
        super().tearDown()

    def test_first_boot_is_clean_second_boot_sees_the_marker(self):
        self.assertFalse(cd_core.mark_run_started(path=self._path))
        self.assertTrue(self._path.exists())
        self.assertFalse(cd_core.previous_run_was_unclean())
        # A second boot without a clean exit sees the last run.
        self.assertTrue(cd_core.mark_run_started(path=self._path))
        self.assertTrue(cd_core.previous_run_was_unclean())

    def test_clean_exit_removes_the_marker(self):
        cd_core.mark_run_started(path=self._path)
        cd_core.mark_clean_exit(path=self._path)
        self.assertFalse(self._path.exists())
        # The next boot is clean again.
        self.assertFalse(cd_core.mark_run_started(path=self._path))

    def test_clear_consumes_the_unclean_state(self):
        cd_core.mark_run_started(path=self._path)
        cd_core.mark_run_started(path=self._path)
        self.assertTrue(cd_core.previous_run_was_unclean())
        cd_core.clear_unclean_marker(path=self._path)
        self.assertFalse(cd_core.previous_run_was_unclean())
        self.assertTrue(self._path.exists())

    def test_marker_carries_no_content(self):
        import json

        cd_core.mark_run_started(path=self._path)
        record = json.loads(self._path.read_text(encoding="utf-8"))
        self.assertEqual(set(record), {"started_at", "pid", "unclean_streak"})

    def test_first_run_crash_state_combines_signature_and_marker(self):
        import json as _json

        sig_path = pathlib.Path(self._tmp.name) / "sigs.jsonl"
        seen_path = pathlib.Path(self._tmp.name) / "seen.json"
        record = {"kind": "crash",
                  "signature": "TypeError at core.foo:bar:12",
                  "app": "VYUK", "version": "6.3.0",
                  "generated_at": "2026-12-07T00:00:00"}
        sig_path.write_text(_json.dumps(record) + "\n",
                            encoding="utf-8")
        state = cd_core.first_run_crash_state(
            path=sig_path, seen_path=seen_path)
        self.assertIsNotNone(state["signature"])
        self.assertFalse(state["unclean"])
        # Marker only: no signature, unclean True.
        cd_core.mark_run_started(path=self._path)
        cd_core.mark_run_started(path=self._path)
        state = cd_core.first_run_crash_state(
            path=pathlib.Path(self._tmp.name) / "empty.jsonl",
            seen_path=seen_path)
        self.assertIsNone(state["signature"])
        self.assertTrue(state["unclean"])

    def test_unclean_text_never_claims_a_crash(self):
        text = cd_core.unclean_exit_text()
        self.assertIn("didn't shut down cleanly", text)
        self.assertNotIn("VYUK crashed", text)
        self.assertIn("start fresh", text.lower())
        self.assertIn("continue where you left off", text)

    def test_first_run_text_names_start_fresh_default_unchanged(self):
        sig = {"signature": "TypeError at core.foo:bar:12",
               "generated_at": "2026-12-07T00:00:00",
               "unseen_count": 1}
        default = cd_core.crash_dialog_text(sig)
        self.assertIn("VYUK crashed last time", default)
        self.assertIn("send the crash report", default.lower())
        self.assertNotIn("start fresh", default.lower())
        first_run = cd_core.crash_dialog_text(sig, first_run=True)
        self.assertIn("VYUK crashed last time", first_run)
        self.assertIn("start fresh", first_run.lower())
        self.assertIn("continue where you left off", first_run)


# ---------------------------------------------------------------------------
# I1 — the crash dialog itself (offscreen, built never exec'd)
# ---------------------------------------------------------------------------

@unittest.skipUnless(_QT, "Qt unavailable")
class CrashDialogGuiTests(unittest.TestCase):
    """build_crash_dialog: the offers per case, and Send alone
    sends nothing — the export needs the caller + a picked path."""

    @classmethod
    def setUpClass(cls):
        cls.app = _QA.instance() or _QA([])

    def _host(self):
        host = _QWidget()
        host.show()
        self.addCleanup(host.deleteLater)
        return host

    def _buttons(self, dlg):
        # The offer buttons only: HudDialog.add_details adds a
        # "Details" toggle for the report preview, which is not
        # an offer.
        return {btn.text(): btn
                for btn in dlg.findChildren(_QPushButton)
                if btn.text() != "Details"}

    def _labels(self, dlg):
        return [lbl.text() for lbl in dlg.findChildren(_QLabel)]

    def _signature(self):
        return {"kind": "crash",
                "signature": "TypeError at core.foo:bar:12",
                "app": "VYUK", "version": "6.3.0",
                "generated_at": "2026-12-07T00:00:00",
                "unseen_count": 1}

    def test_normal_crash_offers_send_and_continue_only(self):
        from gui.crash_dialog import build_crash_dialog

        dlg = build_crash_dialog(self._host(), self._signature())
        try:
            btns = self._buttons(dlg)
            self.assertEqual(set(btns),
                             {"Send crash report", "Continue"})
            texts = self._labels(dlg)
            self.assertTrue(any("VYUK crashed last time" in t
                                for t in texts))
            self.assertTrue(any("send the crash report" in t.lower()
                                for t in texts))
        finally:
            dlg.close()

    def test_first_run_crash_adds_start_fresh(self):
        from gui.crash_dialog import build_crash_dialog

        dlg = build_crash_dialog(self._host(), self._signature(),
                                 first_run=True)
        try:
            btns = self._buttons(dlg)
            self.assertEqual(
                set(btns),
                {"Send crash report", "Start fresh", "Continue"})
            texts = self._labels(dlg)
            self.assertTrue(any("start fresh" in t.lower()
                                for t in texts))
            btns["Start fresh"].click()
            self.assertEqual(dlg._crash_outcome, "fresh")
        finally:
            dlg.close()

    def test_marker_only_offers_no_send(self):
        # A marker-only unclean exit has nothing to send: no Send
        # button, and the text never claims a crash.
        from gui.crash_dialog import build_crash_dialog

        dlg = build_crash_dialog(self._host(), None,
                                 first_run=True, unclean=True)
        try:
            btns = self._buttons(dlg)
            self.assertEqual(set(btns), {"Start fresh", "Continue"})
            texts = self._labels(dlg)
            self.assertTrue(any("didn't shut down cleanly" in t
                                for t in texts))
            self.assertFalse(any("VYUK crashed" in t for t in texts))
            self.assertIsNone(dlg._crash_prepared)
        finally:
            dlg.close()

    def test_clean_state_offers_continue_only(self):
        from gui.crash_dialog import build_crash_dialog

        dlg = build_crash_dialog(self._host(), None)
        try:
            btns = self._buttons(dlg)
            self.assertEqual(set(btns), {"Continue"})
            texts = self._labels(dlg)
            self.assertTrue(any("shut down cleanly" in t
                                for t in texts))
        finally:
            dlg.close()

    def test_clicking_send_sends_nothing_by_itself(self):
        # Opt-in: choosing Send in the dialog performs no export
        # — the caller still has to ask for a save path and write
        # the file. Patch both halves of the export and assert
        # neither is touched by the dialog alone.
        from gui import crash_dialog as _cd_gui

        dlg = _cd_gui.build_crash_dialog(
            self._host(), self._signature(), first_run=True)
        try:
            self.assertIsNotNone(dlg._crash_prepared)
            with mock.patch(
                    "gui.design_system.dialogs.HudDialog.pick_file"
                    ) as pick, mock.patch(
                    "voice_assistant.gui.window_trust."
                    "export_frozen_report") as export:
                self._buttons(dlg)["Send crash report"].click()
                self.assertEqual(dlg._crash_outcome, "send")
                pick.assert_not_called()
                export.assert_not_called()
        finally:
            dlg.close()

    def test_present_maps_fresh_without_exec(self):
        # present_crash_dialog's outcome mapping, without a real
        # modal exec: a stubbed build whose exec accepts.
        from PySide6.QtWidgets import QDialog

        from gui import crash_dialog as _cd_gui

        class _Stub:
            _crash_outcome = "fresh"
            _crash_prepared = None

            def __init__(self):
                self.finished = mock.Mock()
                self.deleteLater = mock.Mock()

            def exec(self):
                return QDialog.DialogCode.Accepted

        stub = _Stub()
        with mock.patch.object(_cd_gui, "build_crash_dialog",
                               return_value=stub):
            self.assertEqual(
                _cd_gui.present_crash_dialog(self._host(), None,
                                             first_run=True,
                                             unclean=True),
                ("fresh", None))
        stub.finished.connect.assert_called_once_with(
            stub.deleteLater)


# ---------------------------------------------------------------------------
# I1 — the first-run crash check wiring (real MainWindow)
# ---------------------------------------------------------------------------

try:
    from tests.test_chat_ui import WindowBase as _WindowBase
    _WINDOW = True
except Exception:  # noqa: BLE001 — no Qt / no harness
    _WindowBase = object  # type: ignore[assignment]
    _WINDOW = False


@unittest.skipUnless(_QT and _WINDOW, "Qt unavailable")
class FirstRunCrashCheckTests(_WindowBase):
    """_run_first_run_crash_check: shows before the wizard, only
    on a first run, and resolves each outcome (fresh resets the
    wizard stages; send exports only through the opt-in picker)."""

    def setUp(self):
        # The milestone log is pointed at a temp file for the
        # whole module run (see _point_milestones_at_temp): it
        # covers boot-time writes and survives the WindowBase
        # shim, so no per-test override is needed here.
        super().setUp()
        from voice_assistant.core.gui_facade import (
            qsettings_get, qsettings_set)
        self._priors = {}
        for key in ("onboarded", "firstrun/stage/hello",
                    "firstrun/stage/signin", "firstrun/stage/voice",
                    "firstrun/stage/first_task"):
            try:
                self._priors[key] = qsettings_get(key)
            except Exception:  # noqa: BLE001
                self._priors[key] = None
        qsettings_set("onboarded", False)

    def tearDown(self):
        try:
            from voice_assistant.core.gui_facade import qsettings_set
            for key, val in getattr(self, "_priors", {}).items():
                qsettings_set(key, val)
        except Exception:  # noqa: BLE001 — restore is best-effort
            pass
        super().tearDown()

    def _signature(self):
        return {"kind": "crash",
                "signature": "TypeError at core.foo:bar:12",
                "app": "VYUK", "version": "6.3.0",
                "generated_at": "2026-12-07T00:00:00",
                "unseen_count": 1}

    def _patch_crash_state(self, signature=None, unclean=False):
        from voice_assistant.core import crash_dialog as _va_cd

        patches = [
            mock.patch.object(
                _va_cd, "first_run_crash_state",
                return_value={"signature": signature,
                              "unclean": unclean}),
            mock.patch.object(_va_cd, "acknowledge_pending",
                              return_value=True),
            mock.patch.object(_va_cd, "clear_unclean_marker"),
        ]
        started = []
        for patch in patches:
            started.append(patch.start())
            self.addCleanup(patch.stop)
        return started

    def _patch_present(self, outcome="continue", prepared=None):
        patch = mock.patch(
            "voice_assistant.gui.crash_dialog.present_crash_dialog",
            return_value=(outcome, prepared))
        started = patch.start()
        self.addCleanup(patch.stop)
        return started

    def _patch_speak(self):
        patch = mock.patch(
            "voice_assistant.core.gui_facade.speak_text")
        started = patch.start()
        self.addCleanup(patch.stop)
        return started

    def test_nothing_pending_shows_nothing(self):
        self._patch_crash_state()
        present = self._patch_present()
        self.assertEqual(self.window._run_first_run_crash_check(), 0)
        present.assert_not_called()

    def test_onboarded_never_shows_the_first_run_dialog(self):
        from voice_assistant.core.gui_facade import qsettings_set

        qsettings_set("onboarded", True)
        self._patch_crash_state(signature=self._signature())
        present = self._patch_present()
        self.assertEqual(self.window._run_first_run_crash_check(), 0)
        present.assert_not_called()

    def test_marker_only_shows_before_the_wizard(self):
        patches = self._patch_crash_state(unclean=True)
        present = self._patch_present()
        speak = self._patch_speak()
        self.assertEqual(self.window._run_first_run_crash_check(), 1)
        present.assert_called_once()
        args, kwargs = present.call_args
        self.assertTrue(kwargs.get("first_run"))
        self.assertTrue(kwargs.get("unclean"))
        self.assertIsNone(args[1])
        speak.assert_called_once()
        self.assertIn("didn't shut down cleanly",
                      speak.call_args[0][0])
        patches[1].assert_called_once()  # acknowledged either way
        patches[2].assert_called_once()  # marker consumed

    def test_signature_shows_with_the_crash_text(self):
        self._patch_crash_state(signature=self._signature())
        present = self._patch_present()
        speak = self._patch_speak()
        self.assertEqual(self.window._run_first_run_crash_check(), 1)
        present.assert_called_once()
        self.assertEqual(present.call_args[0][1], self._signature())
        self.assertIn("VYUK crashed last time",
                      speak.call_args[0][0])

    def test_start_fresh_resets_the_wizard_stages(self):
        from voice_assistant.core.gui_facade import (
            qsettings_get, qsettings_set)

        for stage in ("hello", "signin", "voice", "first_task"):
            qsettings_set(f"firstrun/stage/{stage}", "done")
        self._patch_crash_state(signature=self._signature())
        self._patch_present(outcome="fresh")
        self._patch_speak()
        self.assertEqual(self.window._run_first_run_crash_check(), 1)
        for stage in ("hello", "signin", "voice", "first_task"):
            self.assertEqual(
                qsettings_get(f"firstrun/stage/{stage}"), "open")

    def test_continue_resumes_the_wizard_stages(self):
        from voice_assistant.core.gui_facade import (
            qsettings_get, qsettings_set)

        for stage in ("hello", "signin", "voice", "first_task"):
            qsettings_set(f"firstrun/stage/{stage}", "done")
        self._patch_crash_state(signature=self._signature())
        self._patch_present(outcome="continue")
        self._patch_speak()
        self.assertEqual(self.window._run_first_run_crash_check(), 1)
        for stage in ("hello", "signin", "voice", "first_task"):
            self.assertEqual(
                qsettings_get(f"firstrun/stage/{stage}"), "done")

    def test_send_exports_only_through_the_opt_in_picker(self):
        # Send with a prepared bundle calls the export (which asks
        # for a save path); Send with no prepared bundle exports
        # nothing — there is nothing to write.
        self._patch_crash_state(signature=self._signature())
        self._patch_speak()
        prepared = {"preview": "crash report", "sha256": "x" * 64,
                    "bundle": {}}
        self._patch_present(outcome="send", prepared=prepared)
        with mock.patch.object(
                self.window, "_export_crash_report") as export:
            self.assertEqual(
                self.window._run_first_run_crash_check(), 1)
            export.assert_called_once_with(prepared)
        self._patch_present(outcome="send", prepared=None)
        with mock.patch.object(
                self.window, "_export_crash_report") as export:
            self.assertEqual(
                self.window._run_first_run_crash_check(), 1)
            export.assert_not_called()

    def test_broken_dialog_is_continue_not_a_startup_failure(self):
        self._patch_crash_state(signature=self._signature())
        self._patch_speak()
        with mock.patch(
                "voice_assistant.gui.crash_dialog."
                "present_crash_dialog",
                side_effect=RuntimeError("boom")):
            self.assertEqual(
                self.window._run_first_run_crash_check(), 1)


# ---------------------------------------------------------------------------
# I4 — the question on the Home card (real MainWindow)
# ---------------------------------------------------------------------------

@unittest.skipUnless(_QT and _WINDOW, "Qt unavailable")
class FirstTaskQuestionTests(_WindowBase):
    """The I4 question: once, after the first task — never during
    it, never before any task, never twice. The completion signal
    is the funnel's first_task_completed milestone."""

    def setUp(self):
        # The milestone log is pointed at a temp file for the
        # whole module run (see _point_milestones_at_temp) — it
        # covers boot-time writes and survives the WindowBase
        # shim. On top of that, EACH test here gets a FRESH temp
        # file: the module-level file is shared, and a boot-time
        # funnel success during an earlier test's window would
        # otherwise leave first_task_completed in it, making the
        # question show before any task in every later test.
        # Re-pointing after super().setUp() is safe for reads —
        # the GUI reads the same cached milestones module object
        # — and boot writes already went to the module file.
        super().setUp()
        from voice_assistant.core import milestones as _va_ms
        from core import milestones as _bare_ms

        self._ms_tmp = tempfile.TemporaryDirectory(
            prefix="p4_milestones_")
        self._ms_path = (
            pathlib.Path(self._ms_tmp.name) / "milestones.jsonl")
        _va_ms._path_override = self._ms_path
        _bare_ms._path_override = self._ms_path
        from voice_assistant.core.gui_facade import (
            qsettings_get, qsettings_set)
        self._card_priors = {}
        for key in ("onboarded", "first_run/guided_task_done"):
            try:
                self._card_priors[key] = qsettings_get(key)
            except Exception:  # noqa: BLE001
                self._card_priors[key] = None
        qsettings_set("onboarded", True)
        qsettings_set("first_run/guided_task_done", False)

    def tearDown(self):
        try:
            # Back to the module-level temp file for the next
            # window boot, then drop this test's temp dir.
            from voice_assistant.core import milestones as _va_ms
            from core import milestones as _bare_ms

            _va_ms._path_override = _MS_PATH
            _bare_ms._path_override = _MS_PATH
        except Exception:  # noqa: BLE001 — restore is best-effort
            pass
        self._ms_tmp.cleanup()
        try:
            from voice_assistant.core.gui_facade import qsettings_set
            for key, val in getattr(
                    self, "_card_priors", {}).items():
                qsettings_set(key, val)
        except Exception:  # noqa: BLE001 — restore is best-effort
            pass
        super().tearDown()

    def _show_card(self):
        self.window.resize(1280, 800)
        self.window.show()
        self.app.processEvents()
        self.window._refresh_setup_cards()
        self.app.processEvents()

    def _complete_first_task(self):
        from voice_assistant.core import milestones as _va_ms

        _va_ms.record_once("first_task_completed", tool="notepad")

    def test_no_question_before_any_task(self):
        self._show_card()
        self.assertFalse(self.window.first_task_card.isVisible())
        self.assertFalse(
            self.window._first_task_ask_row.isVisible())
        self.assertTrue(
            self.window._first_task_ask_row.isHidden())

    def test_try_alone_never_shows_the_question(self):
        self._show_card()
        sent = []
        self.window._send_typed_message = lambda: sent.append(
            self.window.input_cmd.text())
        self.window.btn_first_task_try.click()
        self.assertEqual(sent, ["Open Notepad and type my name"])
        self.window._refresh_setup_cards()
        self.app.processEvents()
        self.assertFalse(
            self.window._first_task_ask_row.isVisible())
        self.assertFalse(self.window.btn_first_task_try.isEnabled())

    def test_question_appears_after_the_first_task(self):
        # The task was done by voice — no Try tap, no stamp — and
        # the next Home refresh asks the question.
        self._complete_first_task()
        self._show_card()
        self.assertTrue(
            self.window._first_task_ask_row.isVisible())

    def test_question_appears_after_a_tried_task(self):
        self._show_card()
        sent = []
        self.window._send_typed_message = lambda: sent.append(
            self.window.input_cmd.text())
        self.window.btn_first_task_try.click()
        self.assertFalse(
            self.window._first_task_ask_row.isVisible())
        self._complete_first_task()
        self.window._refresh_setup_cards()
        self.app.processEvents()
        self.assertTrue(
            self.window._first_task_ask_row.isVisible())
        # The question is the state now: Try stays disabled.
        self.assertFalse(self.window.btn_first_task_try.isEnabled())

    def test_yes_records_once_and_never_asks_again(self):
        import tempfile as _tf

        from voice_assistant.core.gui_facade import (
            record_family as _va_rf)
        self._complete_first_task()
        self._show_card()
        with _tf.TemporaryDirectory() as tmp:
            _va_rf.configure(data_dir=tmp)
            try:
                self.window.btn_first_task_yes.click()
                entries = _va_rf.read_events("first-run-feedback")
                self.assertEqual(len(entries), 1)
                self.assertEqual(entries[0]["data"]["answer"], "yes")
            finally:
                _va_rf.reset_configuration()
        self.assertFalse(self.window.first_task_card.isVisible())
        # A later refresh never resurrects the question.
        self.window._refresh_setup_cards()
        self.app.processEvents()
        self.assertFalse(self.window.first_task_card.isVisible())
        self.assertFalse(
            self.window._first_task_ask_row.isVisible())

    def test_dismiss_records_nothing_and_never_asks_again(self):
        import tempfile as _tf

        from voice_assistant.core.gui_facade import (
            record_family as _va_rf)
        self._complete_first_task()
        self._show_card()
        with _tf.TemporaryDirectory() as tmp:
            _va_rf.configure(data_dir=tmp)
            try:
                self.window.btn_first_task_dismiss.click()
                self.assertEqual(
                    _va_rf.read_events("first-run-feedback"), [])
            finally:
                _va_rf.reset_configuration()
        self.assertFalse(self.window.first_task_card.isVisible())
        self.window._refresh_setup_cards()
        self.app.processEvents()
        self.assertFalse(self.window.first_task_card.isVisible())

    def test_try_again_after_a_failed_run(self):
        import datetime as _dt

        self._show_card()
        self.window._send_typed_message = lambda: None
        self.window.btn_first_task_try.click()
        self.assertFalse(self.window.btn_first_task_try.isEnabled())
        # The run never completed; five minutes later the button
        # comes back instead of stranding the card.
        self.window._first_task_sent_at = (
            _dt.datetime.now().astimezone()
            - _dt.timedelta(minutes=5)).isoformat(timespec="seconds")
        self.window._refresh_setup_cards()
        self.app.processEvents()
        self.assertTrue(self.window.btn_first_task_try.isEnabled())
        self.assertFalse(
            self.window._first_task_ask_row.isVisible())

    def test_try_stays_disabled_while_the_run_is_fresh(self):
        self._show_card()
        self.window._send_typed_message = lambda: None
        self.window.btn_first_task_try.click()
        self.window._refresh_setup_cards()
        self.app.processEvents()
        self.assertFalse(self.window.btn_first_task_try.isEnabled())
        self.assertFalse(
            self.window._first_task_ask_row.isVisible())


# ---------------------------------------------------------------------------
# I3 — the Help entry on the Settings About card (real MainWindow)
# ---------------------------------------------------------------------------

@unittest.skipUnless(_QT and _WINDOW, "Qt unavailable")
class HelpEntryTests(_WindowBase):
    """Settings → About gains "Get help": the button exists, and
    clicking it opens the support page with the real version
    prefilled. (The milestone log is pointed at a temp file for
    the whole module run — see _point_milestones_at_temp.)"""

    def _show_about(self):
        import time as _time

        self.window.resize(1280, 800)
        self.window.show()
        self.app.processEvents()
        self.window.show_settings_card("About")
        deadline = _time.monotonic() + 5.0
        while _time.monotonic() < deadline:
            self.app.processEvents()
            _time.sleep(0.05)
            content = getattr(self.window, "settings_content", None)
            if content is not None:
                for btn in content.findChildren(_QPushButton):
                    if btn.text() == "Get help":
                        return btn
        return None

    def test_get_help_button_exists_on_the_about_card(self):
        btn = self._show_about()
        self.assertIsNotNone(btn, "no Get help button on About")
        self.assertIn(_REAL_VERSION, btn.toolTip())

    def test_get_help_opens_the_prefilled_support_page(self):
        from PySide6.QtGui import QDesktopServices

        btn = self._show_about()
        self.assertIsNotNone(btn, "no Get help button on About")
        with mock.patch.object(
                QDesktopServices, "openUrl") as opened:
            btn.click()
            opened.assert_called_once()
        url = opened.call_args[0][0].toString()
        self.assertIn("github.com/Ththeaayur/VYUK/issues/new", url)
        from urllib.parse import parse_qs, unquote, urlparse

        query = parse_qs(urlparse(url).query)
        self.assertIn(_REAL_VERSION, query["title"][0])
        self.assertIn(_REAL_VERSION, query["body"][0])
        self.assertIn(_REAL_VERSION, unquote(url))


if __name__ == "__main__":
    unittest.main()
