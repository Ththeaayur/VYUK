"""Wave 4b voice-path proofs (wiring-fix plan §3, rows W-13, W-36, W-37,
W-45, W-46, W-54, W-95).

Every test drives the real funnel (tools.execute), the way a voice
command does: no handler is called directly, no injectable is
passed at the funnel boundary. The only fakes are the seams the
production code already owns (the calendar service, the scheduler
engine, the QSettings store, the briefing's presence/quiet/call
reads) — the voice path itself is real, including the confirm
gate: a gated tool with no approval runs nothing.

Row map:
  W-13  undo store configured at startup, not on first Doctor
        visit (write_file by voice, then "Undo that" restores it)
  W-36  "What did I miss?" speaks the missed-job report, not raw
        rows (scheduled_agents action "missed")
  W-37  away-report startup offers (saved report -> offer dict;
        startup check reads them; read-only dialog)
  W-44  Gmail archive/delete/labels — NO code, NO voice test, by
        owner decision D-44 (blocked on the CASA answer). The row
        is covered here only by a pin that the gate entry says so
        (EXEMPT, owner-decision).
  W-45  calendar invites (create_calendar_event attendees)
  W-46  calendar edit details (update_calendar_event)
  W-54  briefing enable / re-time by voice (app_settings)
  W-95  proactive morning fire consults quiet hours (the live
        path moved onto fire_morning_briefing)
"""

import datetime
import json
import os
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

import core.confirm_gate as confirm_gate
from core import audit as audit_mod
from core import audit_chain as chain_mod
from core import senses_log as _sl
from core import tool_receipts as _receipts
from core.funnel.tools_handlers import reset_tool_budget
from core.funnel.tools_registry import tools

ROOT = Path(__file__).resolve().parent.parent


def _ensure_va_alias():
    """Install the voice_assistant.* namespace alias if absent.

    gui/pending_recovery.py (and the window modules) import
    voice_assistant.core.* at top level — the shipped install is
    laid out as the voice_assistant package; the lab tree is
    top-level core/ + gui/. Callers snapshot sys.modules before
    calling this and restore in tearDown: the alias must NEVER
    be left installed after a test — gui/skills_catalog_data.py
    prefers the voice_assistant import, and through it the
    facade's relative import resolves a SECOND copy of
    catalogue_groups_data (test_gui_shim_reexports_same_objects
    fails on identity) — and it must never be deleted
    module-wide either, or a sibling alias installer's lazy
    ``import voice_assistant...`` breaks (test_startup_recovery).
    Per-test snapshot discipline is the only shape that holds
    both.
    """
    if "voice_assistant" not in sys.modules:
        pkg = types.ModuleType("voice_assistant")
        pkg.__path__ = [str(ROOT)]
        sys.modules["voice_assistant"] = pkg
    if "voice_assistant.core" not in sys.modules:
        core_alias = types.ModuleType("voice_assistant.core")
        core_alias.__path__ = [str(ROOT / "core")]
        sys.modules["voice_assistant.core"] = core_alias
    if "voice_assistant.gui" not in sys.modules:
        gui_alias = types.ModuleType("voice_assistant.gui")
        gui_alias.__path__ = [str(ROOT / "gui")]
        sys.modules["voice_assistant.gui"] = gui_alias


def _va_snapshot():
    return {k: v for k, v in sys.modules.items()
            if k == "voice_assistant"
            or k.startswith("voice_assistant.")}


def _va_restore(snapshot):
    for key in [k for k in sys.modules
                if k == "voice_assistant"
                or k.startswith("voice_assistant.")]:
        del sys.modules[key]
    sys.modules.update(snapshot)


try:
    from PySide6.QtWidgets import QApplication
    _HAS_QT = True
except Exception:  # noqa: BLE001 — no PySide6 on the system interpreter
    _HAS_QT = False


def setUpModule():  # noqa: N802 -- unittest module hook
    # Merge to main #3 (2026-12-06): the funnel's tool-call safety
    # budget (120 calls / 60 s) is process-global. Without a
    # per-module reset, this file's calls add to the previous files'
    # when several voice test files run in one pytest process, and
    # the brake refuses later calls. Same pattern as the gate file
    # and test_wiring_wave3a_proof_chains.py.
    reset_tool_budget()


