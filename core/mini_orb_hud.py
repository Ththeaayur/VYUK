"""VYUK mini orb — Wave 3 (H-01–H-04): live mini-HUD, pure logic.

No Qt here: everything in this module is importable and testable
without a GUI. The widget (gui/mini_orb.py) owns painting and
expand/collapse; the window (gui/window_memory_presence.py) owns
the data feed; this module owns the three things that must never
drift between them:

* the privacy allowlist (H-04) — what text may ever appear on
  the orb, and how sensitive text is neutralised;
* the progress fraction for a running coordinator task;
* the timer-ring state for a PF-22 alarm.

SEAMS (plan U-5, named before building — H-03):

* Last-heard text — ``BridgeSignals.transcript_received`` (Qt
  signal, queued onto the GUI thread) -> ``MainWindow._on_transcript``
  (gui/window_session_learning.py), role == "user". That is the
  ONLY source: the live session's transcript is never read
  directly from the worker thread.
* Current-step text + job progress — ``BridgeSignals.tool_executed``
  -> ``MainWindow._on_tool`` (gui/window_session_suggestions.py)
  for the latest tool's friendly name, and the live coordinator
  (``live_session._task_coordinator`` first, the window's own
  ``_task_coordinator`` second — the same lookup
  ``_mini_orb_live_coordinator`` already uses for Stop) via
  ``live_task()``: ``task.steps[task._index]`` is the current
  step (label, else tool), ``len(task.outcomes) / len(task.steps)``
  is the progress. Fallback when no coordinator holds a task:
  ``core.brain.task_ledger.TaskLedger`` over
  ``data/task_ledger.json`` (``default_ledger_path()``) —
  ``list_interrupted()`` summaries carry ``completed`` and
  ``remaining_labels``; progress is completed /
  (completed + remaining). The ledger is read on the GUI thread
  only, under its own lock.
* Timer state — PF-22 alarms store: ``core/daily_alarms.AlarmStore``
  over ``core/w7_wiring_daily.daily_store_path()`` =
  ``DATA_DIR/daily_v562.json``, read through
  ``core/w7_wiring_daily.list_daily_alarms(status="pending")``.
  There is NO tool named ``set_timer`` (plan U-3) and no
  separate timer store: timers ARE alarms in this store
  (``kind`` "alarm" / "timer" / "reminder"; ``set_reminder`` is
  the tool that writes them). The nearest pending alarm is the
  ring; when it fires, ``AlarmStore.tick()`` (via the routine
  scheduler's ``daily_tick``) persists it ``fired`` before any
  report, and the HUD sees the pending -> fired transition.
* Thread hop — the same guarded hop the status strip sink uses
  (gui/window_memory_presence.py ``_status_strip_sink`` /
  ``_drain_status_strip_sink``): worker data arrives only via
  queued Qt signals (``BridgeSignals``) or a GUI-thread QTimer
  (the window's 1 s HUD refresh); the orb is never touched
  from a worker thread and no store is ever read cross-thread
  by the HUD. The window reads the coordinator, ledger and
  alarms store on the GUI thread and hands the orb plain
  values through ``MiniOrb.set_hud``.

PRIVACY (H-04, D-ORB-06): the HUD may show only the last-heard
text (truncated to 40 chars), the current step (one line) and a
timer label. NEVER: 2FA codes, passwords, ID numbers, message
bodies the user did not ask to see (W-83 precedent: 2FA digits
spoken aloud was a safety gap — the HUD must not repeat it in
pixels). Sanitising runs BEFORE truncating, so a secret is never
truncated into legibility, and a redacted value is replaced with
"•••" or omitted — never echoed, never partially shown.
"""

from __future__ import annotations

import re
from datetime import datetime

# D-ORB-06: last-heard truncated to 40 chars; HUD shown 8 s.
HUD_HEARD_MAX_CHARS = 40
HUD_STEP_MAX_CHARS = 40
HUD_SHOW_MS = 8000
# D-ORB-07: auto-expand only for jobs over 30 s.
HUD_AUTO_EXPAND_JOB_S = 30.0
# The HUD panel width when expanded (orb 92 px + panel).
HUD_EXPANDED_WIDTH = 300

