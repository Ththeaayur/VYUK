import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import changelog, coach, feedback_report, first_run_feedback
from core import wave4e_voice_tools as wave4e
from core.funnel.tools_registry import tools as registry
from core.funnel.toolbox_tokens import rank_tools_keyword

EXPECTED_TOOL = {
    "Send a WhatsApp message": "social_send",
    "Check my calendar": "get_todays_schedule",
    "Add a calendar event": "create_calendar_event",
    "Send an email": "send_email",
    "Set a timer": "set_timer",
    "Remind me": "set_reminder",
    "Analyse a file": "ask_about_file",
    "Find something in my files": "find_files",
    "Research a topic": "research_writeup",
    "Build a spreadsheet": "write_spreadsheet",
    "Fix a bug in code": "fix_failing_test",
    "Build an app": "write_file",
    "Compare hotels online": "web_search",
    "Call someone": "phone_link_call",
    "Take a note": "notes",
    "Open an app": "launch_application",
    "Click something on screen": "click_text",
    "What is on my screen?": "ask_screen",
    "Control music": "play_music",
    "Check the weather": "get_weather",
    "Check my battery": "battery_info",
    "Work on a document": "open_path",
    "Find a spreadsheet": "find_files",
    "Read a PDF": "ask_about_file",
    "Search the web": "web_search",
    "Go to a website": "open_url",
    "Type into a form": "type_text",
    "Run a program": "run_command",
    "Create a file": "file_control",
    "Check my PC's health": "get_system_info",
    "Turn on hands-free mode": "enter_hands_free",
    "Report a problem": "give_feedback",
}

CHIPS = {
    "What can you do?": "what_can_i_say",
    "What's on my screen?": "ask_screen",
    "Take a screenshot": "take_screenshot",
    "Remind me in 10 min": "set_reminder",
    "Open Notepad and type my name": "launch_application",
    "What time is it?": "get_current_time_date",
    "Open Calculator": "launch_application",
}


class TestCoachRouting:
    def test_every_example_routes_top_to_a_real_tool(self):
        names = {d["name"] for d in registry.get_declarations()}
        assert {e["task"] for e in coach.EXAMPLES} == set(EXPECTED_TOOL)
        for example in coach.EXAMPLES:
            want = EXPECTED_TOOL[example["task"]]
            assert want in names
            ranked = rank_tools_keyword(
                registry, example["say"], limit=3)
            assert ranked and ranked[0] == want, (
                example["task"], example["say"], ranked)

    def test_starter_and_guided_chips_route(self):
        for chip, want in CHIPS.items():
            ranked = rank_tools_keyword(registry, chip, limit=3)
            assert ranked and ranked[0] == want, (chip, ranked)

    def test_no_invented_capability_claims(self):
        text = " ".join(
            e["task"] + " " + e["say"] + " " + e["happens"]
            for e in coach.EXAMPLES)
        assert "Book a hotel" not in text
        assert "compares every formula" not in text
        assert "775" not in Path(coach.__file__).read_text()
        assert {e["needs"] for e in coach.EXAMPLES} <= {
            "local", "online", "google", "phone"}


class TestCoachAvailability:
    def test_offline_signed_in_gets_no_google_or_online(self):
        found = coach.suggest(
            signed_in=True, online=False, limit=20)
        assert found
        assert all(e["needs"] == "local" for e in found)

    def test_signed_out_online_still_gets_weather(self):
        answer = coach.answer_how_do_i(
            "how do i check the weather",
            signed_in=False, online=True)
        assert answer is not None
        assert "unavailable" not in answer

    def test_known_but_unavailable_names_the_need(self):
        calendar = coach.answer_how_do_i(
            "how do i check my calendar",
            signed_in=True, online=False)
        assert calendar is not None
        assert "internet" in calendar["unavailable"]
        call = coach.answer_how_do_i(
            "how do i call someone", signed_in=True, online=True)
        assert call is not None
        assert "Phone Link" in call["unavailable"]

    def test_single_distinctive_word_and_context_boundaries(self):
        answer = coach.answer_how_do_i(
            "how do i email", signed_in=True, online=True)
        assert answer is not None
        assert answer["task"] == "Send an email"
        assert coach.context_for("Knowledge base") == "home"
        assert coach.context_for("Password manager") == "home"
        assert coach.context_for("Microsoft Edge") == "browser"

    def test_stop_note_only_for_stop_intent(self, monkeypatch):
        monkeypatch.setattr(wave4e, "_coach_signed_in", lambda: True)
        monkeypatch.setattr(wave4e, "_coach_online", lambda: True)
        assert wave4e.what_can_i_say("stop") == coach.LIVE_STOP_NOTE
        assert wave4e.what_can_i_say(
            "how do i stop") == coach.LIVE_STOP_NOTE
        assert wave4e.what_can_i_say(
            "stopwatch") != coach.LIVE_STOP_NOTE
        assert wave4e.what_can_i_say(
            "stopping music") != coach.LIVE_STOP_NOTE

    def test_follow_on_tool_map_and_off_switch(self):
        assert coach.follow_on_for_tool("research_writeup")
        assert coach.follow_on_for_tool("set_timer") is None
        assert coach.follow_on_for_tool(
            "research_writeup", suggestions_off=True) is None
        for tool, task in coach.FOLLOW_ON_TOOLS.items():
            assert task in coach.FOLLOW_ONS