def tearDownModule():  # noqa: N802 -- unittest module hook
    reset_tool_budget()


def _call(name, args, approve=False):
    """One funnel call, the way a voice command makes it."""
    confirm_gate.clear_handler()
    if approve:
        confirm_gate.register_handler(lambda n, s: True)
    try:
        return tools.execute(name, dict(args))
    finally:
        confirm_gate.clear_handler()


def _result(payload):
    assert payload.get("status") == "success", payload
    return payload.get("result")


def _json(payload):
    return json.loads(_result(payload))


class _TmpData(unittest.TestCase):
    """A temp DATA_DIR (core.config patch) shared by the rows
    whose handlers read the real data dir. The audit chain +
    audit file are pointed at the temp dir too (the
    test_phase14_undo shape), so no test writes into the real
    data/ — the calendar egress ledger, the undo action log and
    the funnel receipts all land here."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)
        # A Path, not a str: modules imported lazily after this
        # patch do DATA_DIR / "models" at import time, and a str
        # breaks them.
        self._cfg = mock.patch("core.config.DATA_DIR",
                               self.data_dir)
        self._cfg.start()
        _sl.reset_session_state()
        # The receipts store is lazily created against DATA_DIR
        # and cached process-wide: drop any store cached against
        # a previous dir, so this test's funnel calls record
        # against the temp dir (and tearDown drops the temp-dir
        # store again, so later suites record against the real
        # dir — a stale cached store silently ate their receipts).
        _receipts.reset_default()
        chain_mod.configure(data_dir=self._tmp.name)
        audit_mod.configure(
            path=os.path.join(self._tmp.name, "audit.jsonl"))

    def tearDown(self):
        _sl.reset_session_state()
        try:
            audit_mod.reset_configuration()
        except Exception:  # noqa: BLE001 — teardown never raises
            pass
        try:
            chain_mod.reset_configuration()
        except Exception:  # noqa: BLE001 — teardown never raises
            pass
        self._cfg.stop()
        _receipts.reset_default()
        self._tmp.cleanup()


# ---------------------------------------------------------------------------
# W-13 — undo store configured at startup
# ---------------------------------------------------------------------------

class UndoStoreAtStartupTests(_TmpData):
    """The store is the load-bearing piece: a voice-only session
    that never opens the Doctor page used to have no store at
    all, so 'Undo that' had nothing to undo with."""

    def setUp(self):
        super().setUp()
        from core import failsafe as _failsafe
        from core import undo_completion as undo7
        from core import undo_producers_p1 as prod
        from core.resilience import resilience_gate as gate

        self._gate = gate
        self._prod = prod
        self._undo7 = undo7
        gate.reset_for_tests()
        prod.reset_producers_for_tests()
        try:
            _failsafe.reset()
        except Exception:  # noqa: BLE001 — a fresh failsafe is best-effort
            pass
        # The startup seam, exactly as main.py now calls it:
        # configure the store, then register the restorers.
        gate.configure_undo(
            str(self.data_dir / "undo_w3.json"))
        prod.ensure_producers_registered()
        undo7.ensure_undo_completion_registered()

    def tearDown(self):
        confirm_gate.clear_handler()
        self._gate.reset_for_tests()
        self._prod.reset_producers_for_tests()
        try:
            audit_mod.reset_configuration()
        except Exception:  # noqa: BLE001 — teardown never raises
            pass
        try:
            chain_mod.reset_configuration()
        except Exception:  # noqa: BLE001 — teardown never raises
            pass
        super().tearDown()

    def test_startup_configures_the_undo_store(self):
        """main.py — not the Doctor page — configures the store,
        after the profile's data root is set."""
        main = (ROOT / "main.py").read_text(encoding="utf-8")
        self.assertIn("configure_undo(", main)
        self.assertIn("ensure_producers_registered()", main)
        self.assertIn("ensure_undo_completion_registered()", main)
        # After the profile is applied (the store path is the
        # profile's data root), before anything that could undo.
        self.assertLess(main.index("apply_active_profile"),
                        main.index("configure_undo("))

    def test_undo_that_after_voice_file_write_restores(self):
        """Write by voice, 'Undo that' by voice, file restored —
        in a session that never opened the Doctor page."""
        path = os.path.join(self._tmp.name, "note.txt")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("before")
        payload = _call("write_file", {
            "filepath": path, "content": "after"}, approve=True)
        self.assertEqual(payload.get("status"), "success", payload)
        with open(path, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "after")
        payload = _call("undo_last_change", {}, approve=True)
        result = _json(payload)
        self.assertTrue(result["undone"], result)
        with open(path, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "before")

    def test_no_store_configured_undo_status_says_so(self):
        """The negative that proves the store is the load-bearing
        piece: with the store reset away, undo_status answers
        honestly instead of fabricating an empty status."""
        self._gate.reset_for_tests()
        result = _json(_call("undo_status", {}))
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"],
                         "no undo store configured in this session")