_REDACTED = "•••"

# An email address anywhere in HUD text is never shown.
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
# "password: hunter2" / "passcode is 1234" / "my pin is 9876" —
# the value after the keyword is redacted whole. The keyword
# itself stays (it names the kind of thing, not the secret).
_SECRET_KEYWORD_RE = re.compile(
    r"(?i)\b(password|passcode|passwd|pwd|pin|otp|"
    r"verification\s+code|2fa\s+code|security\s+code|auth\s+code)"
    r"(\s*(?:is|:|=)?\s*)([^\s,;]+)")
# A bare digit run of 4+ is a code until proven otherwise: 2FA
# codes are 4–8 digits, and no HUD line legitimately needs a
# 4-digit run (a timer label says "5 min", a step says "step 2").
# Runs of 1–3 digits (step numbers, "in 5 minutes") pass through.
_DIGIT_RUN_RE = re.compile(r"\d[\d\s-]{3,}\d|\d{4,}")
# A long digit run is an ID / phone / account number.
_LONG_DIGIT_RE = re.compile(r"\d{10,}")
# A card-shaped group (1234 5678 9012 3456) — caught by the run
# rule too, but named here so the intent is explicit.
_CARD_RE = re.compile(r"\b(?:\d[ -]?){13,19}\b")


def sanitize_hud_text(text) -> str:
    """Apply the H-04 allowlist to one HUD line.

    Returns the line safe to paint: emails, secret-keyword values,
    digit runs of 4+ (codes, IDs, card groups) become "•••".
    Sanitising happens BEFORE any truncation, so a secret can
    never survive by being cut short. An empty/blank line stays
    empty — nothing is invented to fill it.
    """
    text = str(text or "").strip()
    if not text:
        return ""
    text = _EMAIL_RE.sub(_REDACTED, text)
    text = _SECRET_KEYWORD_RE.sub(
        lambda m: "%s%s%s" % (m.group(1), m.group(2), _REDACTED), text)
    text = _CARD_RE.sub(_REDACTED, text)
    text = _LONG_DIGIT_RE.sub(_REDACTED, text)
    # Digit runs: replace each run of 4+ digits (allowing the
    # spaces/dashes inside a grouped code) with one "•••".
    text = _DIGIT_RUN_RE.sub(_REDACTED, text)
    return text


def truncate_hud_text(text, limit: int = HUD_HEARD_MAX_CHARS) -> str:
    """Truncate AFTER sanitising (H-04): the caller must have
    sanitised first — this only shortens, never leaks."""
    text = str(text or "")
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)] + "…"


def hud_line(text, limit: int = HUD_HEARD_MAX_CHARS) -> str:
    """One HUD line, allowlisted end to end: sanitise, then
    truncate. The single entry point the widget and the window
    both use — no caller hand-rolls the order."""
    return truncate_hud_text(sanitize_hud_text(text), limit)


def progress_fraction(completed: int, total: int):
    """0.0–1.0 for a running job, or None when there is no job
    (total 0 / unknown). A finished job is 1.0, never None."""
    try:
        total = int(total)
        completed = int(completed)
    except (TypeError, ValueError):
        return None
    if total <= 0:
        return None
    return max(0.0, min(1.0, completed / total))