class TestFeedbackDelivery:
    def test_wrong_answer_feedback_honours_opt_in(self, monkeypatch):
        monkeypatch.setattr(
            feedback_report, "feedback_enabled", lambda: False)
        recorded = []
        monkeypatch.setattr(
            feedback_report, "record_pending_report",
            lambda report: recorded.append(report) or True)
        line = wave4e.give_feedback("wrong", "that was wrong")
        assert "turned off" in line
        assert "nothing was recorded" in line
        assert recorded == []

    def test_approve_delete_refuse_a_swapped_report(self, tmp_path):
        path = tmp_path / "pending.jsonl"
        first = feedback_report.build_feedback_report(
            "wrong", "first answer")
        second = feedback_report.build_feedback_report(
            "wrong", "second answer")
        assert feedback_report.record_pending_report(
            first, path=path)
        assert feedback_report.record_pending_report(
            second, path=path)
        assert feedback_report.approve_pending_report(
            0, path=path,
            expected_key=feedback_report.report_key(second)) is None
        assert feedback_report.delete_pending_report(
            0, path=path,
            expected_key=feedback_report.report_key(second)) is False
        assert len(feedback_report.pending_reports(path=path)) == 2
        assert feedback_report.delete_pending_report(
            0, path=path,
            expected_key=feedback_report.report_key(first)) is True

    def test_feedback_export_and_mailto_need_approval(self, tmp_path):
        report = feedback_report.build_feedback_report(
            "wrong", "the answer text")
        out = tmp_path / "report.txt"
        assert feedback_report.export_report(report, out) is None
        assert not out.exists()
        assert feedback_report.feedback_mailto(report) is None
        assert feedback_report.export_report(
            report, out, approved=True) == out
        draft = feedback_report.feedback_mailto(
            report, approved=True)
        assert draft["recipient"] == "vyuk.support@gmail.com"

    def test_eviction_is_disclosed(self, monkeypatch):
        report = {"kind": "bug_report"}
        monkeypatch.setattr(
            feedback_report, "feedback_enabled", lambda: True)
        monkeypatch.setattr(
            feedback_report, "build_bug_report",
            lambda category, text: dict(
                report, words_redacted="it broke"))
        monkeypatch.setattr(
            feedback_report, "count_pending_reports",
            lambda: feedback_report.PENDING_REPORTS_LIMIT)
        monkeypatch.setattr(
            feedback_report, "record_pending_report",
            lambda built: True)
        monkeypatch.setattr(
            feedback_report, "pending_reports",
            lambda: [dict(report, words_redacted="it broke")])
        line = wave4e.give_feedback(
            "problem", "it broke", "did the wrong thing")
        assert "oldest" in line and "removed" in line
        assert "Nothing has been sent" in line


class TestFirstWeekBounds:
    def test_changelog_missing_record_is_public_only(self):
        entries = changelog.pending_entries(None)
        assert entries
        assert entries[0]["version"] == "1.0.0"
        assert all(
            not e["version"].startswith(("5.", "6."))
            for e in entries)
        assert changelog.check_no_skip()["ok"] is True
        assert "755 tools" not in Path(
            changelog.__file__).read_text()

    def test_guided_offer_expires_after_a_week(self):
        now = datetime(2026, 12, 17, tzinfo=timezone.utc)
        show, stamp = first_run_feedback.guided_offer_due(
            None, now=now)
        assert show is True and stamp
        show, stamp = first_run_feedback.guided_offer_due(
            (now - timedelta(days=6)).isoformat(), now=now)
        assert show is True and stamp is None
        show, stamp = first_run_feedback.guided_offer_due(
            (now - timedelta(days=8)).isoformat(), now=now)
        assert show is False and stamp is None
        store = {}
        assert first_run_feedback.guided_offer_visible(
            store.get, store.__setitem__, now=now) is True
        assert store[first_run_feedback.GUIDED_FIRST_SEEN_KEY]
        later = now + timedelta(days=8)
        assert first_run_feedback.guided_offer_visible(
            store.get, store.__setitem__, now=later) is False
