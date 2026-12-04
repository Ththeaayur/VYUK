"""Phase 9 — Proof 6: the full "day in the life" (plan §5b, final proof).

The LIVE proof can only happen on the user's real Windows PC, by
voice alone, over a real day — which this Linux lab does not have.
So this file proves the day end-to-end headlessly — and says so in
every test name and docstring. The day is NOT a new feature: it is
every chain above, running in order, each leg verified per step.
Nothing in it is a new feature; it is the final boss because it
is the whole system, in sequence, from one voice command.

Voice command: "run my day". The legs, in order:

1. Morning briefing — the REAL briefing path as far as it goes
   without a live Google account: the real ``get_morning_briefing``
   handler is called first and its honest answer recorded (on this
   lab: not connected — no calendar is claimed); the briefing
   itself is rendered by the REAL ``render_morning_briefing`` over
   SIMULATED events (labelled in every record), because there is
   no live calendar to read here.
2. Meeting — the REAL meeting copilot live layer (Phase 4): a real
   ``MeetingSession`` starts (manual capture backend, stubbed
   capture guard, scratch DATA_DIR), synthetic sine audio is fed,
   the live thread transcribes 60 s chunks, a mid-meeting question
   is answered from the transcript-so-far, and ``stop()`` produces
   the real notes + action items. What is SIMULATED: the audio
   (sine) and the transcription (scripted per-chunk text, standing
   in for faster-whisper, which is not installed on the lab).
   The session, the live thread, the Q&A and the notes extraction
   are real.
3. Notes — REAL file Q&A (Phase 2) over REAL scratch notes in
   /tmp: real files on disk, a real on-disk keyword scan as the
   injected search seam (the seam ``file_qa`` documents), the
   real ranking/answering in ``answer_file_question``. The voice
   question goes through the real ``matches_file_question``
   matcher first. LIVE, not simulated.
4. Build — the REAL Proof 2 fix loop, verbatim: the day loads
   ``tests/test_build_app_proof.py`` by path and drives its own
   builder (``_make_build_builder``, ``HABIT_BUGGY``,
   ``SPEC_CORRECT``) through ``live_chain`` and the REAL funnel
   executor, confined to the day's scratch dir. Scaffold -> test
   -> break -> fix -> green, on real files with a real shell.
   LIVE, not simulated. The day drives the chain; it does not
   copy it — if Proof 2's loop changes, the day runs the new one.
5. Render — the REAL Proof 3 script-and-verify chain, verbatim:
   the day loads ``tests/test_blender_proof.py`` by path and
   drives its own builder (``_make_blender_builder``,
   ``CABIN_BUGGY``, ``CABIN_SCRIPT``) through ``live_chain``
   and the REAL funnel executor, confined to the day's scratch
   dir. Blender is absent on this lab (pinned: the leg asserts
   ``which blender`` finds nothing), so the render step runs the
   labelled STAND-IN, exactly as Proof 3 does — the render file
   is the stand-in's, recorded as such. SIMULATED render, real
   chain, real cabin script.
6. Evening summary — composed from the day's ledger (legs,
   timings, outcomes) by ``compose_evening_summary``: it reports
   what actually happened per leg, including what was simulated
   and what failed. A leg that fails halts its own chain and is
   reported FAILED — the summary never claims it.

Stop word: checked before every leg (a leg boundary is a step
boundary of the day chain). Once requested, no further leg runs;
the summary reports the partial day honestly.

Budgets (plan §4e): there is no single budget for a whole day —
a real day's wall-clock is dominated by the user's meetings and
Blender's render time, not by VYUK. The per-leg budgets that do
apply are the legs' own: build <= 60 s per fix iteration (full
loop <= 10 min), render <= 90 s per iteration excluding the
render's own time (reported separately). Briefing / meeting /
notes have no §4e budget; their timings are recorded, not
budgeted.

What the day NEVER does: send any real message/email, touch the
user's real calendar or account, write outside its scratch dirs,
or claim a simulated leg as live. The confirm handler is the
test standing in for the human confirm at each leg's
confirm-gated step.
"""

import importlib.util
import json
import math
import os
import re
import shutil
import struct
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core import capture_guard  # noqa: E402
from core import confirm_gate  # noqa: E402
from core import file_qa  # noqa: E402
from core import meeting as meeting_mod  # noqa: E402
from core import morning_briefing  # noqa: E402
from core.brain.teach import live_chain  # noqa: E402
from core.w8_wiring_funnel import funnel_tool_executor  # noqa: E402

#: The voice command, exactly as spoken. There is no ``run_day``
#: registry tool and this proof builds none — the voice entry in
#: production is the brain's normal multi-turn tool use (the
#: briefing tool, the meeting tools, file Q&A, the build loop,
#: the render loop, in sequence), with this day as its pattern.
#: The headless proof drives the day directly, the way 9c drove
#: ``start_game_session`` and Proof 2/3 drove their builders.
VOICE_COMMAND = "run my day"

#: Per-leg budgets that apply (plan §4e). Briefing / meeting /
#: notes have no §4e budget — their timings are recorded only.
BUILD_ITERATION_BUDGET_MS = 60000.0
BUILD_LOOP_BUDGET_MS = 600000.0
RENDER_ITERATION_BUDGET_MS = 90000.0

# ---------------------------------------------------------------------------
# Proof 2 / Proof 3, loaded by path — the day runs their chains verbatim.
# ---------------------------------------------------------------------------


