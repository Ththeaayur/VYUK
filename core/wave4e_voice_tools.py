"""Wave 4e voice tools (study, teach, setup, coach, UI) — the wiring
fix pass, 2026-12-06.

The voice tools the study / teach / hands-free / crash-dialog /
setup / coach / feedback / updater / handed-file / missed-approvals
surfaces were missing. Each handler is a thin voice read over a
production seam that already existed — nothing here invents an
ingest, a quiz, a teach session, a mode arm, a crash record, a
report, a cohort switch, or a missed-approval list; it only makes
the existing one reachable by voice, through the one funnel.

  use_my_notes            (W-01, T1 app-state) — study_wiring.answer_study_turn (ingest)
  ask_my_notes            (W-02, T0 read)      — study_wiring.answer_study_turn (ask)
  quiz_me_on_notes        (W-02, T1 app-state) — study_wiring.answer_study_turn (quiz)
  make_flashcards_from_notes (W-02, T1 app-state) — study_wiring.answer_study_turn (flashcards)
  teach_me                (W-03, T1 app-state) — teach_observer.start_teach_session
  stop_teaching           (W-03, T1 app-state) — teach_observer.stop_teach_session
  enter_hands_free        (W-04, T2, D-04)     — hands_free.enter_mode ("voice-confirmed")
  what_can_i_say          (W-24, T0 read)      — coach.suggest / answer_how_do_i
  give_feedback           (W-25, T1 app-state) — feedback_report.build_bug_report / build_feature_request / build_feedback_report + record_pending_report
  join_early_updates      (W-26, T2)           — health.updater_policy.set_cohort_opt_in
  missed_approvals        (W-88, T0 read)      — data/missed_approvals.json (GUI-owned store, read defensively)
  get_news_headlines      (NG-1, T0 read)      — home_feeds.fetch_news_headlines (Google News RSS, keyless)
  report_last_crash       (W-22, T0 read)      — crash_dialog.pending_crash / crash_dialog_text
  forget_handed_file      (W-27, T1 app-state) — file_qa.clear_current_files

Tiers (core/funnel/tool_classification.py): the five reads are reads;
the app-state tools are free by design ("app-state" — they read and
write only VYUK's own data store and memory); enter_hands_free and
join_early_updates are T2 — the arm needs the explicit spoken
confirmation D-04 requires, and the cohort switch changes what
updates the install receives, so both ask first.
"""

from __future__ import annotations

import re

import json
import os
from pathlib import Path

from .home_feeds import fetch_news_headlines


# ---------------------------------------------------------------------------
# W-01 / W-02 — study: the typed hook's exact contract, by voice.
# ---------------------------------------------------------------------------

def _format_ingest(result: dict) -> str:
    """The ingest answer, in the answer_study_turn shape: how many
    files, which, how many pages, what was skipped."""
    if not result.get("ok"):
        return result.get("reason") or (
            "I couldn't use your notes — no files could be read.")
    names = ", ".join(
        os.path.basename(e["file"]) for e in result.get("files") or [])
    folder = result.get("folder") or ", ".join(
        result.get("folders") or [])
    out = [f"Ingested {len(result.get('files') or [])} file(s) "
           f"from {folder}: {names} "
           f"({result.get('total_pages', 0)} page(s))."]
    if result.get("skipped"):
        out.append("Skipped: " + "; ".join(
            f"{os.path.basename(s['file'])} ({s['reason']})"
            for s in result["skipped"][:3]))
    out.append("Ask me about them, or say “quiz me from my notes”.")
    return "\n".join(out)


def use_my_notes(folder: str = "") -> str:
    """Use my notes: ingest the notes folder so VYUK can answer
    from it. Pass the folder to ingest (e.g. 'use my notes from
    Documents/notes'); without one it ingests the folders already
    chosen for the disk index. Use for 'use my notes', 'study my
    notes from my lectures folder'."""
    from .study_wiring import answer_study_turn, get_study_buddy

    folder = (folder or "").strip()
    if folder:
        return answer_study_turn(f"study my notes from {folder}")
    result = get_study_buddy().ingest_indexed()
    return _format_ingest(result)


