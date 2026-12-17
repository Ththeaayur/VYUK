"""The "Did it do what you asked?" question (installer plan I4).

One question, once, after the first task — never during it, never
before any task, never twice. The decision is pure (Qt-free) so
the Home card and the tests share it:

* due — the first task completed (the funnel's
  ``first_task_completed`` milestone: the first successful task,
  guided or spoken), the user is onboarded, and the guided-task
  card is neither answered nor dismissed
  (``first_run/guided_task_done``). A "not quite" answer is NOT
  a dismissal: the card stays and Try can be tapped again, and
  the question is due again for the new attempt — the attempt's
  sent stamp must be newer than the last answer's stamp
  (coordinator integration, Phase 4). A voice retry with no tap
  has no sent stamp, so it does not re-ask; Try is the retry
  path, and the phase log records that limit.
* the answer itself is recorded by the existing ledger path
  (``core/record_family.record_first_run_feedback``) — this module
  records nothing; it only decides WHEN the question may show.
* try-again — the Try button disables while the task runs; if the
  task never completes (no milestone) the button re-enables after
  TRY_AGAIN_AFTER_S, so a failed run never strands the card with
  a dead Try button and no question.

The question lands on the next Home refresh after the task
completes (``_refresh_setup_cards``) — never while the turn is
still running, and never on a timer that could fire mid-task.
"""

from __future__ import annotations

from datetime import datetime, timezone

#: The funnel milestone that says the first task completed
#: (core/funnel/tools_registry_exec_setup.py records it on the
#: first successful execute, guided or spoken).
FIRST_TASK_EVENT = "first_task_completed"

#: How long a Try tap may stay disabled with no completion before
#: the button comes back: the guided task is local (open Notepad,
#: type a name) and completes in seconds when it works; a voice
#: turn can take tens of seconds end to end. Two minutes is safely
#: beyond any single turn while short enough that a failed run
#: never strands the user.
TRY_AGAIN_AFTER_S = 120


def first_task_completed(*, events=None) -> bool:
    """True when the first-task milestone is recorded. ``events``
    is an injected milestone list (tests); without it the live
    log is read. Never raises — an unreadable log reads as no
    completed task, never as a completed one."""
    try:
        if events is None:
            from . import milestones as _milestones

            events = _milestones.read_events()
        return any(isinstance(item, dict)
                   and item.get("event") == FIRST_TASK_EVENT
                   for item in (events or []))
    except Exception:  # noqa: BLE001 — unreadable reads as not done
        return False


def latest_answer_ts(entries=None) -> str | None:
    """Timestamp (the chain row's ``ts``) of the newest I4 answer
    for the guided task, or None when no answer exists.
    ``entries`` is newest-first, as returned by
    record_family.read_events("first-run-feedback"). A row for
    another task never counts (same rule as
    gui/window_home_hud.latest_first_run_answer). Never raises
    — unreadable or timestamp-less rows read as no answer."""
    try:
        for entry in entries or []:
            if not isinstance(entry, dict):
                continue
            data = entry.get("data") or {}
            if not isinstance(data, dict):
                data = entry
            if str(data.get("answer") or "").strip().lower() not in (
                    "yes", "not_quite"):
                continue
            if (str(data.get("task") or "").strip().casefold()
                    != "open notepad and type my name"):
                continue
            ts = entry.get("ts") or data.get("ts")
            return str(ts) if ts else None
        return None
    except Exception:  # noqa: BLE001 — unreadable reads as no answer
        return None


def _parse_stamp(value) -> object:
    """Parse an ISO timestamp to an aware datetime, or None.
    Chain stamps are naive UTC ("%Y-%m-%dT%H:%M:%S"); Try stamps
    carry their offset. A naive stamp reads as UTC. Never raises."""
    try:
        if not value:
            return None
        parsed = datetime.fromisoformat(str(value))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed
    except Exception:  # noqa: BLE001 — unparseable is not a stamp
        return None


def feedback_due(*, onboarded: bool, guided_task_done: bool,
                 completed: bool | None = None,
                 events=None, last_answer_ts=None,
                 last_sent_at=None) -> bool:
    """True only when the I4 question may show: the user is
    onboarded, the guided-task card is neither answered nor
    dismissed, and the first task completed. ``completed`` is an
    injected completion bool (tests / a caller that already read
    the log); without it the milestone log is read. Never raises.

    Retry rule (coordinator integration, Phase 4): a "not
    quite" answer does not end the offer — the card stays and
    Try can be tapped again. The question is due again only for
    a NEW attempt: ``last_sent_at`` (the latest Try tap) must be
    newer than ``last_answer_ts`` (the latest I4 answer). With
    no answer yet the question is due on completion, as before;
    with an answer and no newer tap it is not due — a voice
    retry with no tap does not re-ask (Try is the retry path).
    An unparseable stamp never re-asks."""
    try:
        if not bool(onboarded):
            return False
        if bool(guided_task_done):
            return False
        if completed is None:
            completed = first_task_completed(events=events)
        if not bool(completed):
            return False
        if last_answer_ts is None:
            return True
        sent = _parse_stamp(last_sent_at)
        answered = _parse_stamp(last_answer_ts)
        if sent is None or answered is None:
            return False
        return sent > answered
    except Exception:  # noqa: BLE001 — unreadable reads as not due
        return False


def try_again_due(sent_at: str | None, *, now=None,
                  completed: bool = False) -> bool:
    """True when a Try tap may be offered again: the task never
    completed and the tap is older than TRY_AGAIN_AFTER_S. ``now``
    is an injected aware datetime (tests); without it, now.
    Never raises — an unparseable stamp never re-enables."""
    try:
        if bool(completed):
            return False
        if not sent_at:
            return False
        sent = datetime.fromisoformat(str(sent_at))
        if sent.tzinfo is None:
            return False
        current = now if now is not None \
            else datetime.now().astimezone()
        return (current - sent).total_seconds() > TRY_AGAIN_AFTER_S
    except Exception:  # noqa: BLE001 — a broken clock never retries
        return False


GUIDED_OFFER_DAYS = 7
GUIDED_FIRST_SEEN_KEY = "first_run/guided_task_first_seen"


def guided_offer_due(first_seen_stamp, *, now=None):
    """(show, stamp_to_write) for the guided first-task offer.

    The offer is a first-week prompt: it shows for
    GUIDED_OFFER_DAYS from the first time it was seen, then
    stops on its own even if never tried or dismissed. A
    missing or garbled stamp starts the week now. A future
    stamp shows. Never raises."""
    try:
        current = now if now is not None \
            else datetime.now().astimezone()
        seen = _parse_stamp(first_seen_stamp)
        if seen is None:
            return True, current.isoformat(timespec="seconds")
        age_days = (current - seen).total_seconds() / 86400.0
        return age_days <= GUIDED_OFFER_DAYS, None
    except Exception:
        return True, None


def guided_offer_visible(get, set_value, *, now=None) -> bool:
    """Read the first-seen stamp through ``get``, write it back
    through ``set_value`` when the week starts, and say whether
    the guided offer may still show. Never raises; a broken
    store shows the offer rather than hiding it on a guess."""
    try:
        show, stamp = guided_offer_due(
            get(GUIDED_FIRST_SEEN_KEY), now=now)
        if stamp:
            set_value(GUIDED_FIRST_SEEN_KEY, stamp)
        return bool(show)
    except Exception:
        return True