def _load_proof_module(name, filename):
    """Load a sibling proof test module by file path.

    The day is every chain above running in order, so it drives
    the chains where they live instead of copying them: a copy
    would drift, and a drifted copy would prove a loop that no
    longer exists. Loading by path keeps the day honest — if a
    proof's builder changes, the day runs the new builder, and
    if the file goes missing the load fails loudly here, never
    silently. The modules are test files: importing them defines
    constants and functions, it runs no test.
    """
    path = Path(__file__).with_name(filename)
    if not path.exists():
        raise AssertionError(
            "Proof 6 needs %s at %s — the chain it drives lives there"
            % (filename, path))
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_BUILD = _load_proof_module("vyuk_proof2_for_day6", "test_build_app_proof.py")
_BLENDER = _load_proof_module("vyuk_proof3_for_day6", "test_blender_proof.py")


# ---------------------------------------------------------------------------
# The day's scripted inputs (SIMULATED where labelled, real files otherwise).
# ---------------------------------------------------------------------------

#: The morning's calendar, SIMULATED: there is no live Google
#: account on this lab, so these events stand in for today's
#: real calendar. They are fed to the REAL renderer in the
#: Google event-dict shape (``summary`` / ``start.dateTime`` /
#: ``end.dateTime``), and the leg records them as simulated.
_SIMULATED_DAY = (
    ("Team standup", 9, 30, 10, 0),
    ("Launch review", 14, 0, 15, 0),
)
_SIMULATED_ALL_DAY = "Release day"

#: The meeting's transcript, SIMULATED: the audio is synthetic
#: sine and the transcription is scripted per 60 s chunk (the
#: fake transcriber returns chunk 1, then chunk 2, then the full
#: text for the stop-time pass). The session, the live thread,
#: the mid-meeting Q&A and the notes extraction are real.
_MEETING_CHUNK_1 = (
    "We discussed the launch plan.\n"
    "Decision: the launch date is Friday 12 December.\n"
    "Action: Aayur will send the timeline to the team.")
_MEETING_CHUNK_2 = (
    "We also discussed the budget.\n"
    "Decision: the budget for the launch video is capped at zero "
    "— no paid tools.\n"
    "Action: Priya will confirm the venue for the launch demo.")
_MEETING_FULL = _MEETING_CHUNK_1 + "\n" + _MEETING_CHUNK_2

#: The notes the day reads, REAL files written to the scratch dir.
#: The launch date in the notes agrees with the meeting's decision
#: on purpose: the day cross-checks two sources and they agree.
NOTES_FILES = {
    "launch-plan.md": (
        "# Launch plan\n\n"
        "Launch date: Friday 12 December.\n"
        "The launch video budget is zero — no paid tools.\n"
        "The demo venue is still to be confirmed.\n"),
    "habits.md": (
        "# Habits\n\n"
        "Morning run, three days a week. Streak counts today.\n"),
    "meeting-prep.md": (
        "# Meeting prep\n\n"
        "Launch review at 14:00. Bring the timeline.\n"),
}
NOTES_VOICE_QUESTION = "what do my files say about the launch date"


def _p95(values):
    ordered = sorted(values)
    if not ordered:
        return 0.0
    index = max(0, min(len(ordered) - 1, int(0.95 * len(ordered))))
    return float(ordered[index])


def _sine_pcm(seconds: float = 1.0, freq: float = 440.0,
              rate: int = 16000) -> bytes:
    """Synthetic 16 kHz mono int16 PCM (a sine burst — test audio only)."""
    n = int(seconds * rate)
    samples = [
        int(12000 * math.sin(2.0 * math.pi * freq * i / rate))
        for i in range(n)
    ]
    return struct.pack(f"<{n}h", *samples)


class _ManualBackend:
    """Fake capture backend: the day feeds PCM by hand, then closes."""

    def __init__(self) -> None:
        self.opened = False
        self.closed = False
        self.overflows = 0
        self._on_chunk = None

    def open(self, on_chunk) -> None:
        self.opened = True
        self._on_chunk = on_chunk

    def feed(self, pcm_bytes: bytes) -> None:
        if self._on_chunk is not None:
            self._on_chunk(pcm_bytes)

    def close(self) -> None:
        self.closed = True


def _wait_until(predicate, timeout: float = 5.0,
                interval: float = 0.05) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


def _make_notes_search(notes_dir):
    """A real on-disk keyword scan over the scratch notes.

    The injected ``search`` seam ``file_qa`` documents: it reads
    the real files from disk and returns passages in the search
    record's shape. The ranking, the grounding and the answer
    are ``file_qa``'s own — this seam only finds the lines.
    """
    root = Path(notes_dir)

    def search(query, limit=10):
        tokens = set(re.findall(r"[a-z0-9]+", (query or "").lower()))
        hits = []
        for path in sorted(root.rglob("*")):
            if not path.is_file() or path.suffix.lower() not in (".md", ".txt"):
                continue
            try:
                lines = path.read_text(encoding="utf-8").splitlines()
            except OSError:
                continue
            for line in lines:
                stripped = line.strip()
                if not stripped:
                    continue
                line_tokens = set(
                    re.findall(r"[a-z0-9]+", stripped.lower()))
                if tokens & line_tokens:
                    hits.append({"passage": stripped,
                                 "source": str(path),
                                 "title": path.name})
        return {"available": True, "lanes": ["keyword"],
                "results": hits[:limit]}

    return search

# ---------------------------------------------------------------------------
# The legs. Each returns a leg dict:
# {"leg", "status": "done"|"failed"|"skipped", "simulated": bool,
#  "ms": float, "detail": str, "evidence": {...}}.
# A leg that raises is caught by run_day and recorded "failed" —
# the day continues, and the summary never claims it.
# ---------------------------------------------------------------------------


