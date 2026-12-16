"""Phase 16, item 16c — a perfect memory of your digital life:
the timeline.

The timeline is data/timeline.jsonl (90-day retention, daily
compaction) fed by the app-session recorder (foreground tick
stream, app NAME only), meeting stops (title + duration only),
and read at query time alongside the senses log, the disk
index by mtime, and the ledger. Recording is opt-in (R-16-3):
off until the owner says yes, asked once, remembered. No
keystrokes, no window titles, no clipboard, nothing leaves the
machine. All tests run against a temp DATA_DIR — the real
timeline is never touched.
"""

import os
import tempfile
import time
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

import core.confirm_gate as confirm_gate
from core import audit_chain as _chain
from core import injection
from core import disk_index as _di
from core import senses_log as _sl
from core.funnel.tool_classification import classify_call, tool_tier
from core.funnel.tools_gate import _needs_confirmation
from core.funnel.tools_registry import tools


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


class _TmpData(unittest.TestCase):
    def setUp(self):
        injection.clear_taint(force=True)
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)
        self._cfg = mock.patch("core.config.DATA_DIR",
                               str(self.data_dir))
        self._cfg.start()
        # disk_index binds DATA_DIR at import time, so the config
        # patch alone does not redirect its database.
        self._di_cfg = mock.patch.object(_di, "DATA_DIR",
                                         str(self.data_dir))
        self._di_cfg.start()
        self._sl_cfg = mock.patch.object(
            _sl, "DATA_DIR", str(self.data_dir))
        self._sl_cfg.start()
        # The opt-in change writes one audit-chain line (the
        # privacy ledger); point the chain at the temp dir too.
        _chain.configure(data_dir=self.data_dir)
        _sl.reset_session_state()

    def tearDown(self):
        _chain.reset_configuration()
        self._sl_cfg.stop()
        self._di_cfg.stop()
        self._cfg.stop()
        _sl.reset_session_state()
        self._tmp.cleanup()

    def _opt_in(self):
        _sl.set_timeline_opt_in(True, data_dir=self.data_dir)


class TestResolveDayRange(_TmpData):
    def test_today_yesterday_iso(self):
        ref = date(2026, 12, 5)  # a Saturday
        self.assertEqual(_sl.resolve_day_range("today", today=ref),
                         (ref, ref, "today"))
        self.assertEqual(
            _sl.resolve_day_range("yesterday", today=ref),
            (date(2026, 12, 4), date(2026, 12, 4), "yesterday"))
        self.assertEqual(
            _sl.resolve_day_range("2026-12-01", today=ref),
            (date(2026, 12, 1), date(2026, 12, 1), "2026-12-01"))

    def test_last_tuesday_is_the_most_recent_one(self):
        ref = date(2026, 12, 5)  # Saturday
        start, end, label = _sl.resolve_day_range(
            "last Tuesday", today=ref)
        self.assertEqual((start, end), (date(2026, 12, 1),
                                        date(2026, 12, 1)))
        self.assertEqual(label, "last tuesday")

    def test_last_tuesday_on_a_tuesday_is_seven_days_ago(self):
        ref = date(2026, 12, 1)  # a Tuesday
        start, _end, _label = _sl.resolve_day_range(
            "last Tuesday", today=ref)
        self.assertEqual(start, date(2026, 11, 24))

    def test_in_march_this_year_and_last_month(self):
        ref = date(2026, 12, 5)
        start, end, label = _sl.resolve_day_range(
            "in March", today=ref)
        self.assertEqual((start, end, label),
                         (date(2026, 3, 1), date(2026, 3, 31),
                          "March 2026"))
        start, end, _label = _sl.resolve_day_range(
            "last month", today=ref)
        self.assertEqual((start, end),
                         (date(2026, 11, 1), date(2026, 11, 30)))

    def test_unparseable_is_none(self):
        self.assertIsNone(_sl.resolve_day_range("sometime", today=date(2026, 12, 5)))
        self.assertIsNone(_sl.resolve_day_range("", today=date(2026, 12, 5)))