def ask_my_notes(question: str) -> str:
    """Ask a question answered from my notes only, quoting the
    matching passage with its source. Use for 'what do my notes
    say about photosynthesis?', 'ask my notes what the deadline
    is'. No ingested notes is an honest line, never a guess."""
    from .study_wiring import answer_study_turn

    question = str(question or "").strip()
    if not question:
        return ("Ask me a question about your notes - for example, "
                "'what do my notes say about photosynthesis?'")
    return answer_study_turn(f"ask my notes: {question}")


def quiz_me_on_notes(topic: str = "") -> str:
    """Quiz me from my notes: multiple-choice questions drawn
    from the notes only, with the answers checked against them.
    Pass a topic to quiz on that topic (e.g. 'quiz me on my
    notes on photosynthesis'). Question 1 is the one to answer
    now — say the option letter with flashcard_answer; the rest
    are saved in the deck for flashcard_review."""
    from .study_wiring import answer_study_turn

    topic = (topic or "").strip()
    turn = "quiz me from my notes"
    if topic:
        turn += f" on {topic}"
    return answer_study_turn(turn)


def make_flashcards_from_notes(topic: str = "") -> str:
    """Make flashcards from my notes and save them to the deck,
    so flashcard_review can drill them. Pass a topic to make
    cards on that topic only. Use for 'make flashcards from my
    notes', 'flashcards from my notes on photosynthesis'."""
    from .study_wiring import answer_study_turn

    topic = (topic or "").strip()
    turn = "make flashcards from my notes"
    if topic:
        turn += f" on {topic}"
    return answer_study_turn(turn)


# ---------------------------------------------------------------------------
# W-03 — teach: start / stop a live-demo capture session.
# ---------------------------------------------------------------------------

def teach_me(name: str = "") -> str:
    """Watch me do this: start a teach session that records the
    task once on screen — each click, typing, and shortcut as a
    step — so VYUK can play it back and teach from it. Pass a
    name for the routine (e.g. 'teach me to file expenses').
    Passwords are never recorded: typing into a password field
    stops teaching and saves nothing."""
    from .teach_observer import start_teach_session

    return start_teach_session((name or "").strip() or None)


def stop_teaching(name: str = "") -> str:
    """Stop teaching: end the teach session, check the recorded
    steps, and save them as a routine you can replay by voice.
    Pass a name to save it under (e.g. 'stop teaching, call it
    filing expenses'). Use for 'stop teaching' after doing the
    task once."""
    from .teach_observer import stop_teach_session

    return stop_teach_session((name or "").strip() or None)


# ---------------------------------------------------------------------------
# W-04 — hands-free arming by voice (owner decision D-04).
# ---------------------------------------------------------------------------

def enter_hands_free() -> str:
    """Go hands-free: switch on hands-free mode by voice. This
    asks for an explicit spoken confirmation first, and when you
    say yes it arms the mode AND announces aloud that hands-free
    is on — never silent. Use for 'go hands-free', 'enter
    hands-free mode'. Say 'exit hands-free mode' any time to
    switch it off."""
    from .hands_free import (
        HANDS_FREE_ALREADY_ON_LINE, HANDS_FREE_ARMED_LINE,
        enter_mode, load_mode, save_mode)

    state = load_mode()
    if state.active:
        return HANDS_FREE_ALREADY_ON_LINE
    enter_mode(state, "voice-confirmed")
    if not save_mode(state):
        return ("I could not save the hands-free setting, so "
                "hands-free mode is not on. Try again, or tap "
                "the Hands-free switch on Home.")
    # A9-measure: the arm is claimed only when a fresh read-back
    # shows the mode active — a save that never landed is an
    # honest failure, never an announcement.
    if not load_mode().active:
        return ("I tried to switch hands-free mode on, but the "
                "setting didn't stick — nothing changed. Try "
                "again, or tap the Hands-free switch on Home.")
    return HANDS_FREE_ARMED_LINE


# ---------------------------------------------------------------------------
# W-24 — coach: what can I say?
# ---------------------------------------------------------------------------

def _coach_online() -> bool:
    try:
        from .degradation import internet_reachable
        return bool(internet_reachable())
    except Exception:
        return False