def _leg_briefing(ctx):
    """Leg 1 — morning briefing: real handler + real renderer.

    The real handler is called first so the run records what the
    live calendar actually says on this machine (on the lab: not
    connected — no calendar is claimed). The briefing itself is
    rendered by the real renderer over SIMULATED events, and the
    leg is marked simulated: a rendered briefing from simulated
    events is a simulated briefing, however real the renderer is.
    """
    import datetime

    now = datetime.datetime.now().astimezone()
    live_attempt = morning_briefing.get_morning_briefing()
    if not isinstance(live_attempt, str) or not live_attempt.strip():
        raise AssertionError(
            "the real briefing handler returned nothing usable")

    def _event(title, sh, sm, eh, em):
        day = now.date()
        start = datetime.datetime.combine(
            day, datetime.time(sh, sm), tzinfo=now.tzinfo)
        end = datetime.datetime.combine(
            day, datetime.time(eh, em), tzinfo=now.tzinfo)
        return {"summary": title,
                "start": {"dateTime": start.isoformat()},
                "end": {"dateTime": end.isoformat()}}

    events = [_event(title, sh, sm, eh, em)
              for title, sh, sm, eh, em in _SIMULATED_DAY]
    events.append({"summary": _SIMULATED_ALL_DAY,
                   "start": {"date": now.date().isoformat()},
                   "end": {"date": now.date().isoformat()}})
    report = {"complete": True, "scope_note": False, "partial": ""}
    text = morning_briefing.render_morning_briefing(
        now, events, report)
    for title, _sh, _sm, _eh, _em in _SIMULATED_DAY:
        if title not in text:
            raise AssertionError(
                "the rendered briefing lost the simulated event %r" % title)
    if "Free 10:00" not in text or "14:00" not in text:
        raise AssertionError(
            "the rendered briefing lost the free block between the "
            "simulated events: %r" % text)
    return {"leg": "briefing", "status": "done", "simulated": True,
            "detail": ("morning briefing rendered from SIMULATED "
                       "calendar events (2 timed + 1 all-day); the "
                       "real briefing tool on this machine reported: "
                       "%r" % live_attempt[:200]),
            "evidence": {"briefing_text": text,
                         "live_calendar_attempt": live_attempt,
                         "event_titles": [t for t, _, _, _, _ in _SIMULATED_DAY]}}


def _leg_meeting(ctx):
    """Leg 2 — meeting: real session, simulated audio + transcription.

    The REAL ``MeetingSession`` starts (manual backend, stubbed
    guard, scratch DATA_DIR — installed by the test class), the
    live thread transcribes two 60 s chunks of synthetic sine,
    a mid-meeting question is answered from the transcript-so-far
    (chunk 1 only — chunk 2 must NOT be in the answer), a second
    question after chunk 2 must see it, and ``stop()`` produces
    the real notes + action items from the same text. The audio
    is sine and the transcription is scripted — the leg is
    marked simulated, and says exactly that.
    """
    session = meeting_mod.get_session()
    if session.state != "idle":
        raise AssertionError(
            "the meeting session was not idle at the leg's start")
    ok, message = session.start("Launch review")
    if not ok:
        raise AssertionError("the meeting would not start: %s" % message)
    backend = ctx["meeting_backend"]
    try:
        for _ in range(60):
            backend.feed(_sine_pcm(1.0))
        if not _wait_until(lambda: session.live.segment_count >= 1):
            raise AssertionError(
                "no live transcript segment landed after 60 s of audio")
        answer_early = session.ask_live(
            "what did we decide about the launch date?")
        if "Friday 12 December" not in answer_early:
            raise AssertionError(
                "the mid-meeting answer missed the decision in the "
                "transcript-so-far: %r" % answer_early)
        if "budget" in answer_early.lower():
            raise AssertionError(
                "the mid-meeting answer quoted chunk 2 before it was "
                "spoken — it answered from more than the "
                "transcript-so-far: %r" % answer_early)
        for _ in range(60):
            backend.feed(_sine_pcm(1.0))
        if not _wait_until(lambda: session.live.segment_count >= 2):
            raise AssertionError(
                "no second live segment landed after 120 s of audio")
        answer_late = session.ask_live(
            "what did we decide about the budget?")
        if "capped at zero" not in answer_late:
            raise AssertionError(
                "the later answer missed the budget decision: %r"
                % answer_late)
        live_items = session.live_action_items()
        if not any("send the timeline" in item for item in live_items):
            raise AssertionError(
                "the live action items missed the timeline action: %r"
                % (live_items,))
        ok, result = session.stop()
        if not ok:
            raise AssertionError("the meeting would not stop: %r" % (result,))
        notes = result.get("notes")
        if notes is None:
            raise AssertionError(
                "stop produced no notes: %r" % (result.get("error"),))
        if notes.get("action_items") != result.get("live_action_items"):
            raise AssertionError(
                "the final notes' action items are not the live ones: "
                "%r vs %r" % (notes.get("action_items"),
                              result.get("live_action_items")))
        if "Friday 12 December" not in (result.get("transcript") or ""):
            raise AssertionError("the final transcript lost the decision")
    finally:
        if session.state == "recording":
            try:
                session.stop()
            except Exception:  # noqa: BLE001 — leg teardown is best-effort
                pass
    return {"leg": "meeting", "status": "done", "simulated": True,
            "detail": ("meeting 'Launch review': 2 live segments from "
                       "SIMULATED audio + scripted transcription; "
                       "mid-meeting question answered from the "
                       "transcript-so-far; %d action items in the "
                       "notes" % len(notes.get("action_items") or [])),
            "evidence": {"segments": 2,
                         "answer_early": answer_early,
                         "answer_late": answer_late,
                         "action_items": notes.get("action_items"),
                         "notes_title": notes.get("title")}}