class TestTimelineStore(_TmpData):
    def test_append_read_and_corrupt_lines(self):
        _sl.append_timeline_event(
            "app_session", "chrome.exe for 1 hour",
            ts=datetime(2026, 12, 1, 10, 0), app="chrome.exe",
            duration_s=3600, data_dir=self.data_dir)
        _sl.append_timeline_event(
            "meeting", "meeting: standup (30 min)",
            ts=datetime(2026, 12, 1, 11, 0), duration_s=1800,
            data_dir=self.data_dir)
        # A corrupt line must not break the read.
        path = self.data_dir / "timeline.jsonl"
        with path.open("a", encoding="utf-8") as fh:
            fh.write("{not json\n")
        rows = _sl.read_timeline(date(2026, 12, 1), date(2026, 12, 1),
                                 data_dir=self.data_dir)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["kind"], "app_session")
        # A later day is out of range.
        self.assertEqual(_sl.read_timeline(
            date(2026, 12, 2), date(2026, 12, 2),
            data_dir=self.data_dir), [])

    def test_compact_drops_old_rows(self):
        old = datetime(2026, 8, 1, 10, 0)
        new = datetime(2026, 12, 1, 10, 0)
        _sl.append_timeline_event("app_session", "old", ts=old,
                                  app="old.exe", duration_s=600,
                                  data_dir=self.data_dir)
        _sl.append_timeline_event("app_session", "new", ts=new,
                                  app="new.exe", duration_s=600,
                                  data_dir=self.data_dir)
        result = _sl.compact_timeline(
            data_dir=self.data_dir,
            now=datetime(2026, 12, 5, 12, 0))
        self.assertEqual(result, {"kept": 1, "dropped": 1})
        rows = _sl.read_timeline(date(2026, 1, 1), date(2026, 12, 31),
                                 data_dir=self.data_dir)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["app"], "new.exe")

    def test_forget_one_day_only(self):
        for day in (1, 2):
            _sl.append_timeline_event(
                "app_session", "day %d" % day,
                ts=datetime(2026, 12, day, 10, 0), app="app.exe",
                duration_s=600, data_dir=self.data_dir)
        result = _sl.forget_timeline_day(date(2026, 12, 1),
                                         data_dir=self.data_dir)
        self.assertEqual(result["deleted"], 1)
        self.assertEqual(result["day"], "2026-12-01")
        rows = _sl.read_timeline(date(2026, 12, 1), date(2026, 12, 31),
                                 data_dir=self.data_dir)
        self.assertEqual(len(rows), 1)
        # Forgetting an empty day deletes nothing and says so.
        result = _sl.forget_timeline_day("2026-12-03",
                                         data_dir=self.data_dir)
        self.assertEqual(result["deleted"], 0)


class TestOptIn(_TmpData):
    def test_default_is_opt_out_and_asked_once(self):
        self.assertFalse(_sl.timeline_opt_in(self.data_dir))
        self.assertEqual(_sl.timeline_settings(self.data_dir),
                         {"opt_in": False, "asked": False})
        result = _sl.set_timeline_opt_in(True, data_dir=self.data_dir)
        self.assertEqual(result, {"opt_in": True, "asked": True})
        self.assertTrue(_sl.timeline_opt_in(self.data_dir))
        # The opt-in change is ledgered (one audit-chain line in
        # the shared records store, not a separate audit file).
        chain = self.data_dir / "records.jsonl"
        self.assertTrue(chain.exists())
        self.assertIn("timeline_recording",
                      chain.read_text(encoding="utf-8"))

    def test_recorder_does_not_start_until_opt_in(self):
        _sl.record_foreground("chrome.exe",
                              now=datetime(2026, 12, 5, 10, 0),
                              data_dir=self.data_dir)
        _sl.flush_session(now=datetime(2026, 12, 5, 11, 0),
                          data_dir=self.data_dir)
        self.assertEqual(_sl.read_timeline(
            date(2026, 12, 5), date(2026, 12, 5),
            data_dir=self.data_dir), [])