def _coach_signed_in() -> bool:
    """The Google sign-in state for the coach's availability
    filter — False on any failure (the coach then offers only
    the tasks that need no sign-in)."""
    try:
        from .google_signin import is_signed_in
        return bool(is_signed_in())
    except Exception:  # noqa: BLE001 — unsigned-in is the safe read
        return False


def what_can_i_say(about: str = "") -> str:
    """What can I say? A useful answer grounded in the real tool
    list: three things VYUK can do right now, or the exact
    utterance for one thing ('what can I say about email?' —
    'To send an email, say ...'). Use for 'what can I say?',
    'how do I send a WhatsApp message?', 'what can you do?'."""
    from . import coach as _coach

    from .funnel.tools_registry import tools as _tools

    signed_in = _coach_signed_in()
    online = _coach_online()
    about = about.strip() if isinstance(about, str) else ""
    if re.fullmatch(
            r"(how (do|can) i )?stop( vyuk| talking| it| you)?",
            about.lower().strip(" ?.")):
        return _coach.LIVE_STOP_NOTE
    foreground = ""
    try:
        from .capture_guard import foreground_info
        proc, title = foreground_info()
        foreground = " ".join(
            part for part in (proc, title) if part)
    except Exception:
        foreground = ""
    if about:
        found = _coach.answer_how_do_i(
            about, signed_in=signed_in, online=online)
        if found is not None:
            line = (f"To {found['task']}, say '{found['say']}'. "
                    f"{found['happens']}")
            if found.get("unavailable"):
                line += (f" Right now {found['unavailable']}, "
                         f"so it will not work yet.")
            return line
        suggestions = _coach.speak_suggestions(
            _coach.suggest(foreground=foreground,
                           signed_in=signed_in, online=online))
        return (f"I don't have a set phrase for '{about}'. "
                f"{suggestions}")
    count = len(_tools.get_declarations())
    return (f"{_coach.speak_suggestions(_coach.suggest(foreground=foreground, signed_in=signed_in, online=online))} "
            f"That's three starters. There are {count} tools in "
            f"all, and some need sign-in, internet, or a paired "
            f"phone. Ask 'what can I say about' something to get "
            f"the exact words for it.")


# ---------------------------------------------------------------------------
# W-25 — feedback by voice.
# ---------------------------------------------------------------------------

def give_feedback(kind: str, text: str, category: str = "") -> str:
    """Report a problem or share an idea by voice: the report is
    built and filed as pending on this PC - nothing is sent. To
    send it, the user opens Settings, Privacy and permissions, the
    Feedback and crash reports card, previews the exact text,
    approves it, and then opens an email draft to
    vyuk.support@gmail.com or exports it to a file. Pass kind
    'problem' (e.g. 'report a problem - it opened the wrong
    file'), 'idea' ('I have an idea - read my calendar aloud'), or
    'wrong' ('that was wrong'). The words are redacted first; a
    problem needs a category ('wrong answer', 'did the wrong
    thing', 'did nothing', 'crashed', 'too slow')."""
    from .feedback_report import (
        FEEDBACK_CARD_LOCATION, PENDING_REPORTS_LIMIT,
        SUPPORT_EMAIL, build_bug_report,
        build_feature_request, build_feedback_report,
        count_pending_reports, feedback_enabled,
        pending_reports, record_pending_report)

    if not feedback_enabled():
        return ("Feedback is turned off, so nothing was "
                "recorded. Turn it on in "
                f"{FEEDBACK_CARD_LOCATION} first, then tell me "
                "again.")
    kind = (kind or "").strip().lower()
    text = (text or "").strip()
    category = (category or "").strip()
    try:
        if kind == "problem":
            report = build_bug_report(
                category or "did the wrong thing", text)
            preview = report["words_redacted"]
            what = "problem report"
        elif kind == "idea":
            report = build_feature_request(
                category or "other", text)
            preview = report["words_redacted"]
            what = "idea"
        elif kind == "wrong":
            report = build_feedback_report("wrong", text)
            preview = "wrong answer"
            what = "wrong-answer report"
        else:
            return ("To report something, say 'problem', 'idea' or "
                    "'wrong' - for example, 'report a problem' or "
                    "'I have an idea'.")
    except RuntimeError as exc:
        # The opt-in is off: the builder's honest line already
        # names the Settings switch — return it verbatim.
        return str(exc)
    except ValueError as exc:
        return str(exc)
    evicting = count_pending_reports() >= PENDING_REPORTS_LIMIT
    if not record_pending_report(report):
        return ("I built the report but could not file it - "
                "nothing was recorded. Try again.")
    # A4-filestat: filed is claimed only when a re-read of the
    # pending file shows this report in it.
    stored = [r for r in pending_reports() if r == report]
    total = count_pending_reports()
    if not stored:
        return ("I tried to file the report but it is not in the "
                "pending file - nothing was recorded. Try again.")
    evicted = (" The pending list was full, so the oldest "
               "waiting report was removed to make room."
               if evicting else "")
    return (f"Filed as {'an' if what == 'idea' else 'a'} {what} "
            f"(pending - {total} waiting in all): "
            f"'{preview}'.{evicted} Nothing has been sent and nothing leaves "
            f"this machine. To send it, open {FEEDBACK_CARD_LOCATION}: "
            f"preview the exact text there, approve it, then open "
            f"an email draft to {SUPPORT_EMAIL} or export it to a "
            f"file.")


