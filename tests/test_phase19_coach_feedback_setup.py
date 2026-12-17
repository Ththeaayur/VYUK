"""Phase 19 items 6 + 7 + 3 — coach, feedback loop, voice setup."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import coach, feedback_report, setup_voice  # noqa: E402


# --- 19-6 coach -------------------------------------------------------------

def test_coach_suggests_in_context_and_filters_unavailable():
    # Spreadsheet open, signed out: no cloud task, spreadsheet first.
    found = coach.suggest(foreground="Microsoft Excel",
                          signed_in=False, online=False)
    assert len(found) == 3
    assert found[0]["context"] == "spreadsheet"
    assert all(e["needs"] == "local" for e in found)
    # Signed in + online: cloud tasks appear.
    found = coach.suggest(foreground="Home", signed_in=True, online=True)
    assert any(e["needs"] in ("online", "google") for e in found)
    # Offline + signed out: only local tasks, never a lie.
    found = coach.suggest(foreground="Home", signed_in=False,
                          online=False)
    assert all(e["needs"] == "local" for e in found)
    # Unknown foreground falls back to the starter set.
    assert coach.context_for("Some Unknown App 9000") == "home"
    assert coach.context_for("Microsoft Excel") == "spreadsheet"
    assert coach.context_for("Google Chrome") == "browser"


def test_coach_how_do_i_gives_the_exact_utterance():
    answer = coach.answer_how_do_i("How do I send a WhatsApp message?",
                                   signed_in=True)
    assert answer is not None
    assert "WhatsApp" in answer["say"]
    assert answer["say"].startswith("Send a WhatsApp message")
    # Nothing matches -> None, never an invented answer.
    assert coach.answer_how_do_i("How do I fly to the moon?") is None
    signed_out = coach.answer_how_do_i(
        "How do I check my calendar?", signed_in=False)
    assert signed_out is not None
    assert "Google sign-in" in signed_out["unavailable"]


def test_coach_follow_on_and_stop_suggesting():
    assert coach.follow_on("Research a topic") is not None
    assert coach.follow_on("Set a timer") is None  # no obvious next step
    assert coach.follow_on("Research a topic",
                           suggestions_off=True) is None
    groups = coach.group_examples(signed_in=False, online=False)
    assert all(e["needs"] == "local"
               for items in groups.values() for e in items)
    assert len(coach.EXAMPLES) >= 30


# --- 19-7 feedback ----------------------------------------------------------

def test_feedback_off_records_nothing(monkeypatch):
    monkeypatch.setattr(feedback_report, "feedback_enabled",
                        lambda: False)
    try:
        feedback_report.build_bug_report("crashed", "it crashed")
    except RuntimeError as exc:
        assert "off" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("opt-in off must record nothing")


def test_bug_report_redacts_preview_approves(monkeypatch):
    monkeypatch.setattr(feedback_report, "feedback_enabled",
                        lambda: True)
    report = feedback_report.build_bug_report(
        "did the wrong thing",
        "The timer didn't fire. My email is ana@example.com and the "
        "file was C:\\Users\\ana\\secret\\budget.xlsx",
        turn_hash="0" * 64)
    assert report["approved"] is False
    assert "ana@example.com" not in report["words_redacted"]
    assert "C:\\Users\\ana" not in report["words_redacted"]
    assert "timer" in report["words_redacted"]
    assert feedback_report.bug_report_is_safe(report)
    # The old no-content validator must NOT pass a bug report — it
    # carries redacted words by design.
    assert not feedback_report.report_carries_no_content(report)
    approved = feedback_report.approve_report(report)
    assert approved["approved"] is True
    assert report["approved"] is False  # original untouched
    # A tampered report (raw words smuggled back in) fails safe.
    tampered = dict(report)
    tampered["words_redacted"] = "my email is ana@example.com"
    assert not feedback_report.bug_report_is_safe(tampered)


def test_feature_request_shape_and_bad_category(monkeypatch):
    monkeypatch.setattr(feedback_report, "feedback_enabled",
                        lambda: True)
    req = feedback_report.build_feature_request(
        "new capability", "Please add a dark mode for the coach page")
    assert req["kind"] == "feature_request"
    assert feedback_report.bug_report_is_safe(req)
    try:
        feedback_report.build_bug_report("not a category", "words")
    except ValueError:
        pass
    else:  # pragma: no cover
        raise AssertionError("unknown category must be refused")


# --- 19-3 voice setup -------------------------------------------------------

def test_setup_spoken_forms_cover_every_stage():
    for stage in setup_voice.STAGES:
        form = setup_voice.spoken_form(stage)
        assert form["question"] and form["options"]
    try:
        setup_voice.spoken_form("nope")
    except KeyError:
        pass
    else:  # pragma: no cover
        raise AssertionError("unknown stage must raise, not stay silent")


def test_setup_answer_parsing():
    cases = {
        "yes": "yes", "Yeah": "yes", "go back": "back",
        "repeat that": "repeat", "skip": "skip",
        "stop setup": "stop",
        "stop setup, I'll come back later": "stop",
        "local only": "local", "cloud": "cloud", "both": "both",
        "done": "done", "no": "no", "next": "next",
        "what can I say": "task:what can i say",
        "": "unknown", "mumble mumble": "task:mumble mumble",
    }
    for utterance, want in cases.items():
        assert setup_voice.parse_setup_answer(utterance) == want, utterance


def test_setup_stage_advance_and_resume():
    assert setup_voice.next_stage("interaction", "yes") == "brain"
    assert setup_voice.next_stage("brain", "cloud") == "permissions"
    assert setup_voice.next_stage("permissions", "skip") == "first_mission"
    assert setup_voice.next_stage("first_mission", "yes") is None
    assert setup_voice.next_stage("brain", "repeat") == "brain"
    assert setup_voice.next_stage("brain", "back") == "interaction"
    assert setup_voice.next_stage("interaction", "back") == "interaction"
    assert setup_voice.next_stage("brain", "stop") is None
    # "No" on the interaction stage stays: the user can't hear VYUK.
    assert setup_voice.next_stage("interaction", "no") == "interaction"
    states = {"interaction": "done", "brain": "open",
              "permissions": "open", "first_mission": "open"}
    assert setup_voice.resume_stage(states) == "brain"
    assert setup_voice.resume_stage(
        {s: "done" for s in setup_voice.STAGES}) is None
    # Unvoiceable steps are named, not faked.
    say = setup_voice.unvoiceable_say("google_sign_in")
    assert "skip sign-in" in say and "done" in say
    assert "VYUK is installed" in setup_voice.INSTALLER_FINISH_LINE