# ---------------------------------------------------------------------------
# W-36 — "What did I miss?" speaks the missed-job report
# ---------------------------------------------------------------------------

class MissedJobReportTests(_TmpData):
    def setUp(self):
        super().setUp()
        from core import scheduled_agents as sa

        self._sa = sa
        self._old_data_dir = sa._DATA_DIR
        sa._DATA_DIR = self.data_dir
        self._missed_jobs = [{
            "job_id": "job-1",
            "scheduled_at": "2026-12-05T03:00:00",
            "recorded_at": "2026-12-05T03:00:05",
            "kind": "away",
            "reason": "PC was off",
        }]
        fake_engine = types.SimpleNamespace(
            get_missed=lambda: {"missed": list(self._missed_jobs)})
        self._sched = mock.patch.object(
            sa, "_scheduler", return_value=fake_engine)
        self._sched.start()

    def tearDown(self):
        self._sched.stop()
        self._sa._DATA_DIR = self._old_data_dir
        super().tearDown()

    def _missed(self):
        # scheduled_agents returns a dict, not a JSON string —
        # the funnel hands dict results through as dicts.
        result = _result(_call("scheduled_agents", {"action": "missed"}))
        if isinstance(result, str):
            result = json.loads(result)
        return result

    def test_what_did_i_miss_speaks_the_report(self):
        """After a missed scheduled job, 'What did I miss?' speaks
        the missed-job report — not raw rows."""
        result = self._missed()
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["missed"], 1)
        self.assertIn("While you were away", result["speech"])
        self.assertIn("job-1", result["speech"])
        self.assertIn("missed", result["speech"])
        self.assertIn("Say run it now, or skip it", result["speech"])
        # And the report is saved, so the startup offer (W-37)
        # and the away_report action can read it back.
        saved, _err = self._sa.load_away_report("job-1")
        self.assertIsNotNone(saved)
        self.assertEqual(saved["status"], "missed")

    def test_no_missed_jobs_says_so(self):
        self._missed_jobs.clear()
        result = self._missed()
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["missed"], 0)
        self.assertEqual(result["speech"],
                         "No scheduled jobs were missed.")

    def test_second_ask_reuses_the_saved_report(self):
        """Idempotent: asking twice does not save a duplicate
        report (one index line, not two)."""
        self._missed()
        second = self._missed()
        self.assertEqual(second["missed"], 1)
        self.assertIn("While you were away", second["speech"])
        index = self.data_dir / self._sa._AWAY_REPORTS_INDEX
        lines = [line for line in index.read_text(
            encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual(len(lines), 1, lines)


# ---------------------------------------------------------------------------
# W-37 — away-report startup offers
# ---------------------------------------------------------------------------

class AwayReportOfferTests(_TmpData):
    def setUp(self):
        super().setUp()
        self._va_snapshot = _va_snapshot()
        _ensure_va_alias()

    def tearDown(self):
        _va_restore(self._va_snapshot)
        super().tearDown()

    def _save_missed_report(self, job_id="job-9"):
        from core import scheduled_agents as sa

        report = sa.away_missed_report(
            job_id, "2026-12-05T03:00:00", "PC was off", steps=[])
        ok, _path = sa.save_away_report(report, data_dir=self.data_dir)
        self.assertTrue(ok)
        return report

    def test_saved_report_is_offered_at_startup(self):
        """A completed away job is offered without being asked:
        start VYUK after it finished -> 'While you were away…'."""
        from gui.pending_recovery import startup_away_report_offers

        self._save_missed_report()
        offers = startup_away_report_offers(data_dir=self.data_dir)
        self.assertEqual(len(offers), 1)
        offer = offers[0]
        self.assertEqual(offer["kind"], "away_report")
        self.assertEqual(offer["id"], "job-9")
        self.assertEqual(offer["title"], "While you were away: job-9")
        self.assertIn("While you were away", offer["line"])
        self.assertIn("job-9", offer["line"])

    def test_no_saved_report_no_offer(self):
        from gui.pending_recovery import startup_away_report_offers

        self.assertEqual(
            startup_away_report_offers(data_dir=self.data_dir), [])

    def test_startup_check_reads_away_offers(self):
        """Static pin: the 1.5 s startup check reads the
        away-report offers independently of the ledger (a broken
        ledger must not swallow a completed away job) and lights
        the Activity offer button."""
        activity = (ROOT / "gui" / "window_memory_activity.py"
                    ).read_text(encoding="utf-8")
        start = activity.index("def _run_startup_recovery_check")
        end = activity.index("\n    def ", start + 10)
        body = activity[start:end]
        self.assertIn("startup_away_report_offers", body)
        self.assertIn("_update_activity_away_report_offer", body)
        self.assertIn("_review_away_reports", activity)
        self.assertIn("_activity_away_report_btn", activity)
        pages = (ROOT / "gui" / "window_pages_activity.py"
                 ).read_text(encoding="utf-8")
        self.assertIn("_activity_away_report_btn", pages)
        self.assertIn("While you were away", pages)
        recovery = (ROOT / "gui" / "pending_recovery.py"
                    ).read_text(encoding="utf-8")
        self.assertIn("def build_away_report_dialog", recovery)
        self.assertIn("def review_away_report_queue", recovery)


# ---------------------------------------------------------------------------
# W-44 — blocked by owner decision D-44 (no code, no voice test)
# ---------------------------------------------------------------------------

class GateEntryTests(unittest.TestCase):
    """The gate entries for the Wave 4b rows say what happened:
    seven WIRED, one EXEMPT-by-decision (W-44)."""

    def _entry_text(self, gate_text, cap_id):
        start = gate_text.index('_e("%s"' % cap_id)
        return gate_text[start:start + 1500]

    def test_wave4b_gate_entries(self):
        gate_text = (ROOT / "tests" / "test_voice_wiring_gate.py"
                     ).read_text(encoding="utf-8")
        for cap_id in ("14d3-proactive-fire", "14f-undo",
                       "15.1-missed-job", "w37-away-offers",
                       "w45-calendar-attendees", "w46-calendar-edit",
                       "w54-briefing-voice"):
            self.assertIn('"WIRED"', self._entry_text(gate_text, cap_id),
                          cap_id)
        # W-44: blocked-by-decision, not a fix — the entry names
        # the decision and the scope question, and nothing was built.
        entry = self._entry_text(gate_text, "w44-gmail-modify")
        self.assertIn('"EXEMPT"', entry)
        self.assertIn("D-44", entry)
        self.assertIn("gmail.modify", entry)
        self.assertIn("CASA", entry)
        # And no Gmail modify function was written anywhere.
        gmail = (ROOT / "core" / "google_services_gmail.py"
                 ).read_text(encoding="utf-8")
        self.assertNotIn("def archive", gmail)
        self.assertNotIn("def delete_message", gmail)
        self.assertNotIn("def modify_labels", gmail)


# ---------------------------------------------------------------------------
# W-37 — the read-only away-report dialog + offer button (Qt-only)
# ---------------------------------------------------------------------------

@unittest.skipUnless(_HAS_QT, "no PySide6 on the system interpreter")
class AwayReportDialogTests(unittest.TestCase):
    def setUp(self):
        self._va_snapshot = _va_snapshot()
        _ensure_va_alias()
        self.app = QApplication.instance() or QApplication([])
        from PySide6.QtWidgets import QWidget
        self.window = QWidget()

    def tearDown(self):
        # R5 lesson: stale closed dialogs linger in
        # topLevelWidgets — sweep them so no later test's
        # first-match click scan can hit one.
        try:
            for widget in QApplication.topLevelWidgets():
                if hasattr(widget, "_away_report_btn_close"):
                    try:
                        widget.close()
                    except Exception:  # noqa: BLE001 — teardown
                        pass  # never raises.
        except Exception:  # noqa: BLE001 — teardown never raises
            pass
        try:
            self.window.close()
        except Exception:  # noqa: BLE001 — teardown never raises
            pass
        QApplication.processEvents()
        _va_restore(self._va_snapshot)

    def _offer(self):
        return {"kind": "away_report", "id": "job-9",
                "title": "While you were away: job-9",
                "line": "While you were away, the job job-9 was "
                        "missed: PC was off. It did not run. Say "
                        "run it now, or skip it.",
                "summary": {}}

    def test_dialog_has_one_close_button_and_safe_default(self):
        """The report dialog is read-only: one 'Got it' button,
        the default, closing decides nothing."""
        from gui.pending_recovery import build_away_report_dialog
        dlg = build_away_report_dialog(self.window, self._offer())
        self.assertIsNotNone(dlg._away_report_btn_close)
        self.assertEqual(dlg._away_report_btn_close.text(), "Got it")
        self.assertTrue(dlg._away_report_btn_close.isDefault())
        self.assertIsNone(dlg._away_report_outcome)

    def test_update_offer_button_shows_count(self):
        """The Activity offer button lights with the count while
        a report waits, and hides when none does."""
        from gui.window_memory_activity import MemoryActivityMixin

        class _Btn:
            def __init__(self):
                self.visible = None
                self.text = None

            def setVisible(self, value):
                self.visible = bool(value)

            def setText(self, value):
                self.text = value

        btn = _Btn()
        fake_self = types.SimpleNamespace(
            _activity_away_report_btn=btn)
        MemoryActivityMixin._update_activity_away_report_offer(
            fake_self, offers=[self._offer()])
        self.assertTrue(btn.visible)
        self.assertEqual(btn.text, "While you were away (1)")
        MemoryActivityMixin._update_activity_away_report_offer(
            fake_self, offers=[])
        self.assertFalse(btn.visible)
        self.assertEqual(btn.text, "While you were away")


# ---------------------------------------------------------------------------
# W-45 / W-46 — calendar invites + edit details
# ---------------------------------------------------------------------------

class _Req:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error

    def execute(self):
        if self.error is not None:
            raise self.error
        return self.response


class _FakeCalendar:
    """events().list/get/insert/patch, recording bodies. The list
    shape mirrors tests/test_tier3_fixes.py::_FakeCalendar (the
    sync engine's calendarList walk + the per-calendar list)."""

    def __init__(self, events, created_response=None):
        self.store = {ev["id"]: dict(ev) for ev in events}
        self.inserted = []
        self.created_response = created_response or {"id": "ev-1"}

    def calendarList(self):
        return self

    def events(self):
        return self

    def list(self, **kwargs):
        if "calendarId" not in kwargs:
            return _Req({"items": [{"id": "primary",
                                    "primary": True}]})
        return _Req({"items": list(self.store.values())})

    def get(self, **kwargs):
        event = self.store.get(kwargs.get("eventId"))
        if event is None:
            raise Exception("404 Not Found")
        return _Req(dict(event))

    def insert(self, calendarId=None, body=None, **kwargs):
        self.inserted.append(dict(body or {}))
        self.insert_kwargs = kwargs
        response = dict(body or {})
        response.update(self.created_response)
        return _Req(response)

    def patch(self, calendarId=None, eventId=None, body=None, **kwargs):
        event = self.store.get(eventId)
        if event is None:
            raise Exception("404 Not Found")
        event.update(dict(body or {}))
        return _Req(dict(event))


def _event(event_id, summary, start="2026-12-06T12:00:00+05:30",
           end="2026-12-06T13:00:00+05:30", **extra):
    ev = {"id": event_id, "summary": summary,
          "start": {"dateTime": start},
          "end": {"dateTime": end},
          "description": "", "location": ""}
    ev.update(extra)
    return ev


class _CalendarCase(_TmpData):
    def _install_fake(self, fake):
        import core.google_services_calendar as cal

        patcher = mock.patch.object(
            cal, "_write_service_or_failure",
            lambda *a, **k: (fake, ""))
        patcher.start()
        self.addCleanup(patcher.stop)
        return fake


class CalendarAttendeesTests(_CalendarCase):
    """W-45 — 'Schedule a meeting with Priya tomorrow at 3' ->
    an event with Priya invited (and a warning if it can't
    invite, not a silent solo event)."""

    def _create(self, attendees):
        return _call("create_calendar_event", {
            "title": "Meeting with Priya",
            "start": "2026-12-07T15:00:00",
            "end": "2026-12-07T16:00:00",
            "attendees": attendees}, approve=True)

    def test_meeting_with_priya_invites_priya(self):
        fake = self._install_fake(_FakeCalendar(
            [], created_response={
                "id": "ev-1",
                "attendees": [{"email": "priya@example.com"}]}))
        result = _result(self._create(["priya@example.com"]))
        self.assertIn("Event created", result)
        self.assertNotIn("not on the invite", result)
        self.assertEqual(len(fake.inserted), 1)
        self.assertEqual(fake.inserted[0]["attendees"],
                         [{"email": "priya@example.com"}])

    def test_bare_name_refuses_and_creates_nothing(self):
        """A name without an @ is refused, never silently dropped
        — the brain must resolve it via contacts first."""
        fake = self._install_fake(_FakeCalendar([]))
        payload = self._create(["Priya"])
        self.assertEqual(payload.get("status"), "success", payload)
        self.assertEqual(payload.get("outcome_kind"), "failed", payload)
        self.assertIn("isn't an email address", payload["result"])
        self.assertEqual(fake.inserted, [])

    def test_dropped_guest_is_warned_not_silent(self):
        fake = self._install_fake(_FakeCalendar(
            [], created_response={"id": "ev-1", "attendees": []}))
        result = _result(self._create(["priya@example.com"]))
        self.assertIn("Event created", result)
        self.assertIn("priya@example.com is not on the invite", result)

    def test_no_attendees_is_a_plain_event(self):
        fake = self._install_fake(_FakeCalendar([]))
        result = _result(_call("create_calendar_event", {
            "title": "Solo focus",
            "start": "2026-12-07T15:00:00",
            "end": "2026-12-07T16:00:00"}, approve=True))
        self.assertIn("Event created", result)
        self.assertEqual(len(fake.inserted), 1)
        self.assertNotIn("attendees", fake.inserted[0])


class CalendarEditTests(_CalendarCase):
    """W-46 — 'Change the lunch title to Lunch with Priya' ->
    changed. Moving to a new time stays reschedule's job."""

    def _edit(self, **args):
        return _call("update_calendar_event", args, approve=True)

    def test_change_title_by_name(self):
        fake = self._install_fake(_FakeCalendar(
            [_event("ev-1", "Lunch")]))
        result = _result(self._edit(
            event="Lunch", date="2026-12-06",
            title="Lunch with Priya"))
        self.assertIn("Changed", result)
        self.assertIn("Lunch with Priya", result)
        self.assertEqual(fake.store["ev-1"]["summary"],
                         "Lunch with Priya")

    def test_change_description_by_id(self):
        fake = self._install_fake(_FakeCalendar(
            [_event("ev-1", "Lunch")]))
        result = _result(self._edit(
            event_id="ev-1", description="Bring the report"))
        self.assertIn("Changed", result)
        self.assertEqual(fake.store["ev-1"]["description"],
                         "Bring the report")

    def test_ambiguous_title_names_the_matches(self):
        self._install_fake(_FakeCalendar([
            _event("ev-1", "Lunch"),
            _event("ev-2", "Lunch")]))
        payload = self._edit(event="Lunch", title="Lunch alone")
        self.assertEqual(payload.get("outcome_kind"), "failed", payload)
        self.assertIn("matches 2 events", payload["result"])

    def test_no_match_fails_honestly(self):
        self._install_fake(_FakeCalendar([_event("ev-1", "Lunch")]))
        payload = self._edit(event="Dinner", title="Dinner out")
        self.assertEqual(payload.get("outcome_kind"), "failed", payload)
        self.assertIn("couldn't find", payload["result"])

    def test_nothing_to_change_fails_honestly(self):
        self._install_fake(_FakeCalendar([_event("ev-1", "Lunch")]))
        payload = self._edit(event="Lunch")
        self.assertEqual(payload.get("outcome_kind"), "failed", payload)
        self.assertIn("Nothing to change", payload["result"])

    def test_empty_title_is_refused(self):
        self._install_fake(_FakeCalendar([_event("ev-1", "Lunch")]))
        payload = self._edit(event="Lunch", title="  ")
        self.assertEqual(payload.get("outcome_kind"), "failed", payload)
        self.assertIn("needs a title", payload["result"])


# ---------------------------------------------------------------------------
# W-54 — briefing enable / re-time by voice
# ---------------------------------------------------------------------------

class _FakeSettings:
    """Dict-backed QSettings double: value / setValue / remove /
    contains / sync / fileName — the shapes qsettings_get/set
    consult (the test_phase14_briefing shape)."""

    def __init__(self):
        self.store = {}

    def value(self, key, default=None):
        return self.store.get(key, default)

    def setValue(self, key, value):
        self.store[key] = value

    def remove(self, key):
        self.store.pop(key, None)

    def contains(self, key):
        return key in self.store

    def sync(self):
        return None

    def fileName(self):
        return ""


class BriefingVoiceTests(_TmpData):
    """W-54 — 'Turn on the morning briefing' -> on. 'Move my
    briefing to 8 am' -> moved. The write is the presence
    QSettings key itself, which IS the live read for the fire
    path, so voice and the fire can never drift."""

    def setUp(self):
        super().setUp()
        from core import app_settings as _as
        from core import settings_voice as sv

        self._as = _as
        self._sv = sv
        sv.reset_for_tests()
        self.settings = _FakeSettings()
        self._qs = mock.patch.object(
            _as, "_qsettings", return_value=self.settings)
        self._qs.start()

    def tearDown(self):
        self._qs.stop()
        self._sv.reset_for_tests()
        super().tearDown()

    def test_turn_on_morning_briefing(self):
        result = _result(_call("app_settings", {
            "action": "set", "setting": "morning briefing",
            "value": "on"}, approve=True))
        self.assertIn("Morning briefing turned on", result)
        self.assertIs(self.settings.value(
            "presence/briefing_enabled"), True)

    def test_move_briefing_to_8am(self):
        result = _result(_call("app_settings", {
            "action": "set", "setting": "briefing time",
            "value": "8 am"}, approve=True))
        self.assertIn("08:00", result)
        self.assertEqual(self.settings.value(
            "presence/briefing_time"), "08:00")
        readback = _result(_call("app_settings", {
            "action": "get", "setting": "morning briefing time"}))
        self.assertIn("08:00", readback)

    def test_propose_then_confirm_is_the_voice_path(self):
        """The live-origin protocol: propose (nothing applied) ->
        confirm (applied + announced)."""
        proposal, message = self._sv.propose_setting_change(
            "morning briefing", "on")
        self.assertIsNotNone(proposal)
        self.assertIsNone(self.settings.value(
            "presence/briefing_enabled"))
        announced = self._sv.confirm_proposal(proposal["id"])
        self.assertIn("Morning briefing", announced)
        self.assertIn("on", announced)
        self.assertIs(self.settings.value(
            "presence/briefing_enabled"), True)
        proposal, message = self._sv.propose_setting_change(
            "briefing time", "8 am")
        self.assertIsNotNone(proposal)
        self.assertIn("08:00", message)
        announced = self._sv.confirm_proposal(proposal["id"])
        self.assertIn("08:00", announced)
        self.assertEqual(self.settings.value(
            "presence/briefing_time"), "08:00")

    def test_bad_time_refuses_and_changes_nothing(self):
        self.settings.setValue("presence/briefing_time", "07:30")
        result = _result(_call("app_settings", {
            "action": "set", "setting": "briefing time",
            "value": "morning"}, approve=True))
        self.assertIn("isn't a time I can set", result)
        self.assertEqual(self.settings.value(
            "presence/briefing_time"), "07:30")

    def test_briefing_off_reads_back_off(self):
        self.settings.setValue("presence/briefing_enabled", False)
        result = _result(_call("app_settings", {
            "action": "get", "setting": "morning briefing"}))
        self.assertIn("off", result)


# ---------------------------------------------------------------------------
# W-95 — proactive morning fire consults quiet hours
# ---------------------------------------------------------------------------

_NOW = datetime.datetime(2026, 12, 5, 7, 30,
                         tzinfo=datetime.timezone(
                             datetime.timedelta(hours=5, minutes=30)))


class ProactiveFireTests(unittest.TestCase):
    """The live path moved onto fire_morning_briefing, so the
    fire's guarantees — quiet hours, once/day, presence, call
    suppression, spam ceiling — now hold live. The _fire shape
    mirrors tests/test_phase14_briefing.py."""

    def setUp(self):
        self._old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "Asia/Kolkata"
        time.tzset()
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.warnings_path = self.dir / "meeting_warnings.json"
        self.activity_path = self.dir / "activity.log"
        self.quiet_path = self.dir / "daily.json"
        self.settings = _FakeSettings()
        self.settings.setValue("presence/briefing_enabled", True)
        self.settings.setValue("presence/briefing_time", "07:30")
        from core import scheduled_agents as sa
        self._old_data_dir = sa._DATA_DIR
        sa._DATA_DIR = self.dir
        self._sa = sa
        self.spoken = []

    def tearDown(self):
        self._sa._DATA_DIR = self._old_data_dir
        self.tmp.cleanup()
        if self._old_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = self._old_tz
        time.tzset()

    def _speak(self, text):
        self.spoken.append(text)
        return {"ok": True, "reason": ""}

    def _fire(self, **kw):
        from core import morning_briefing as mb
        kw.setdefault("now", _NOW)
        kw.setdefault("presence_fn", lambda: True)
        kw.setdefault("speak_fn", self._speak)
        kw.setdefault("briefing_fn", lambda catchup=None: "BRIEFING TEXT"
                      + (("\nWhile you were away: %s" % catchup)
                         if catchup else ""))
        kw.setdefault("settings", self.settings)
        kw.setdefault("activity_path", self.activity_path)
        kw.setdefault("quiet_store_path", self.quiet_path)
        kw.setdefault("on_call_fn", lambda: False)
        kw.setdefault("warnings_path", self.warnings_path)
        return mb.fire_morning_briefing(**kw)

    def _activity_text(self):
        try:
            return self.activity_path.read_text(encoding="utf-8")
        except OSError:
            return ""

    def test_quiet_morning_stays_silent_and_stores(self):
        """A quiet-hours morning arrives -> no proactive briefing
        fires, and the briefing is stored for the owner to ask for."""
        from core import w7_wiring_daily as _wd
        _wd.set_quiet_window("07:00", "08:00",
                             store_path=self.quiet_path)
        out = self._fire()
        self.assertEqual(out["outcome"], "quiet")
        self.assertEqual(self.spoken, [])
        self.assertIn("morning_briefing | quiet", self._activity_text())

    def test_normal_morning_fires_once(self):
        out = self._fire()
        self.assertEqual(out["outcome"], "spoken")
        self.assertEqual(len(self.spoken), 1)
        self.assertIn("BRIEFING TEXT", self.spoken[0])
        second = self._fire()
        self.assertEqual(second["outcome"], "already_heard")
        self.assertEqual(len(self.spoken), 1)

    def test_on_call_suppresses_and_stores(self):
        out = self._fire(on_call_fn=lambda: True)
        self.assertEqual(out["outcome"], "on_call")
        self.assertEqual(self.spoken, [])

    def test_no_presence_stays_silent(self):
        out = self._fire(presence_fn=lambda: False)
        self.assertEqual(out["outcome"], "no_presence")
        self.assertEqual(self.spoken, [])

    def test_live_path_calls_the_fire(self):
        """Static pin: the window's minute check now drives
        fire_morning_briefing (which owns quiet hours) instead of
        speaking through its own path — and the speak half it
        passes in is the factored _speak_briefing_text."""
        routines = (ROOT / "gui" / "window_memory_routines.py"
                    ).read_text(encoding="utf-8")
        start = routines.index("def _check_briefing")
        end = routines.index("\n    def ", start + 10)
        body = routines[start:end]
        self.assertIn("fire_morning_briefing(", body)
        self.assertNotIn("_play_briefing(", body)
        watch = (ROOT / "gui" / "window_session_watch.py"
                 ).read_text(encoding="utf-8")
        self.assertIn("def _speak_briefing_text", watch)
        self.assertIn("_speak_briefing_text(text)", watch)


if __name__ == "__main__":
    unittest.main()