# ---------------------------------------------------------------------------
# W-26 — early-updates opt-in by voice.
# ---------------------------------------------------------------------------

def join_early_updates(on: bool = True) -> str:
    """Put me on early updates: opt this install into (or out of)
    the early cohort, so it gets new VYUK versions before the
    general rollout. Pass on true to join, false to leave. Use
    for 'put me on early updates', 'take me off early updates'."""
    from .health.updater_policy import (
        opted_in_cohorts, set_cohort_opt_in)

    result = set_cohort_opt_in("early", bool(on))
    if not result.get("ok"):
        return result.get("reason") or (
            "I couldn't change the early-updates setting — "
            "nothing changed.")
    # A9-measure: claimed only after re-reading the cohorts file
    # and seeing 'early' in (or out of) it.
    cohorts = opted_in_cohorts()
    if bool(on) and "early" not in cohorts:
        return ("I tried to put you on early updates, but the "
                "setting didn't stick — nothing changed. Try again.")
    if not bool(on) and "early" in cohorts:
        return ("I tried to take you off early updates, but the "
                "setting didn't stick — nothing changed. Try again.")
    if bool(on):
        return ("You're on early updates now — this install gets "
                "new VYUK versions before the general rollout. "
                f"Cohorts: {', '.join(cohorts) or 'none'}. Say "
                "'take me off early updates' any time to leave.")
    return ("You're off early updates — this install gets new "
            "versions with the general rollout. "
            f"Cohorts: {', '.join(cohorts) or 'none'}.")


# ---------------------------------------------------------------------------
# W-88 — missed approvals, read back by voice.
# ---------------------------------------------------------------------------

def _missed_store_path() -> Path:
    """The Missed store: DATA_DIR/missed_approvals.json. The file
    is owned by gui/pending_approval.py (core never imports GUI —
    the GAPS-15 boundary); only the filename string is duplicated
    here, with that owner named."""
    from .config import DATA_DIR

    return DATA_DIR / "missed_approvals.json"


