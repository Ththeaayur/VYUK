"""Phase 18 §1 — privacy ledger tests.

The ledger is a view + event kind over the existing hash chain
(core/record_family.py record_egress, kind "egress"): every egress
emits one entry at the call site that sends it, in plain language
from the privacy_copy sentence table. Tests redirect the chain
store to a tmp dir (the Phase 10 merge lesson: never share a
worktree's data/ across verification runs).
"""

import datetime
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import privacy_copy as pc  # noqa: E402
from core import record_family as rf  # noqa: E402


def _today() -> str:
    return datetime.datetime.now().astimezone().date().isoformat()


class LedgerSentenceTests(unittest.TestCase):
    def test_known_pair_renders_plan_example(self):
        sentence = pc.ledger_sentence(
            "gemini-cloud", "words+memory-context",
            when="2026-12-05T14:31:00", purpose="to answer")
        self.assertIn(
            "your words + memory facts (pinned, recent, and "
            "matching ones)", sentence)
        self.assertIn("Gemini", sentence)
        self.assertIn("14:31", sentence)
        self.assertIn("to answer", sentence)

    def test_screenshot_pair_names_vision_destination(self):
        sentence = pc.ledger_sentence(
            "gemini-vision", "screenshot", when="2026-12-05T14:32:00",
            purpose="last vision rung — to find what you asked for")
        self.assertIn("1 screenshot", sentence)
        self.assertIn("Gemini (vision)", sentence)

    def test_unknown_destination_renders_loud(self):
        sentence = pc.ledger_sentence(
            "mystery-host", "words", when="2026-12-05T14:31:00")
        self.assertIn(pc.UNLABELLED_EGRESS, sentence)
        self.assertIn("unlabelled egress", sentence)

    def test_unknown_what_renders_loud(self):
        sentence = pc.ledger_sentence("gemini-cloud", "telepathy")
        self.assertIn(pc.UNLABELLED_EGRESS, sentence)

    def test_url_destination_is_never_a_destination(self):
        self.assertFalse(
            pc.is_known_egress_destination(
                "https://example.com/send?key=abc"))
        self.assertFalse(
            pc.is_known_egress_destination("example.com/path"))
        self.assertTrue(
            pc.is_known_egress_destination("byok:openai"))
        self.assertFalse(pc.is_known_egress_destination("byok:"))
        sentence = pc.ledger_sentence(
            "https://example.com/send?key=abc", "words")
        self.assertIn(pc.UNLABELLED_EGRESS, sentence)

    def test_byok_destination_names_the_provider(self):
        sentence = pc.ledger_sentence(
            "byok:openai", "words", when="2026-12-05T14:31:00")
        self.assertIn("openai", sentence)
        self.assertNotIn(pc.UNLABELLED_EGRESS, sentence)

    def test_private_line_is_its_own_sentence(self):
        self.assertEqual(
            pc.ledger_sentence("private", "private-turn"),
            pc.PRIVATE_TURN_LINE)
        self.assertNotIn("screenshot", pc.PRIVATE_TURN_LINE)
        self.assertNotIn("words", pc.PRIVATE_TURN_LINE)

    def test_bytes_bands(self):
        self.assertEqual(pc.egress_bytes_band(10), "<1KB")
        self.assertEqual(pc.egress_bytes_band(50000), "1–100KB")
        self.assertEqual(pc.egress_bytes_band(500000), ">100KB")
        self.assertEqual(pc.egress_bytes_band("nonsense"), "unknown")


class LedgerRecordTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        rf.configure(data_dir=self._tmp.name)
        rf._private_line_written = False
        # Private mode reads core.config live; keep it off here.
        from core import config as _cfg

        self._cfg = _cfg
        self._old_private = getattr(_cfg.config, "private_mode", False)
        _cfg.config.private_mode = False

    def tearDown(self):
        self._cfg.config.private_mode = self._old_private
        rf.reset_configuration()
        self._tmp.cleanup()

    def test_record_egress_writes_one_typed_entry(self):
        entry_id = rf.record_egress(
            "gemini-cloud", "words+memory-context", purpose="to answer",
            bytes_band="1–100KB", when="2026-12-05T14:31:00")
        self.assertTrue(entry_id)
        entries = rf.read_ledger()
        self.assertEqual(len(entries), 1)
        data = entries[0]["data"]
        self.assertEqual(data["destination"], "gemini-cloud")
        self.assertEqual(data["what"], "words+memory-context")
        self.assertEqual(data["bytes_band"], "1–100KB")
        self.assertIn("Gemini", data["why"])
        self.assertIn("taint", data)

    def test_unlabelled_egress_is_recorded_not_dropped(self):
        rf.record_egress("https://evil.example/x?k=1", "words")
        entries = rf.read_ledger()
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["data"]["destination"], "unlabelled")
        self.assertIn(pc.UNLABELLED_EGRESS, entries[0]["data"]["why"])

    def test_secret_shaped_purpose_is_masked(self):
        rf.record_egress(
            "gemini-cloud", "words",
            purpose="key sk-proj-abcdefghij1234567890")
        entry = rf.read_ledger()[0]["data"]
        self.assertNotIn("sk-proj-abcdefghij1234567890", entry["why"])
        self.assertNotIn("sk-proj-abcdefghij1234567890",
                         entry["purpose"])
        self.assertIn("•••", entry["purpose"])

    def test_chain_verifies_after_ledger_session(self):
        rf.record_egress("gemini-cloud", "words")
        rf.record_egress("gemini-vision", "screenshot")
        rf.record_egress("google-gmail", "email", purpose="you approved it")
        self.assertTrue(rf.verify_chain())
        self.assertEqual(len(rf.read_ledger()), 3)

    def test_summary_counts_by_destination_and_newest_three(self):
        rf.record_egress("gemini-cloud", "words",
                         when="2026-12-05T10:00:00")
        rf.record_egress("gemini-cloud", "words",
                         when="2026-12-05T11:00:00")
        rf.record_egress("google-calendar", "calendar-event",
                         when="2026-12-05T12:00:00")
        summary = rf.ledger_summary()
        self.assertEqual(summary["total"], 3)
        self.assertEqual(summary["by_destination"]["Gemini"], 2)
        self.assertEqual(
            summary["by_destination"]["Google Calendar"], 1)
        self.assertEqual(len(summary["newest"]), 3)
        self.assertTrue(summary["verdict"]["ok"])

    def test_voice_summary_empty_day(self):
        self.assertEqual(
            rf.ledger_voice_summary(),
            "Nothing left this machine today.")

    def test_voice_summary_names_counts_and_latest(self):
        rf.record_egress("gemini-cloud", "words",
                         when="2026-12-05T10:00:00", purpose="to answer")
        rf.record_egress("google-gmail", "email",
                         when="2026-12-05T11:00:00",
                         purpose="you approved it")
        text = rf.ledger_voice_summary()
        self.assertIn("2 things left this machine", text)
        self.assertIn("1 to Gmail", text)
        self.assertIn("1 to Gemini", text)
        self.assertIn("The latest:", text)

    def test_day_filter(self):
        rf.record_egress("gemini-cloud", "words",
                         when="2026-12-04T10:00:00")
        rf.record_egress("gemini-cloud", "words",
                         when="2026-12-05T10:00:00")
        self.assertEqual(len(rf.ledger_entries(day="2026-12-05")), 1)
        self.assertEqual(len(rf.ledger_entries(day="2026-12-04")), 1)
        self.assertEqual(len(rf.ledger_entries(day="2026-12-06")), 0)

    def test_private_mode_writes_one_line_no_payload(self):
        self._cfg.config.private_mode = True
        first = rf.record_egress("gemini-cloud", "words")
        second = rf.record_egress("google-gmail", "email")
        self.assertTrue(first)
        self.assertEqual(second, "")
        entries = rf.read_ledger()
        self.assertEqual(len(entries), 1)
        data = entries[0]["data"]
        self.assertEqual(data["destination"], "private")
        self.assertEqual(data["what"], "private-turn")
        self.assertEqual(data["why"], pc.PRIVATE_TURN_LINE)
        self.assertTrue(data.get("private"))
        # The voice summary names the private turn, no payload.
        text = rf.ledger_voice_summary()
        self.assertIn("private turn", text)
        self.assertNotIn("Gemini", text)
        # A new private session (off then on) gets its own line.
        self._cfg.config.private_mode = False
        rf.record_egress("gemini-cloud", "words")
        self._cfg.config.private_mode = True
        rf.record_egress("gemini-cloud", "words")
        self.assertEqual(len(rf.read_ledger()), 3)