def _leg_notes(ctx):
    """Leg 3 — notes: REAL file Q&A over REAL scratch notes.

    The voice question goes through the real matcher, the files
    are real files on disk in /tmp, the search is a real on-disk
    scan, and the ranking + answer are ``file_qa``'s own. LIVE.
    """
    question = file_qa.matches_file_question(NOTES_VOICE_QUESTION)
    if not question:
        raise AssertionError(
            "the file-question matcher did not route the day's notes "
            "question: %r" % NOTES_VOICE_QUESTION)
    answer = file_qa.answer_file_question(
        question, search=ctx["notes_search"],
        roots=lambda: [str(ctx["notes_dir"])])
    if "Friday 12 December" not in answer:
        raise AssertionError(
            "the notes answer missed the launch date in the scratch "
            "files: %r" % answer)
    if "launch-plan.md" not in answer:
        raise AssertionError(
            "the notes answer did not ground itself in the file it "
            "quoted: %r" % answer)
    return {"leg": "notes", "status": "done", "simulated": False,
            "detail": ("notes answered from the scratch files: the "
                       "launch date, quoted from launch-plan.md"),
            "evidence": {"question": question, "answer": answer}}


def _confined_executor(ctx, state, allowed_starts):
    """The funnel executor, confined to the day's scratch dir.

    The same shape as Proof 2/3's own executors: every write and
    every run must stay under the scratch root, and every command
    must start with an allowlisted prefix. Anything else is
    refused before the real funnel ever sees it.
    """
    root = os.path.realpath(str(ctx["scratch_root"]))

    def _is_under(path):
        target = os.path.realpath(str(path or ""))
        return target == root or target.startswith(root + os.sep)

    def executor(tool, args):
        if tool == "write_file":
            if not _is_under(args.get("filepath") or ""):
                raise ValueError(
                    "write outside the scratch dir refused: %r"
                    % (args.get("filepath"),))
        elif tool == "run_command":
            if not _is_under(args.get("working_directory") or ""):
                raise ValueError(
                    "run outside the scratch dir refused: %r"
                    % (args.get("working_directory"),))
            command = str(args.get("command") or "")
            if not any(command.startswith(prefix)
                       for prefix in allowed_starts):
                raise ValueError(
                    "command outside the proof's allowlist refused: %r"
                    % command)
        else:
            raise ValueError("unknown tool %r" % (tool,))
        result = funnel_tool_executor(tool, args)
        if (tool == "run_command"
                and state.get("stop_after_run")):
            state["stop_requested"] = True
        return result

    return executor


def _leg_build(ctx):
    """Leg 4 — build: the REAL Proof 2 fix loop, verbatim.

    Proof 2's own builder over the habit-tracker scratch app:
    scaffold (with the deliberate off-by-one) -> red run -> read
    the failure -> fix from the spec -> green run -> local commit.
    LIVE: real files, real shell, real unittest failures.
    """
    build_dir = os.path.join(str(ctx["scratch_root"]), "day-build",
                             "habit-tracker")
    os.makedirs(build_dir, exist_ok=True)
    state = {"request": _BUILD.VOICE_COMMAND,
             "app_dir": build_dir,
             "spec": dict(_BUILD.SPEC_CORRECT),
             "draft_habit": _BUILD.HABIT_BUGGY,
             "fix_attempts": 0,
             "max_fix_attempts": _BUILD.MAX_FIX_ATTEMPTS,
             "judgements": [],
             "_step_log": [],
             "_phase": "scaffold_app",
             "stop_requested": False,
             "stop_after_run": False}
    builder = _BUILD._make_build_builder(state)
    reads = {"read_failure": lambda args: _BUILD._read_failure(state),
             "read_app_file": lambda args: _BUILD._read_app_file(args)}
    started = time.monotonic()
    result = live_chain(
        builder, _confined_executor(
            ctx, state, ("python3 -m unittest", "python3 -c", "git ")),
        state, reads=reads,
        available_tools=["write_file", "run_command"],
        stop_check=lambda: bool(
            ctx["stop_requested"] or state.get("stop_requested")),
        max_steps=40)
    wall_ms = round((time.monotonic() - started) * 1000.0, 1)
    if result.status != "completed":
        raise AssertionError(
            "the build loop halted instead of going green: %s"
            % (result.reason,))
    verdicts = [j["verdict"] for j in state["judgements"]]
    if verdicts != ["red", "green"]:
        raise AssertionError(
            "the build loop did not go red-then-green: %r" % (verdicts,))
    if state["fix_attempts"] != 1:
        raise AssertionError(
            "the build loop took %d fixes, expected exactly 1"
            % state["fix_attempts"])
    iterations = _BUILD._iterations_from_log(state["_step_log"])
    totals = [round(sum(e["ms"] for e in it), 1) for it in iterations]
    if _p95(totals) > BUILD_ITERATION_BUDGET_MS:
        raise AssertionError(
            "build p95 iteration %s ms over the 60 s budget (totals %s)"
            % (_p95(totals), totals))
    if wall_ms > BUILD_LOOP_BUDGET_MS:
        raise AssertionError(
            "build loop %s ms over the 10 min budget" % wall_ms)
    return {"leg": "build", "status": "done", "simulated": False,
            "ms": wall_ms,
            "detail": ("built the habit tracker: scaffold -> red "
                       "(off-by-one in streak) -> fixed in 1 attempt "
                       "-> green -> committed locally; p95 iteration "
                       "%s ms (budget 60,000 ms)" % _p95(totals)),
            "evidence": {"verdicts": verdicts,
                         "fix_attempts": state["fix_attempts"],
                         "iteration_totals_ms": totals,
                         "wall_ms": wall_ms}}