class TestSessionRecorder(_TmpData):
    def test_app_change_closes_the_session(self):
        self._opt_in()
        t0 = datetime(2026, 12, 5, 10, 0)
        _sl.record_foreground("chrome.exe", now=t0,
                              data_dir=self.data_dir)
        _sl.record_foreground("chrome.exe", now=t0 + timedelta(minutes=5),
                              data_dir=self.data_dir)
        _sl.record_foreground("chrome.exe", now=t0 + timedelta(minutes=10),
                              data_dir=self.data_dir)
        _sl.record_foreground("word.exe", now=t0 + timedelta(minutes=31),
                              data_dir=self.data_dir)
        _sl.flush_session(now=t0 + timedelta(minutes=45),
                          data_dir=self.data_dir)
        rows = _sl.read_timeline(date(2026, 12, 5), date(2026, 12, 5),
                                 data_dir=self.data_dir)
        self.assertEqual([r["app"] for r in rows],
                         ["chrome.exe", "word.exe"])
        self.assertEqual(rows[0]["duration_s"], 31 * 60)
        self.assertEqual(rows[1]["duration_s"], 14 * 60)

    def test_idle_gap_closes_the_session(self):
        self._opt_in()
        t0 = datetime(2026, 12, 5, 10, 0)
        _sl.record_foreground("chrome.exe", now=t0,
                              data_dir=self.data_dir)
        _sl.record_foreground("chrome.exe", now=t0 + timedelta(minutes=5),
                              data_dir=self.data_dir)
        # 25 minutes after the last sighting (past the 20-minute
        # away boundary) the same app is a NEW session — and the
        # first session ends at its last sighting (10:05), not
        # at now, so the away gap is never claimed as work.
        _sl.record_foreground("chrome.exe",
                              now=t0 + timedelta(minutes=30),
                              data_dir=self.data_dir)
        _sl.flush_session(now=t0 + timedelta(minutes=31),
                          data_dir=self.data_dir)
        rows = _sl.read_timeline(date(2026, 12, 5), date(2026, 12, 5),
                                 data_dir=self.data_dir)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["duration_s"], 5 * 60)
        self.assertEqual(rows[1]["duration_s"], 60)

    def test_short_sessions_are_not_recorded(self):
        self._opt_in()
        t0 = datetime(2026, 12, 5, 10, 0)
        _sl.record_foreground("chrome.exe", now=t0,
                              data_dir=self.data_dir)
        _sl.record_foreground("word.exe", now=t0 + timedelta(seconds=30),
                              data_dir=self.data_dir)
        _sl.flush_session(now=t0 + timedelta(seconds=40),
                          data_dir=self.data_dir)
        # The 30-second Chrome visit is below the 60-second floor.
        rows = _sl.read_timeline(date(2026, 12, 5), date(2026, 12, 5),
                                 data_dir=self.data_dir)
        self.assertEqual(rows, [])


class TestByDateQuery(_TmpData):
    def _seed_last_tuesday(self):
        self._opt_in()
        tuesday = datetime(2026, 12, 1, 10, 0)
        _sl.append_timeline_event(
            "app_session", "chrome.exe for 1 hour", ts=tuesday,
            app="chrome.exe", duration_s=3600, data_dir=self.data_dir)
        _sl.append_timeline_event(
            "app_session", "word.exe for 30 minutes",
            ts=tuesday + timedelta(hours=1), app="word.exe",
            duration_s=1800, data_dir=self.data_dir)
        _sl.append_timeline_event(
            "meeting", "meeting: standup (30 min)",
            ts=tuesday + timedelta(hours=2), duration_s=1800,
            data_dir=self.data_dir)

    def test_last_tuesday_summary_names_apps_and_meeting(self):
        self._seed_last_tuesday()
        answer = _sl.ask_timeline(
            "what was I working on last Tuesday?",
            data_dir=self.data_dir, today=date(2026, 12, 5))
        self.assertIn("chrome.exe for 1 hour", answer)
        self.assertIn("word.exe for 30 minutes", answer)
        self.assertIn("meeting: standup", answer)

    def test_empty_day_says_so(self):
        self._opt_in()
        answer = _sl.ask_timeline(
            "what was I working on yesterday?",
            data_dir=self.data_dir, today=date(2026, 12, 5))
        self.assertIn("nothing recorded", answer)

    def test_unrecorded_day_says_recording_is_off(self):
        answer = _sl.ask_timeline(
            "what was I working on last Tuesday?",
            data_dir=self.data_dir, today=date(2026, 12, 5))
        self.assertIn("I wasn't recording then", answer)
        self.assertIn("recording is off", answer)

    def test_no_date_is_an_honest_ask(self):
        answer = _sl.ask_timeline("what was I doing?",
                                  data_dir=self.data_dir,
                                  today=date(2026, 12, 5))
        self.assertIn("couldn't read a date", answer)

    def test_document_query_finds_by_mtime(self):
        # One file, changed in March, indexed by the disk index.
        docs = self.data_dir / "docs"
        docs.mkdir()
        target = docs / "budget-plan.txt"
        target.write_text("annual budget plan totals\n",
                          encoding="utf-8")
        march = datetime(2026, 3, 12, 10, 0).timestamp()
        os.utime(target, (march, march))
        result = _di.index_files(folders=str(docs))
        self.assertIn("1", result)
        answer = _sl.ask_timeline(
            "find that document I was editing in March",
            data_dir=self.data_dir, today=date(2026, 12, 5))
        self.assertIn("budget-plan.txt", answer)
        self.assertIn("2026-03-12", answer)
        # And the mtime wrapper itself, direct:
        found = _di.search_files_by_mtime(date(2026, 3, 1),
                                          date(2026, 3, 31))
        self.assertEqual([f["name"] for f in found],
                         ["budget-plan.txt"])

    def test_document_query_with_no_index_says_so(self):
        answer = _sl.ask_timeline(
            "find that document I was editing in March",
            data_dir=self.data_dir, today=date(2026, 12, 5))
        self.assertIn("no file you changed in March 2026", answer)