class EmissionSiteTests(unittest.TestCase):
    """Each egress in the §1a inventory emits exactly one entry
    at the call site that sends it (fail-before: no entry)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        rf.configure(data_dir=self._tmp.name)
        rf._private_line_written = False
        from core import config as _cfg

        self._cfg = _cfg
        self._old_private = getattr(_cfg.config, "private_mode", False)
        _cfg.config.private_mode = False

    def tearDown(self):
        self._cfg.config.private_mode = self._old_private
        rf.reset_configuration()
        self._tmp.cleanup()

    def test_groq_text_turn_emits_one_entry(self):
        from core.voice import cloud_text_turn as _turn

        mixin = _turn.GroqSessionTurnMixin()
        # Merged tree (Phase 11): the turn is parameterized by
        # provider — the module-level _groq_model/_groq_api_key
        # are gone. The bare mixin carries no provider methods
        # (production composes it with GroqSessionLifecycleMixin),
        # so pin them on the instance: groq by default, the
        # Phase 18 literal destination "groq-cloud".
        mixin._provider_id = lambda: "groq"
        mixin._provider_model = lambda: "llama-3.3-70b-versatile"
        mixin._provider_key = lambda: "fake"
        mixin._provider_chat_url = lambda: (
            "https://api.groq.com/openai/v1/chat/completions")
        mixin._provider_shape = lambda: "chat"
        mixin._provider_extra_payload = lambda: {}
        orig_post = _turn._post_json
        orig_preflight = _turn._cost_preflight_or_raise
        orig_record = _turn._cost_record
        try:
            _turn._post_json = lambda url, key, payload: (
                200, {"choices": [{"message": {"content": "hi"}}],
                      "usage": {"prompt_tokens": 10,
                                "completion_tokens": 2}})
            _turn._cost_preflight_or_raise = lambda *a, **k: None
            _turn._cost_record = lambda *a, **k: None
            status, _parsed = mixin._chat_completion(
                [{"role": "user", "content": "hello"}])
        finally:
            _turn._post_json = orig_post
            _turn._cost_preflight_or_raise = orig_preflight
            _turn._cost_record = orig_record
        self.assertEqual(status, 200)
        entries = rf.read_ledger()
        self.assertEqual(len(entries), 1)
        data = entries[0]["data"]
        self.assertEqual(data["destination"], "groq-cloud")
        self.assertEqual(data["what"], "words+memory-context")
        self.assertIn("to answer your turn", data["why"])

    def test_gemini_vision_rung_emits_one_entry(self):
        import json as _json

        from core import click_anywhere_tool as _cat
        from core import gemini_oauth as _oauth

        orig_token = _oauth.get_access_token
        body = _json.dumps({"candidates": [{"content": {"parts": [
            {"text": '{"x": 500, "y": 500}'}
        ]}}]}).encode("utf-8")

        class _Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self, n=-1):
                return body

        try:
            _oauth.get_access_token = lambda: "fake-token"
            point, error = _cat.gemini_ground_call(
                b"\xff\xd8fake-jpeg", "Save button",
                opener=lambda req, timeout=None: _Resp())
        finally:
            _oauth.get_access_token = orig_token
        self.assertIsNone(error)
        self.assertEqual(point, {"x": 500, "y": 500})
        entries = rf.read_ledger()
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["data"]["destination"],
                         "gemini-vision")
        self.assertEqual(entries[0]["data"]["what"], "screenshot")

    def test_vision_transport_failure_records_nothing(self):
        from core import click_anywhere_tool as _cat
        from core import gemini_oauth as _oauth

        orig_token = _oauth.get_access_token
        try:
            _oauth.get_access_token = lambda: "fake-token"

            def _boom(req, timeout=None):
                raise ConnectionError("down")

            point, error = _cat.gemini_ground_call(
                b"\xff\xd8fake-jpeg", "Save button", opener=_boom)
        finally:
            _oauth.get_access_token = orig_token
        self.assertIsNone(point)
        self.assertEqual(rf.read_ledger(), [])

    def test_gmail_send_emits_one_entry(self):
        import core.google_services_gmail as _gmail

        class _Send:
            def execute(self):
                return {"id": "msg-1"}

        class _Messages:
            def send(self, userId=None, body=None):
                return _Send()

        class _Users:
            def messages(self):
                return _Messages()

        class _Svc:
            def users(self):
                return _Users()

        orig = _gmail._write_service_or_failure
        try:
            _gmail._write_service_or_failure = lambda *a, **k: (_Svc(),
                                                                None)
            result = _gmail.send_email(
                to="a@example.com", subject="hi", body="hello")
        finally:
            _gmail._write_service_or_failure = orig
        self.assertIn("Email sent", result)
        entries = rf.read_ledger()
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["data"]["destination"],
                         "google-gmail")
        self.assertEqual(entries[0]["data"]["what"], "email")
        self.assertIn("you approved it", entries[0]["data"]["why"])
        # The ledger never carries the address or the subject.
        self.assertNotIn("a@example.com", entries[0]["data"]["why"])

    def test_calendar_create_emits_one_entry(self):
        import core.google_services_calendar as _cal

        class _Insert:
            def execute(self):
                return {"id": "ev-1",
                        "start": {"dateTime":
                                  "2026-12-05T10:00:00"},
                        "end": {"dateTime":
                                "2026-12-05T10:30:00"}}

        class _Events:
            def insert(self, calendarId=None, body=None):
                return _Insert()

        class _Svc:
            def events(self):
                return _Events()

        orig = _cal._write_service_or_failure
        try:
            _cal._write_service_or_failure = lambda *a, **k: (_Svc(),
                                                              None)
            result = _cal.create_event(
                title="Standup", start="2026-12-05T10:00:00",
                end="2026-12-05T10:30:00")
        finally:
            _cal._write_service_or_failure = orig
        self.assertIn("Event created", result)
        entries = rf.read_ledger()
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["data"]["destination"],
                         "google-calendar")
        self.assertEqual(entries[0]["data"]["what"], "calendar-event")

    def test_get_activity_log_carries_the_ledger(self):
        from core.desktop import control_system as _cs

        log_dir = Path(self._tmp.name)
        (log_dir / "activity.log").write_text(
            "2026-12-05T10:00:00 | send_email | ok\n", encoding="utf-8")
        orig_dir = _cs._DATA_DIR
        try:
            _cs._DATA_DIR = log_dir
            rf.record_egress("gemini-cloud", "words",
                             purpose="to answer")
            out = _cs.get_activity_log(lines=20)
        finally:
            _cs._DATA_DIR = orig_dir
        self.assertIn("send_email", out)
        self.assertIn("What left this machine (privacy ledger):", out)
        self.assertIn("Sent your words to Gemini", out)

    def test_unified_feed_egress_source_is_opt_in(self):
        from core import activity_feed as _af

        rf.record_egress("gemini-cloud", "words", purpose="to answer")
        default = _af.read_unified(
            limit=50, data_dir=Path(self._tmp.name))
        self.assertFalse(any(e.get("source") == "egress"
                             for e in default))
        with_egress = _af.read_unified(
            limit=50, data_dir=Path(self._tmp.name),
            include=("activity", "ledger", "cost", "log", "egress"))
        self.assertTrue(any(e.get("source") == "egress"
                            for e in with_egress))


class FirstRunFeedbackTests(unittest.TestCase):
    """Phase 18 §6a (I4): the one first-run answer, in the chain."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        rf.configure(data_dir=self._tmp.name)

    def tearDown(self):
        rf.reset_configuration()
        self._tmp.cleanup()

    def test_yes_records_without_excerpt(self):
        entry_id = rf.record_first_run_feedback(
            "yes", task="open Notepad and type my name")
        self.assertTrue(entry_id)
        entries = rf.read_events("first-run-feedback")
        self.assertEqual(len(entries), 1)
        data = entries[0]["data"]
        self.assertEqual(data["answer"], "yes")
        self.assertEqual(data["task"], "open Notepad and type my name")
        self.assertEqual(data["ledger_excerpt"], [])

    def test_not_quite_attaches_ledger_entries_since_task(self):
        # An egress before the task is not attached; one after is.
        rf.record_egress("gemini-cloud", "words", purpose="before",
                         when="2026-12-05T10:00:00+00:00")
        rf.record_egress("gemini-cloud", "words", purpose="after",
                         when="2026-12-05T10:02:00+00:00")
        rf.record_first_run_feedback(
            "not_quite", task="open Notepad and type my name",
            since="2026-12-05T10:01:00+00:00")
        data = rf.read_events("first-run-feedback")[0]["data"]
        self.assertEqual(data["answer"], "not_quite")
        joined = " ".join(data["ledger_excerpt"])
        self.assertIn("after", joined)
        self.assertNotIn("before", joined)

    def test_unknown_answer_is_not_a_yes(self):
        rf.record_first_run_feedback(
            "maybe", task="open Notepad and type my name")
        data = rf.read_events("first-run-feedback")[0]["data"]
        self.assertEqual(data["answer"], "not_quite")

    def test_not_quite_without_since_carries_no_excerpt(self):
        rf.record_egress("gemini-cloud", "words", purpose="to answer")
        rf.record_first_run_feedback(
            "not_quite", task="open Notepad and type my name")
        data = rf.read_events("first-run-feedback")[0]["data"]
        self.assertEqual(data["ledger_excerpt"], [])


if __name__ == "__main__":
    unittest.main()