def _leg_render(ctx):
    """Leg 5 — render: the REAL Proof 3 script-and-verify chain, verbatim.

    Proof 3's own builder over the cabin script: write the script
    (with the deliberate typo'd operator) -> run -> red -> read
    the failure -> fix the line -> re-run green -> verify the
    render file. Blender is absent on this lab (pinned below),
    so the render step runs the labelled STAND-IN — the render
    file is the stand-in's, and the leg is marked simulated.
    """
    import shutil as _shutil

    if _shutil.which("blender") is not None:
        raise AssertionError(
            "Blender is present on this machine now — the stand-in "
            "pin must fail on purpose and this leg must be re-run "
            "against the real Blender (Proof 3, §12)")
    work_dir = os.path.join(str(ctx["scratch_root"]), "day-render",
                            "blender-proof")
    os.makedirs(work_dir, exist_ok=True)
    state = {"request": _BLENDER.VOICE_COMMAND,
             "work_dir": work_dir,
             "spec_script": _BLENDER.CABIN_SCRIPT,
             "draft_script": _BLENDER.CABIN_BUGGY,
             "fix_attempts": 0,
             "max_fix_attempts": _BLENDER.MAX_FIX_ATTEMPTS,
             "judgements": [],
             "_step_log": [],
             "_phase": "write_script",
             "stop_requested": False,
             "stop_after_run": False}
    builder = _BLENDER._make_blender_builder(state)
    reads = {"read_blender_log":
             lambda args: _BLENDER._read_blender_log(state),
             "read_script_file":
             lambda args: _BLENDER._read_script_file(args),
             "check_render": lambda args: _BLENDER._check_render(state)}
    started = time.monotonic()
    result = live_chain(
        builder, _confined_executor(
            ctx, state, ("python3 blender_standin.py", "python3 -c")),
        state, reads=reads,
        available_tools=["write_file", "run_command"],
        stop_check=lambda: bool(
            ctx["stop_requested"] or state.get("stop_requested")),
        max_steps=40)
    wall_ms = round((time.monotonic() - started) * 1000.0, 1)
    if result.status != "completed":
        raise AssertionError(
            "the render loop halted instead of going green: %s"
            % (result.reason,))
    render_check = state.get("render_check") or {}
    if not render_check.get("ok"):
        raise AssertionError(
            "the render check did not pass: %r" % (render_check,))
    if not render_check.get("standin"):
        raise AssertionError(
            "the render check is not the stand-in's — it must say so")
    iterations = _BLENDER._iterations_from_log(state["_step_log"])
    totals = [round(sum(e["ms"] for e in it
                        if e["stage"] != "render_ms"), 1)
              for it in iterations]
    render_ms = [round(sum(e["ms"] for e in it
                           if e["stage"] == "render_ms"), 1)
                 for it in iterations]
    if _p95(totals) > RENDER_ITERATION_BUDGET_MS:
        raise AssertionError(
            "render p95 iteration %s ms over the 90 s budget (totals %s)"
            % (_p95(totals), totals))
    render_path = os.path.join(work_dir, "cabin_sunset.png")
    render_bytes = os.path.getsize(render_path)
    return {"leg": "render", "status": "done", "simulated": True,
            "ms": wall_ms,
            "detail": ("rendered the low-poly cabin: script -> red "
                       "(typo'd operator) -> fixed in 1 attempt -> "
                       "green -> render file verified (%d bytes, "
                       "STAND-IN, not Blender); p95 VYUK iteration "
                       "%s ms (budget 90,000 ms), stand-in render "
                       "time %s ms reported separately"
                       % (render_bytes, _p95(totals), render_ms)),
            "evidence": {"verdicts": [j["verdict"]
                                      for j in state["judgements"]],
                         "fix_attempts": state["fix_attempts"],
                         "iteration_totals_ms": totals,
                         "render_ms": render_ms,
                         "render_bytes": render_bytes,
                         "standin": True,
                         "wall_ms": wall_ms}}

# ---------------------------------------------------------------------------
# The day runner + the evening summary.
# ---------------------------------------------------------------------------

_LEG_ORDER = (
    ("briefing", _leg_briefing),
    ("meeting", _leg_meeting),
    ("notes", _leg_notes),
    ("build", _leg_build),
    ("render", _leg_render),
)