def _read_missed_approvals() -> list:
    """The stored Missed entries (a list), or [] when unreadable.
    Defensive: a corrupt or hand-edited file reads empty, never
    trusted, never raised."""
    target = _missed_store_path()
    try:
        if not target.exists():
            return []
        data = json.loads(target.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — a broken store reads empty
        return []
    if not isinstance(data, list):
        return []
    return [e for e in data if isinstance(e, dict)]


def missed_approvals() -> str:
    """Did I miss any approvals? The approvals, questions and
    decisions that expired unanswered — nothing was silently
    denied, and each one stays findable here until you answer it.
    Use for 'did I miss any approvals?', 'what did I miss?'."""
    entries = _read_missed_approvals()
    if not entries:
        return "Nothing missed — no approval timed out."
    total = len(entries)
    shown = entries[:5]
    lines = [f"You missed {total} approval"
             f"{'s' if total != 1 else ''}:"]
    for entry in shown:
        label = str(entry.get("label") or entry.get("tool")
                    or "Approval")
        kind = str(entry.get("kind") or "approval")
        when = str(entry.get("recorded_at") or "")
        lines.append(f"• {label} ({kind})"
                     + (f" — expired {when}" if when else ""))
    if total > len(shown):
        lines.append(f"… and {total - len(shown)} more — open "
                     "Activity → Missed to see them all.")
    lines.append("Say 'ask again' on one to answer it now, or "
                 "open Activity → Missed.")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# NG-1 — the news, read back by voice.
# ---------------------------------------------------------------------------

def get_news_headlines() -> str:
    """What's the news? The latest headlines from Google News RSS —
    the same headlines the Home screen shows, read aloud, capped
    at 5 with the total named. A failed fetch (or an empty feed)
    says so honestly — never silence, never invented headlines.
    Use for 'what's the news?', 'what are the headlines?', 'any
    news today?'."""
    try:
        heads = fetch_news_headlines(limit=5)
    except Exception:  # noqa: BLE001 — a failed fetch reads empty
        heads = []
    heads = [h for h in (heads or [])
             if isinstance(h, dict)
             and str(h.get("title") or "").strip()]
    if not heads:
        return ("I couldn't fetch the news right now — check your "
                "connection and try again.")
    total = len(heads)
    shown = heads[:5]
    lines = [f"Here are the top {total} headline"
             f"{'s' if total != 1 else ''}:"]
    for head in shown:
        title = " ".join(str(head.get("title") or "").split())[:200]
        source = " ".join(str(head.get("source") or "").split())[:80]
        date = " ".join(str(head.get("date") or "").split())[:60]
        lines.append(f"• {title}"
                     + (f" — {source}" if source else "")
                     + (f" ({date})" if date else ""))
    if total > len(shown):
        lines.append(f"… and {total - len(shown)} more.")
    dates = []
    for head in shown:
        raw = str(head.get("date") or "").strip()
        if not raw:
            continue
        try:
            from email.utils import parsedate_to_datetime
            parsed = parsedate_to_datetime(raw)
        except (TypeError, ValueError):
            continue
        if parsed is not None:
            dates.append(parsed)
    if dates:
        from datetime import datetime, timezone
        newest = max(dates)
        if newest.tzinfo is None:
            newest = newest.replace(tzinfo=timezone.utc)
        age_days = (datetime.now(timezone.utc) - newest).days
        if age_days < -1:
            lines.append(
                "Note: the feed dates a headline in the "
                "future, so its dates cannot be trusted.")
        elif age_days > 2:
            lines.append(
                f"Note: the newest headline is from "
                f"{newest.strftime('%d %B %Y')}, {age_days} days "
                "ago - this feed is not current.")
    lines.append("(Headlines from Google News.)")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# W-22 — the last crash, read back by voice.
# ---------------------------------------------------------------------------

def report_last_crash() -> str:
    """What happened last time? The crash dialog, read aloud: what
    VYUK crashed on, what was NOT recorded, and the offer — send
    the crash report, or just continue. Reading it does not
    dismiss it; the dialog still shows on the next launch until
    you answer it there. Use for 'did VYUK crash?', 'what
    happened last time?'."""
    from .crash_dialog import crash_dialog_text, pending_crash

    return crash_dialog_text(pending_crash())


# ---------------------------------------------------------------------------
# W-27 — forget the handed files.
# ---------------------------------------------------------------------------

def forget_handed_file() -> str:
    """Forget the file I handed you: clear the handed-file context,
    so 'summarise this' stops meaning the dropped file. Use for
    'forget that file', 'forget the file I handed you'."""
    from .file_qa import clear_current_files, current_files

    clear_current_files()
    # A1-store: forgotten is claimed only when a re-read of the
    # handed-file context shows it empty.
    if current_files():
        return ("I tried to forget the handed file, but it is "
                "still set — nothing changed. Try again.")
    return "Forgot the handed file — nothing is set as the current one now."


# ---------------------------------------------------------------------------
# Registration (the resume_tools coordinator pattern: the module owns
# its catalogue, the pack only wires it in).
# ---------------------------------------------------------------------------

def register_all(registry) -> None:
    """Register the thirteen Wave 4e voice tools on a registry."""
    registry.register(
        name="use_my_notes",
        description=(
            "Use my notes: ingest the notes folder so VYUK can answer "
            "from it. Pass the folder to ingest (e.g. 'use my notes "
            "from Documents/notes'); without one it ingests the folders "
            "already chosen for the disk index. Use for 'use my notes', "
            "'study my notes from my lectures folder'."),
        parameters={"type": "object", "properties": {
            "folder": {"type": "string",
                       "description": "The notes folder to ingest "
                       "(optional — without one, the already-indexed "
                       "folders are ingested)"},
        }, "required": []},
        handler=use_my_notes,
    )
    registry.register(
        name="ask_my_notes",
        description=(
            "Ask a question answered from my notes only, quoting the "
            "matching passage with its source. Use for 'what do my "
            "notes say about photosynthesis?', 'ask my notes what the "
            "deadline is'. No ingested notes is an honest line, never "
            "a guess."),
        parameters={"type": "object", "properties": {
            "question": {"type": "string",
                         "description": "The question to answer from "
                         "the notes"},
        }, "required": ["question"]},
        handler=ask_my_notes,
    )
    registry.register(
        name="quiz_me_on_notes",
        description=(
            "Quiz me from my notes: multiple-choice questions drawn "
            "from the notes only, with the answers checked against "
            "them. Pass a topic to quiz on that topic (e.g. 'quiz me "
            "on my notes on photosynthesis'). Question 1 is the one "
            "to answer now — say the option letter with "
            "flashcard_answer; the rest are saved in the deck for "
            "flashcard_review."),
        parameters={"type": "object", "properties": {
            "topic": {"type": "string",
                      "description": "The topic to quiz on "
                      "(optional)"},
        }, "required": []},
        handler=quiz_me_on_notes,
    )
    registry.register(
        name="make_flashcards_from_notes",
        description=(
            "Make flashcards from my notes and save them to the deck, "
            "so flashcard_review can drill them. Pass a topic to make "
            "cards on that topic only. Use for 'make flashcards from "
            "my notes', 'flashcards from my notes on photosynthesis'."),
        parameters={"type": "object", "properties": {
            "topic": {"type": "string",
                      "description": "The topic to make cards on "
                      "(optional)"},
        }, "required": []},
        handler=make_flashcards_from_notes,
    )
    registry.register(
        name="teach_me",
        description=(
            "Watch me do this: start a teach session that records "
            "the task once on screen — each click, typing, and "
            "shortcut as a step — so VYUK can play it back and teach "
            "from it. Pass a name for the routine (e.g. 'teach me to "
            "file expenses'). Passwords are never recorded: typing "
            "into a password field stops teaching and saves nothing."),
        parameters={"type": "object", "properties": {
            "name": {"type": "string",
                     "description": "The name for the taught routine "
                     "(optional)"},
        }, "required": []},
        handler=teach_me,
    )
    registry.register(
        name="stop_teaching",
        description=(
            "Stop teaching: end the teach session, check the "
            "recorded steps, and save them as a routine you can "
            "replay by voice. Pass a name to save it under (e.g. "
            "'stop teaching, call it filing expenses'). Use for "
            "'stop teaching' after doing the task once."),
        parameters={"type": "object", "properties": {
            "name": {"type": "string",
                     "description": "The name to save the routine "
                     "under (optional)"},
        }, "required": []},
        handler=stop_teaching,
    )
    registry.register(
        name="enter_hands_free",
        description=(
            "Go hands-free: switch on hands-free mode by voice. This "
            "asks for an explicit spoken confirmation first, and when "
            "you say yes it arms the mode AND announces aloud that "
            "hands-free is on — never silent. Use for 'go hands-free', "
            "'enter hands-free mode'. Say 'exit hands-free mode' any "
            "time to switch it off."),
        parameters={"type": "object", "properties": {},
                    "required": []},
        handler=enter_hands_free,
    )
    registry.register(
        name="what_can_i_say",
        description=(
            "What can I say? A useful answer grounded in the real "
            "tool list: three things VYUK can do right now, or the "
            "exact utterance for one thing ('what can I say about "
            "email?' — 'To send an email, say ...'). Use for 'what "
            "can I say?', 'how do I send a WhatsApp message?', 'what "
            "can you do?'."),
        parameters={"type": "object", "properties": {
            "about": {"type": "string",
                      "description": "The one thing to get the exact "
                      "words for (optional — without it, three "
                      "starters are suggested)"},
        }, "required": []},
        handler=what_can_i_say,
    )
    registry.register(
        name="give_feedback",
        description=(
            "Report a problem or share an idea by voice: the report "
            "is built and filed as pending on this PC - nothing is "
            "sent. To send it, the user opens Settings, Privacy and "
            "permissions, the Feedback and crash reports card, "
            "previews the exact text, approves it, and then opens "
            "an email draft to vyuk.support@gmail.com or exports it "
            "to a file. Pass kind 'problem' (e.g. 'report a problem "
            "- it opened the wrong file'), 'idea' ('I have an idea "
            "- read my calendar aloud'), or 'wrong' ('that was "
            "wrong'). The words are redacted first; a problem needs "
            "a category ('wrong answer', 'did the wrong thing', "
            "'did nothing', 'crashed', 'too slow')."),
        parameters={"type": "object", "properties": {
            "kind": {"type": "string",
                     "description": "What this is: 'problem', 'idea' "
                     "or 'wrong'"},
            "text": {"type": "string",
                     "description": "What happened, or the idea, in "
                     "your own words"},
            "category": {"type": "string",
                         "description": "The problem category "
                         "('wrong answer', 'did the wrong thing', "
                         "'did nothing', 'crashed', 'too slow') or "
                         "the idea category ('new capability', "
                         "'improvement', 'integration', 'other'); "
                         "optional"},
        }, "required": ["kind", "text"]},
        handler=give_feedback,
    )
    registry.register(
        name="join_early_updates",
        description=(
            "Put me on early updates: opt this install into (or out "
            "of) the early cohort, so it gets new VYUK versions "
            "before the general rollout. Pass on true to join, false "
            "to leave. Use for 'put me on early updates', 'take me "
            "off early updates'."),
        parameters={"type": "object", "properties": {
            "on": {"type": "boolean",
                   "description": "True to join early updates, false "
                   "to leave (optional — defaults to true)"},
        }, "required": []},
        handler=join_early_updates,
    )
    registry.register(
        name="missed_approvals",
        description=(
            "Did I miss any approvals? The approvals, questions and "
            "decisions that expired unanswered — nothing was silently "
            "denied, and each one stays findable here until you "
            "answer it. Use for 'did I miss any approvals?', 'what "
            "did I miss?'."),
        parameters={"type": "object", "properties": {},
                    "required": []},
        handler=missed_approvals,
    )
    registry.register(
        name="get_news_headlines",
        description=(
            "What's the news? The latest headlines from Google News "
            "RSS — the same headlines the Home screen shows, read "
            "aloud, capped at 5 with the total named. Use for "
            "'what's the news?', 'what are the headlines?', 'any "
            "news today?'."),
        parameters={"type": "object", "properties": {},
                    "required": []},
        handler=get_news_headlines,
    )
    registry.register(
        name="report_last_crash",
        description=(
            "What happened last time? The crash dialog, read aloud: "
            "what VYUK crashed on, what was NOT recorded, and the "
            "offer — send the crash report, or just continue. Reading "
            "it does not dismiss it; the dialog still shows on the "
            "next launch until you answer it there. Use for 'did "
            "VYUK crash?', 'what happened last time?'."),
        parameters={"type": "object", "properties": {},
                    "required": []},
        handler=report_last_crash,
    )
    registry.register(
        name="forget_handed_file",
        description=(
            "Forget the file I handed you: clear the handed-file "
            "context, so 'summarise this' stops meaning the dropped "
            "file. Use for 'forget that file', 'forget the file I "
            "handed you'."),
        parameters={"type": "object", "properties": {},
                    "required": []},
        handler=forget_handed_file,
    )