def task_progress(task):
    """Progress + current-step label for a live coordinator Task
    (or a ledger summary dict — same keys, different shape).

    Returns (fraction_or_None, step_label). A Task exposes
    ``steps`` (StepDef: .label / .tool), ``outcomes`` and
    ``_index``; a ledger summary exposes ``completed``,
    ``remaining_labels`` and ``remaining_tools``. Anything else
    is no job: (None, ""). Never raises.
    """
    try:
        if isinstance(task, dict):
            completed = int(task.get("completed") or 0)
            remaining = task.get("remaining_labels") or []
            total = completed + len(remaining)
            label = str(remaining[0] if remaining else
                        task.get("title") or "")
            return progress_fraction(completed, total), label
        steps = list(getattr(task, "steps", None) or [])
        if not steps:
            return None, ""
        outcomes = list(getattr(task, "outcomes", None) or [])
        index = int(getattr(task, "_index", 0) or 0)
        step = steps[index] if 0 <= index < len(steps) else steps[-1]
        label = str(getattr(step, "label", "") or
                    getattr(step, "tool", "") or "")
        return progress_fraction(len(outcomes), len(steps)), label
    except Exception:  # noqa: BLE001 — a bad task is no job
        return None, ""


def next_pending_alarm(alarms, now: datetime | None = None):
    """The nearest pending alarm (the timer ring's alarm), or
    None. ``alarms`` are Alarm objects (``.fire_at`` datetime,
    ``.label``, ``.id``, ``.status``) as ``AlarmStore.list``
    returns them. Past-due pending alarms sort first — they are
    about to fire, not ignorable."""
    pending = [a for a in (alarms or [])
               if str(getattr(a, "status", "")) == "pending"]
    if not pending:
        return None
    return min(pending, key=lambda a: getattr(a, "fire_at"))


def timer_ring(alarms, now: datetime, seen_totals: dict):
    """Timer-ring state for the nearest pending alarm.

    Returns None when no alarm is pending (ring clears), else
    ``{"alarm_id", "label", "remaining_s", "fraction"}``.
    ``fraction`` is remaining / total, where ``total`` is
    recorded the FIRST time an alarm id is seen (fire_at minus
    that first-seen now) and kept in ``seen_totals`` — the
    Alarm record carries no created_at, so the first sighting
    is the only honest total. An alarm first seen already
    nearly due gets total == remaining (fraction 1.0, shrinking
    from there); a re-armed alarm (new id) starts fresh.
    """
    alarm = next_pending_alarm(alarms, now)
    if alarm is None:
        return None
    alarm_id = str(getattr(alarm, "id", ""))
    fire_at = getattr(alarm, "fire_at")
    if fire_at.tzinfo is not None and now.tzinfo is None:
        now = now.astimezone()
    elif fire_at.tzinfo is None and now.tzinfo is not None:
        fire_at = fire_at.astimezone()
    remaining = max(0.0, (fire_at - now).total_seconds())
    total = seen_totals.get(alarm_id)
    if total is None:
        total = max(remaining, 1.0)
        seen_totals[alarm_id] = total
    return {
        "alarm_id": alarm_id,
        "label": hud_line(getattr(alarm, "label", "")),
        "remaining_s": remaining,
        "fraction": max(0.0, min(1.0, remaining / total)),
    }


def detect_fired_alarms(previous_pending_ids, alarms):
    """Alarms that were pending at the last poll and are now
    ``fired`` — the ring-clear + pulse + "says so" trigger.
    Returns the fired Alarm objects (label included, sanitised
    by the caller before display). A pending alarm that simply
    vanished (cancelled/dismissed) is not a firing."""
    previous = set(str(i) for i in (previous_pending_ids or []))
    fired = []
    for alarm in (alarms or []):
        if (str(getattr(alarm, "id", "")) in previous
                and str(getattr(alarm, "status", "")) == "fired"):
            fired.append(alarm)
    return fired


def format_timer_label(remaining_s: float) -> str:
    """'12:34' / '4:05' / '45s' for the ring's centre label —
    plain countdown words, no alarm message body (H-04: a
    message body the user did not ask to see never shows)."""
    try:
        total = max(0, int(remaining_s))
    except (TypeError, ValueError):
        return ""
    if total < 60:
        return "%ds" % total
    minutes, seconds = divmod(total, 60)
    if minutes < 60:
        return "%d:%02d" % (minutes, seconds)
    hours, minutes = divmod(minutes, 60)
    return "%d:%02d:%02d" % (hours, minutes, seconds)