def compose_evening_summary(report):
    """The evening summary, composed from the day's ledger only.

    It reports what actually happened per leg — including what
    was simulated and what failed — and nothing else. A simulated
    leg is labelled SIMULATED, a live leg LIVE, a failed leg
    FAILED, a skipped leg SKIPPED. No leg is ever promoted: the
    summary is the ledger in words, and the honesty tests below
    pin every label.
    """
    lines = ["Evening summary — the day VYUK ran "
             "(voice command: %r)." % VOICE_COMMAND]
    for leg in report["legs"]:
        name = leg["leg"]
        ms = leg.get("ms")
        when = (" — %s ms" % ms) if isinstance(ms, (int, float)) else ""
        if leg["status"] == "done":
            kind = "SIMULATED" if leg.get("simulated") else "LIVE"
            lines.append("- %s: DONE (%s)%s — %s"
                         % (name, kind, when, leg.get("detail", "")))
        elif leg["status"] == "failed":
            lines.append("- %s: FAILED%s — %s"
                         % (name, when, leg.get("detail", "")))
        else:
            lines.append("- %s: SKIPPED%s — %s"
                         % (name, when, leg.get("detail", "")))
    failed = [leg["leg"] for leg in report["legs"]
              if leg["status"] == "failed"]
    skipped = [leg["leg"] for leg in report["legs"]
               if leg["status"] == "skipped"]
    lines.append("Total: %s ms for %d leg(s)%s."
                 % (report["total_ms"], len(report["legs"]),
                    " (day stopped early after %s)"
                    % report["stopped_after"] if report["stopped_after"]
                    else ""))
    lines.append("Legs failed: %s."
                 % (", ".join(failed) if failed else "none"))
    lines.append("Legs skipped: %s."
                 % (", ".join(skipped) if skipped else "none"))
    if report["stopped_after"]:
        lines.append("The day stopped early after the %s leg, on the "
                     "stop word — the legs after it did not run."
                     % report["stopped_after"])
    else:
        lines.append("The day ran to the end.")
    return "\n".join(lines)


def run_day(ctx):
    """Run the day, leg by leg, in order.

    The stop word is checked before every leg; a leg that fails
    halts its own chain, is recorded FAILED with the reason, and
    the day continues to the next leg — the summary must not
    claim it. ``ctx`` carries the scratch root, the notes search,
    the meeting backend, the stop flag, and (for the failure
    test) the build spec override. Returns the day report; the
    ledger JSON is written beside it in the scratch dir.
    """
    started = time.monotonic()
    legs = []
    stopped_after = None
    for name, fn in _LEG_ORDER:
        if ctx["stop_requested"]:
            legs.append({"leg": name, "status": "skipped",
                         "simulated": None, "ms": 0.0,
                         "detail": ("did not run — the day stopped "
                                    "before this leg"),
                         "evidence": {}})
            continue
        leg_started = time.monotonic()
        try:
            leg = fn(ctx)
            leg.setdefault("ms", round(
                (time.monotonic() - leg_started) * 1000.0, 1))
        except Exception as exc:  # noqa: BLE001 — a failed leg is
            # evidence, not a crashed day: record it and continue.
            leg = {"leg": name, "status": "failed",
                   "simulated": None,
                   "ms": round((time.monotonic() - leg_started) * 1000.0, 1),
                   "detail": ("this leg failed and was not claimed: %s"
                              % (exc,)),
                   "evidence": {"error": str(exc)}}
        legs.append(leg)
        if ctx.get("stop_after_leg") == name:
            ctx["stop_requested"] = True
            stopped_after = name
    total_ms = round((time.monotonic() - started) * 1000.0, 1)
    report = {"voice_command": VOICE_COMMAND,
              "legs": legs,
              "total_ms": total_ms,
              "stopped_after": stopped_after,
              "summary": ""}
    report["summary"] = compose_evening_summary(report)
    ledger_path = os.path.join(str(ctx["scratch_root"]), "day-ledger.json")
    with open(ledger_path, "w", encoding="utf-8") as handle:
        json.dump({key: value for key, value in report.items()},
                  handle, indent=2, ensure_ascii=False, default=str)
    return report


# ---------------------------------------------------------------------------
# The tests.
# ---------------------------------------------------------------------------