class TestVoiceTimeline(_TmpData):
    def test_ask_is_a_read_and_answers(self):
        self._opt_in()
        yesterday = datetime.now() - timedelta(days=1)
        _sl.append_timeline_event(
            "app_session", "chrome.exe for 2 hours",
            ts=yesterday, app="chrome.exe", duration_s=7200,
            data_dir=self.data_dir)
        self.assertFalse(_needs_confirmation(
            "ask_timeline", {"query": "what was I working on yesterday?"}))
        kind = classify_call(
            "ask_timeline", {"query": "what was I working on yesterday?"})
        self.assertTrue(kind.is_read)
        speech = _result(_call(
            "ask_timeline",
            {"query": "what was I working on yesterday?"}))
        self.assertIn("chrome.exe for 2 hours", speech)

    def test_forget_asks_first_then_deletes(self):
        self._opt_in()
        yesterday = datetime.now() - timedelta(days=1)
        _sl.append_timeline_event(
            "app_session", "chrome.exe for 2 hours",
            ts=yesterday, app="chrome.exe", duration_s=7200,
            data_dir=self.data_dir)
        self.assertTrue(_needs_confirmation(
            "forget_timeline_day", {"day": "yesterday"}))
        payload = _call("forget_timeline_day", {"day": "yesterday"})
        self.assertEqual(payload.get("kind"), "not_confirmed")
        speech = _result(_call("forget_timeline_day",
                               {"day": "yesterday"}, approve=True))
        self.assertIn("Forgot", speech)
        self.assertIn("1 timeline entry deleted", speech)
        # A re-query proves the deletion.
        speech = _result(_call(
            "ask_timeline",
            {"query": "what was I working on yesterday?"}))
        self.assertIn("nothing recorded", speech)

    def test_recording_status_is_free_on_off_gate(self):
        # Status is a free read even before opt-in.
        self.assertFalse(_needs_confirmation(
            "timeline_recording", {"action": "status"}))
        speech = _result(_call("timeline_recording",
                               {"action": "status"}))
        self.assertIn("haven't asked you yet", speech)
        # On/off ask first.
        self.assertTrue(_needs_confirmation(
            "timeline_recording", {"action": "on"}))
        self.assertTrue(_needs_confirmation(
            "timeline_recording", {"action": "off"}))
        speech = _result(_call("timeline_recording",
                               {"action": "on"}, approve=True))
        self.assertIn("recording is on", speech)
        speech = _result(_call("timeline_recording",
                               {"action": "status"}))
        self.assertIn("recording is on", speech)

    def test_classification(self):
        kind = classify_call("forget_timeline_day", {"day": "yesterday"})
        self.assertTrue(kind.needs_confirmation)
        self.assertEqual(tool_tier(
            "forget_timeline_day", {"day": "yesterday"})[0], "T2")
        kind = classify_call("timeline_recording", {"action": "on"})
        self.assertTrue(kind.needs_confirmation)
        self.assertEqual(tool_tier(
            "timeline_recording", {"action": "on"})[0], "T2")
        kind = classify_call("timeline_recording", {"action": "status"})
        self.assertFalse(kind.needs_confirmation)
        self.assertTrue(kind.is_read)


class TestTimings(_TmpData):
    def test_measured_timings(self):
        self._opt_in()
        for i in range(50):
            _sl.append_timeline_event(
                "app_session", "app %d" % i,
                ts=datetime(2026, 12, 1, 10, 0) + timedelta(minutes=i),
                app="app%d.exe" % i, duration_s=600,
                data_dir=self.data_dir)
        started = time.perf_counter()
        answer = _sl.ask_timeline(
            "what was I working on last Tuesday?",
            data_dir=self.data_dir, today=date(2026, 12, 5))
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        self.assertIn("app", answer)
        print("\n  MEASURED (headless Linux, 50 timeline rows, "
              "synthetic data): ask_timeline %.2f ms" % elapsed_ms)
        started = time.perf_counter()
        _sl.forget_timeline_day(date(2026, 12, 1),
                                data_dir=self.data_dir)
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        print("  MEASURED (headless Linux, 50 rows): "
              "forget_timeline_day %.2f ms" % elapsed_ms)


if __name__ == "__main__":
    unittest.main()