class TestDayInTheLife(unittest.TestCase):
    """One scratch day per test, in a fresh /tmp dir."""

    def setUp(self):
        super().setUp()
        self._tmpdir = tempfile.mkdtemp(prefix="vyuk-proof-6-")
        self._scratch = Path(self._tmpdir)
        self._notes_dir = self._scratch / "notes"
        self._notes_dir.mkdir()
        for name, text in NOTES_FILES.items():
            (self._notes_dir / name).write_text(text, encoding="utf-8")
        self._handler_calls = []

        def handler(name, summary):
            self._handler_calls.append(name)
            return True

        confirm_gate.register_handler(handler)
        # Meeting seams (the TestMeetilyLiveSession shape): the
        # session writes into the scratch dir, the guard allows,
        # the backend is manual, and the transcriber is scripted
        # per call — chunk 1, chunk 2, then the full text for the
        # stop-time pass. The audio is sine; the transcription is
        # scripted; everything between is real.
        self._meeting_dir = self._scratch / "meetings"
        self._meeting_dir.mkdir()
        self._data_patch = mock.patch.object(
            meeting_mod, "_DATA_DIR", self._meeting_dir)
        self._data_patch.start()
        self._guard_patch = mock.patch.object(
            capture_guard, "ensure_capture_allowed",
            return_value=(True, "ok"))
        self._guard_patch.start()
        self._started_patch = mock.patch.object(
            capture_guard, "note_capture_started")
        self._started_patch.start()
        self._ended_patch = mock.patch.object(
            capture_guard, "note_capture_ended")
        self._ended_patch.start()
        self._backend = _ManualBackend()
        meeting_mod.set_capture_backend(self._backend)
        self._transcribe_calls = []

        def _fake_transcribe(pcm_bytes):
            self._transcribe_calls.append(bytes(pcm_bytes))
            call = len(self._transcribe_calls)
            if call == 1:
                text = _MEETING_CHUNK_1
            elif call == 2:
                text = _MEETING_CHUNK_2
            else:
                text = _MEETING_FULL
            return {"engine": "faster-whisper", "text": text,
                    "segments": [], "language": "en",
                    "model_arg": "small", "elapsed_s": 0.01,
                    "error": None}

        self._transcribe_patch = mock.patch.object(
            meeting_mod, "_transcribe_pcm", side_effect=_fake_transcribe)
        self._transcribe_patch.start()

    def tearDown(self):
        session = meeting_mod.get_session()
        if session.state == "recording":
            try:
                session.stop()
            except Exception:  # noqa: BLE001 — tearDown is best-effort
                pass
        self._transcribe_patch.stop()
        meeting_mod.reset_seams()
        self._ended_patch.stop()
        self._started_patch.stop()
        self._guard_patch.stop()
        self._data_patch.stop()
        try:
            confirm_gate.register_handler(None)
        finally:
            shutil.rmtree(self._tmpdir, ignore_errors=True)
        super().tearDown()

    def _ctx(self, **overrides):
        ctx = {"scratch_root": self._scratch,
               "notes_dir": self._notes_dir,
               "notes_search": _make_notes_search(self._notes_dir),
               "meeting_backend": self._backend,
               "stop_requested": False,
               "stop_after_leg": None}
        ctx.update(overrides)
        return ctx

    def _leg_by_name(self, report, name):
        for leg in report["legs"]:
            if leg["leg"] == name:
                return leg
        raise AssertionError("no leg %r in the report" % name)

    def test_full_day_runs_in_order(self):
        """The whole day, leg by leg, in order, each verified."""
        report = run_day(self._ctx())
        self.assertEqual(
            [leg["leg"] for leg in report["legs"]],
            ["briefing", "meeting", "notes", "build", "render"])
        for leg in report["legs"]:
            self.assertEqual(leg["status"], "done", leg)
            self.assertIsInstance(leg["ms"], float)
            self.assertGreaterEqual(leg["ms"], 0.0)
        self.assertIsNone(report["stopped_after"])
        # Per-leg budgets that apply (§4e): build and render only.
        build = self._leg_by_name(report, "build")
        self.assertEqual(build["evidence"]["verdicts"], ["red", "green"])
        self.assertLessEqual(
            _p95(build["evidence"]["iteration_totals_ms"]),
            BUILD_ITERATION_BUDGET_MS)
        render = self._leg_by_name(report, "render")
        self.assertEqual(render["evidence"]["verdicts"], ["red", "green"])
        self.assertLessEqual(
            _p95(render["evidence"]["iteration_totals_ms"]),
            RENDER_ITERATION_BUDGET_MS)
        # A real day's wall-clock is dominated by the user's
        # meetings and Blender's render time, not by VYUK: the
        # total is recorded, not budgeted.
        self.assertGreater(report["total_ms"], 0.0)
        self.assertAlmostEqual(
            report["total_ms"],
            sum(leg["ms"] for leg in report["legs"]),
            delta=report["total_ms"] * 0.5 + 500.0)
        # The ledger on disk holds legs + timings + summary, and no
        # image data: the only image-like value is the render
        # filename (a name, not pixels), recorded as the stand-in's.
        ledger = json.loads(
            (self._scratch / "day-ledger.json").read_text(
                encoding="utf-8"))
        self.assertEqual(len(ledger["legs"]), 5)
        self.assertEqual(ledger["summary"], report["summary"])
        blob = json.dumps(ledger)
        self.assertNotIn("base64", blob)
        self.assertNotIn("data:image", blob)

    def test_evening_summary_honesty(self):
        """The summary labels every leg honestly — simulated as
        simulated, live as live, and never claims what it did not do."""
        report = run_day(self._ctx())
        summary = report["summary"]
        for name, kind in (("briefing", "SIMULATED"),
                           ("meeting", "SIMULATED"),
                           ("notes", "LIVE"),
                           ("build", "LIVE"),
                           ("render", "SIMULATED")):
            line = next(ln for ln in summary.splitlines()
                        if ln.startswith("- %s:" % name))
            self.assertIn(kind, line, line)
            self.assertIn("DONE", line, line)
        self.assertIn("Legs failed: none.", summary)
        self.assertIn("The day ran to the end.", summary)
        # The briefing's live-calendar attempt is in the ledger,
        # not dressed up as a real calendar read.
        briefing = self._leg_by_name(report, "briefing")
        self.assertTrue(briefing["simulated"])
        self.assertIn("Team standup",
                      briefing["evidence"]["briefing_text"])

    def test_stop_word_mid_day(self):
        """The stop word after the meeting halts the day at the
        next leg boundary — no further leg runs, and the summary
        reports the partial day honestly."""
        report = run_day(self._ctx(stop_after_leg="meeting"))
        self.assertEqual(report["stopped_after"], "meeting")
        self.assertEqual(
            [(leg["leg"], leg["status"]) for leg in report["legs"]],
            [("briefing", "done"), ("meeting", "done"),
             ("notes", "skipped"), ("build", "skipped"),
             ("render", "skipped")])
        # Nothing from the later legs was ever written.
        self.assertFalse((self._scratch / "day-build").exists())
        self.assertFalse((self._scratch / "day-render").exists())
        summary = report["summary"]
        self.assertIn("The day stopped early after the meeting leg",
                      summary)
        self.assertIn("- notes: SKIPPED", summary)
        self.assertIn("- build: SKIPPED", summary)
        self.assertIn("- render: SKIPPED", summary)
        self.assertIn("Legs skipped: notes, build, render.", summary)
        self.assertNotIn("build: DONE", summary)
        self.assertNotIn("render: DONE", summary)

    def test_failed_build_leg_reported_not_claimed(self):
        """A leg that fails halts its own chain and is reported
        FAILED — the day continues, and the summary never claims
        the build went green."""
        # The broken spec is the spec itself being wrong: every fix
        # rewrites streak from it and the run stays red, so the
        # stop rule halts after exactly 3 fixes. The broken build
        # leg is Proof 2's own builder with the broken spec — the
        # same shape as Proof 2's stop-rule test, run inside the
        # day so the day's failure handling is what gets proven.
        def _broken_build(ctx):
            build_dir = os.path.join(str(ctx["scratch_root"]), "day-build",
                                     "habit-tracker")
            os.makedirs(build_dir, exist_ok=True)
            state = {"request": _BUILD.VOICE_COMMAND,
                     "app_dir": build_dir,
                     "spec": {"streak": _BUILD._STREAK_BROKEN_SPEC,
                              "complete": _BUILD._COMPLETE,
                              "add_habit": _BUILD._ADD_HABIT},
                     "draft_habit": _BUILD.HABIT_BUGGY,
                     "fix_attempts": 0,
                     "max_fix_attempts": _BUILD.MAX_FIX_ATTEMPTS,
                     "judgements": [],
                     "_step_log": [],
                     "_phase": "scaffold_app",
                     "stop_requested": False,
                     "stop_after_run": False}
            builder = _BUILD._make_build_builder(state)
            reads = {"read_failure":
                     lambda args: _BUILD._read_failure(state),
                     "read_app_file":
                     lambda args: _BUILD._read_app_file(args)}
            result = live_chain(
                builder, _confined_executor(
                    ctx, state,
                    ("python3 -m unittest", "python3 -c", "git ")),
                state, reads=reads,
                available_tools=["write_file", "run_command"],
                stop_check=lambda: bool(state.get("stop_requested")),
                max_steps=40)
            if result.status != "halted":
                raise AssertionError(
                    "the broken-spec build did not halt: %s"
                    % (result.status,))
            if state["fix_attempts"] != _BUILD.MAX_FIX_ATTEMPTS:
                raise AssertionError(
                    "the stop rule did not halt after exactly %d fixes "
                    "(got %d)" % (_BUILD.MAX_FIX_ATTEMPTS,
                                  state["fix_attempts"]))
            raise AssertionError(
                "the build leg failed: %s" % (result.reason,))

        # run_day resolves the leg functions from the module-global
        # _LEG_ORDER, so patching that one name swaps the leg.
        broken_order = (("briefing", _leg_briefing),
                        ("meeting", _leg_meeting),
                        ("notes", _leg_notes),
                        ("build", _broken_build),
                        ("render", _leg_render))
        with mock.patch.dict(globals(), {"_LEG_ORDER": broken_order}):
            report = run_day(self._ctx())
        build = self._leg_by_name(report, "build")
        self.assertEqual(build["status"], "failed", build)
        self.assertIn("tried 3 fixes", build["detail"])
        # The day continued: the render still ran and is DONE, and
        # the day ran to the end — with a failed leg in it.
        render = self._leg_by_name(report, "render")
        self.assertEqual(render["status"], "done", render)
        summary = report["summary"]
        self.assertIn("- build: FAILED", summary)
        self.assertIn("Legs failed: build.", summary)
        self.assertIn("The day ran to the end.", summary)
        self.assertNotIn("- build: DONE", summary)

    def test_meeting_question_from_transcript_so_far(self):
        """The mid-meeting question is answered only from the
        transcript-so-far: the answer before chunk 2 cannot quote
        chunk 2, and the answer after it can."""
        ctx = self._ctx(stop_after_leg="meeting")
        report = run_day(ctx)
        meeting = self._leg_by_name(report, "meeting")
        self.assertEqual(meeting["status"], "done", meeting)
        early = meeting["evidence"]["answer_early"]
        late = meeting["evidence"]["answer_late"]
        self.assertIn("Friday 12 December", early)
        self.assertNotIn("budget", early.lower())
        self.assertIn("capped at zero", late)
        items = meeting["evidence"]["action_items"]
        self.assertTrue(any("send the timeline" in item for item in items))
        self.assertTrue(any("confirm the venue" in item for item in items))
        self.assertEqual(len(self._transcribe_calls), 3)

    def test_briefing_labels_simulated_calendar(self):
        """The briefing leg records the real handler's answer and
        renders from SIMULATED events — it never claims a real
        calendar was read."""
        leg = _leg_briefing(self._ctx())
        self.assertEqual(leg["status"], "done")
        self.assertTrue(leg["simulated"])
        text = leg["evidence"]["briefing_text"]
        self.assertIn("Team standup", text)
        self.assertIn("Launch review", text)
        self.assertIn("Release day", text)
        # The live attempt is recorded verbatim in the ledger, so
        # the runbook can see what the real calendar said here.
        attempt = leg["evidence"]["live_calendar_attempt"]
        self.assertIsInstance(attempt, str)
        self.assertTrue(attempt.strip())

    def test_notes_answer_grounded_in_scratch_files(self):
        """The notes leg answers from the real scratch files, and
        the answer quotes the file it came from."""
        leg = _leg_notes(self._ctx())
        self.assertEqual(leg["status"], "done")
        self.assertFalse(leg["simulated"])
        self.assertIn("Friday 12 December", leg["evidence"]["answer"])
        self.assertIn("launch-plan.md", leg["evidence"]["answer"])
        # The notes cross-check the meeting: both sources agree on
        # the launch date, and the leg's evidence shows it.
        self.assertEqual(leg["evidence"]["question"], "the launch date")


if __name__ == "__main__":
    unittest.main()
