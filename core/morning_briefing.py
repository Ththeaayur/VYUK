"""The deterministic morning briefing (round-3 fix Q6, section-B B10).

The failure: the model was asked for a morning briefing and said
"your schedule is entirely clear" from `whats_pending` (reminders
only), never calling `get_todays_schedule` — in runs 2–3 of the
section-B day flows, despite an explicit instruction to call it.
There was no dedicated briefing tool; the model had to choose the
calendar tool and didn't reliably. Worse, `get_todays_schedule`
isn't resident in the desktop profile (the default Live profile),
so the model can only reach it through `use_toolbox`, which it does
not route a by-name demand through (field-check fix #10, V2 — the
`get_current_time_date` precedent).

The fix, per the parent ruling, is a DETERMINISTIC tool, not a
prompt change: `get_morning_briefing` reads the calendar itself
(the structured fetch, not a sentence to parse) and renders the
briefing from what the fetch actually returned:

- events with times, in start order (the existing `_format_event`
  lines), plus the free blocks between consecutive timed events
  and any overlaps named honestly;
- "No events scheduled today." ONLY when the fetch succeeded and
  returned zero events — never as a fallback;
- a fetch failure surfaces as the failure sentence (not connected /
  couldn't read), never as an empty day;
- nothing is invented: every line in the briefing comes from a
  fetched event or from the clock.

The render is a pure function of (now, events, report) so tests can
drive it with fabricated events; the handler is the thin seam that
fetches and renders. The tool is a read (no confirm gate).
"""

import datetime

from .google_services_calendar import (
    _calendar_trailer,
    _event_start,
    _format_event,
    _WEEKDAYS,
    _MONTHS,
    todays_schedule_data,
)


def _timed_span(event):
    """(start, end, title) for a timed event, else None."""
    parsed = _event_start(event)
    if parsed is None or parsed[0] != "timed":
        return None
    _kind, begin, finish = parsed
    title = (event.get("summary") or "(untitled event)").strip()
    return (begin, finish, title)


def _render_sections(email=None, files_due=None, browser_tabs=None,
                     catchup=None):
    """The 14d sections, appended after the money block (Phase 14,
    14d). Each section is a dict from its collector, or None
    (section absent — the surface is not picked, or the caller
    did not ask). A failed section renders its failure sentence
    (C-14d-3): partial is disclosed, never smoothed over. The
    email section names who needs a reply and how many — never a
    subject or a body; a subject is read only when the user asks
    for the detail in a turn."""
    parts = []
    if email is not None:
        if not email.get("ok"):
            parts.append("\nEmail: %s" % email.get("error", "couldn't be read."))
        elif email.get("unread", 0) == 0:
            parts.append("\nEmail: inbox zero.")
        else:
            needs = email.get("needs_reply") or []
            line = ("\nEmail: %d unread — %d need%s a reply"
                    % (email.get("unread", 0), len(needs),
                       "s" if len(needs) == 1 else ""))
            if needs:
                senders = [str(r.get("sender") or "Unknown sender")
                           for r in needs[:3]]
                line += " — from %s" % ", ".join(senders)
                if len(needs) > 3:
                    line += " and %d more" % (len(needs) - 3)
            line += "."
            parts.append(line)
    if files_due is not None:
        if not files_due.get("ok"):
            parts.append("\nDue today: %s"
                         % files_due.get("error", "couldn't be read."))
        elif not files_due.get("due"):
            parts.append("\nDue today: nothing due.")
        else:
            due = files_due["due"]
            labels = [str(d.get("label") or "Untitled") for d in due[:5]]
            line = "\nDue today: %d — %s." % (len(due), ", ".join(labels))
            if len(due) > 5:
                line += " (and %d more)" % (len(due) - 5)
            parts.append(line)
    if browser_tabs is not None:
        if not browser_tabs.get("ok"):
            parts.append("\nBrowser tabs: %s"
                         % browser_tabs.get("error", "couldn't be read."))
        elif not browser_tabs.get("count"):
            parts.append("\nBrowser tabs: none open.")
        else:
            tabs = browser_tabs.get("tabs") or []
            line = ("\nBrowser tabs: %d open"
                    % browser_tabs.get("count", 0))
            if tabs:
                line += " — %s" % ", ".join(str(t) for t in tabs[:5])
                if len(tabs) > 5:
                    line += " and %d more" % (len(tabs) - 5)
            line += "."
            parts.append(line)
    if catchup:
        parts.append("\nWhile you were away: %s" % catchup)
    return "".join(parts)


def render_morning_briefing(now, events, report, name=None,
                            money_lines=None, email=None, files_due=None,
                            browser_tabs=None, catchup=None):
    """The briefing text, deterministically, from the fetched day.

    ``now`` is a timezone-aware local datetime (the call time);
    ``events`` are the raw Google event dicts for today, in start
    order; ``report`` is the fetch report (scope_note / partial).
    Pure — no fetch, no clock read, so tests drive it directly.
    ``name`` (round-3 wizard expansion) is the declared user name
    from the first-run wizard: the header greets them by it when
    set, and reads the plain form when it is not. ``money_lines``
    (Stage 0 features batch 3, Group F) is the standing money
    alerts, as lines — the section appears only when there are
    lines, so a quiet morning shows no money section at all.
    The 14d sections (``email`` / ``files_due`` / ``browser_tabs``
    / ``catchup``) are dicts from the collectors below, or None
    to omit the section; a failed section renders its failure
    line, never a smooth empty day."""
    today = now.date()
    if now.hour < 12:
        greeting = "Good morning"
    elif now.hour < 18:
        greeting = "Good afternoon"
    else:
        greeting = "Good evening"
    if isinstance(name, str) and name.strip():
        greeting = f"{greeting}, {name.strip()}"
    header = (
        f"{greeting} — {_WEEKDAYS[now.weekday()]} {now.day} "
        f"{_MONTHS[now.month - 1]} {now.year}, {now:%H:%M}."
    )
    money_block = ""
    if money_lines:
        money_block = "\nMoney alerts:\n" + "\n".join(
            f"• {line}" for line in money_lines)
    sections = _render_sections(email=email, files_due=files_due,
                                browser_tabs=browser_tabs,
                                catchup=catchup)
    if not events:
        return (header + "\nNo events scheduled today."
                + money_block + sections + _calendar_trailer(report))
    lines = [header]
    lines.extend(_format_event(ev, today, False) for ev in events)
    # Free blocks + overlaps between timed events, in start
    # order, measured against the latest end so far — a nested
    # event inside a long one must not invent a free block
    # while the long event is still running. All-day events
    # are listed, not timed, so they take no part in the gap
    # math. An open-ended event (no end) ends the chain:
    # nothing after it can be placed against it.
    timed = [span for span in (_timed_span(ev) for ev in events)
             if span is not None]
    busy_until = None
    busy_title = ""
    busy_begin = None
    for begin, finish, title in timed:
        if busy_until is not None:
            if begin > busy_until:
                lines.append(
                    f"Free {busy_until:%H:%M}–{begin:%H:%M}.")
            elif begin < busy_until:
                lines.append(
                    f"Overlaps: '{title}' ({begin:%H:%M}) "
                    f"overlaps '{busy_title}' "
                    f"({busy_begin:%H:%M}–{busy_until:%H:%M}).")
        if finish is None:
            break
        if busy_until is None or finish > busy_until:
            busy_until = finish
            busy_title = title
            busy_begin = begin
    return "\n".join(lines) + money_block + sections + _calendar_trailer(report)


def get_morning_briefing(triage_fn=None, files_fn=None, tabs_fn=None,
                         catchup=None):
    """The tool handler: fetch today, render the briefing.

    Never raises and never claims an empty day on a failed fetch:
    a failed fetch returns the failure sentence verbatim (not
    connected / couldn't read), so the model reports the failure
    instead of improvising "your schedule is clear". The 14d
    sections ride the same rule: a failed mail / due / tabs
    fetch renders its failure line and the rest of the briefing
    stands. ``triage_fn`` / ``files_fn`` / ``tabs_fn`` are the
    injectable section collectors (tests pass fakes); ``catchup``
    is the pre-rendered missed-meetings line for a fired
    briefing, or None on an on-demand ask.
    """
    data = todays_schedule_data()
    now = datetime.datetime.now().astimezone()
    try:
        from .config import config as _config

        name = str(getattr(_config, "user_name", "") or "")
    except Exception:  # noqa: BLE001 — no name reads as unnamed
        name = ""
    # Stage 0 features batch 3 (Group F): the standing money
    # alerts ride the briefing — computed from last-known prices,
    # no fetch here, and a money-read failure carries one honest
    # line instead of failing the whole briefing.
    try:
        from .money_alerts import money_alert_lines_for_briefing

        money_lines = money_alert_lines_for_briefing(now)
    except Exception:  # noqa: BLE001 — the briefing must not fail on money
        money_lines = ["Money alerts couldn't be read just now."]
    if not data["ok"]:
        greeting = "Good morning" if now.hour < 12 else (
            "Good afternoon" if now.hour < 18 else "Good evening")
        if name:
            greeting = f"{greeting}, {name}"
        header = (
            f"{greeting} - {_WEEKDAYS[now.weekday()]} {now.day} "
            f"{_MONTHS[now.month - 1]} {now.year}, {now:%H:%M}.")
        money_block = ""
        if money_lines:
            money_block = "\nMoney alerts:\n" + "\n".join(
                f"- {line}" for line in money_lines)
        return (
            header + "\nCalendar: " + str(data["error"])
            + money_block
            + _render_sections(
                email=collect_email_section(triage_fn=triage_fn),
                files_due=collect_files_due_section(
                    now=now, reminders_fn=files_fn),
                browser_tabs=collect_browser_tabs_section(
                    tabs_fn=tabs_fn),
                catchup=catchup))
    return render_morning_briefing(
        now, data["events"], data["report"], name=name or None,
        money_lines=money_lines,
        email=collect_email_section(triage_fn=triage_fn),
        files_due=collect_files_due_section(now=now, reminders_fn=files_fn),
        browser_tabs=collect_browser_tabs_section(tabs_fn=tabs_fn),
        catchup=catchup)


# ===========================================================================
# Phase 14 (14d) — proactive daily briefing: the D-RET-1 surfaces,
# the spam ceiling, the claim-then-speak fire, meeting warnings.
#
# D-RET-1 (owner decision, 2026-12-05 17:32 IST): D1-A — Gmail +
# Calendar + files + browser (4 daily-job surfaces), Calendar
# first, Gmail second. The briefing covers meetings + email triage
# + files due + browser tabs. The surfaces are a constant here so
# a later owner change is one line, and the email section runs
# only while "gmail" is picked (the pre-decision gate: no surface
# picked meant no email section).
#
# The fire stays kind `digest` (morning_digest) on the existing
# run_job engine — the digest job is the scheduled fire; this
# module is the deterministic render + the fire-time gating
# (presence, claim, quiet hours, active-call suppression, spam
# ceiling) the GUI tick and the job both consult. No new job
# kind, no new scheduler, no new thread.
# ===========================================================================

# The owner's D-RET-1 pick (D1-A), in the plan's order.
DAILY_JOB_SURFACES = ("gmail", "calendar", "files", "browser")

# Q14-D2 default: warn this many minutes before a meeting.
MEETING_WARNING_LEAD_MINUTES = 10

# C-14d-2 spam ceiling, pinned in tests: at most one proactive
# speak per morning (the briefing) + one per meeting (the
# warning) + one daily nudge. Anything more is noise, and the
# engine must refuse to schedule it.
MAX_BRIEFING_SPEAKS_PER_DAY = 1
MAX_NUDGE_SPEAKS_PER_DAY = 1
MAX_WARNING_SPEAKS_PER_MEETING = 1

_WARNINGS_FILE_NAME = "meeting_warnings.json"
_ACTIVITY_FILE_NAME = "activity.log"
_BRIEFING_CLAIM_KEY = "presence/briefing_last_date"

import json as _json
import os as _os
import time as _time
from pathlib import Path as _Path


def daily_job_surfaces():
    """The picked daily-job surfaces (D-RET-1, D1-A)."""
    return tuple(DAILY_JOB_SURFACES)


def _data_dir():
    """The briefing store root: config.DATA_DIR on a frozen build
    (~/Library/Application Support/VYUK/data on macOS), the tree
    data/ dir in dev — never a tree-relative path on a frozen Mac."""
    try:
        from .profiles import effective_data_dir

        return _Path(effective_data_dir())
    except Exception:  # noqa: BLE001 — config import must not break the briefing
        return _Path(__file__).resolve().parent.parent / "data"


def _warnings_path(path=None):
    if path is not None:
        return _Path(path)
    return _data_dir() / _WARNINGS_FILE_NAME


def _activity_path(path=None):
    if path is not None:
        return _Path(path)
    return _data_dir() / _ACTIVITY_FILE_NAME


def _record_briefing_activity(event, outcome, detail="",
                              activity_path=None, now=None):
    """One activity-feed line for a proactive speak (or a
    withheld one): trigger + claim, so the owner can audit what
    spoke and why. Never raises — logging must never break a
    fire. The line shape is the nudge's own ("ISO | event |
    outcome — detail")."""
    try:
        log_path = _activity_path(activity_path)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        stamp = now or datetime.datetime.now()
        timestamp = stamp.replace(tzinfo=None).isoformat(
            timespec="seconds")
        line = "%s | %s | %s" % (timestamp, event, outcome)
        if detail:
            line += " — %s" % detail
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except Exception:  # noqa: BLE001 — logging never breaks a fire
        pass


def _parse_activity_line_briefing(line):
    """(date, event, outcome) for a well-formed activity line,
    else None — the scheduled_agents shape, re-read here so the
    ceiling never depends on that module's import."""
    try:
        stamp, event, outcome = line.strip().split(" | ", 2)
        day = datetime.datetime.fromisoformat(stamp).date()
    except (ValueError, AttributeError):
        return None
    return day, event.strip(), outcome.strip().split(" — ")[0].strip()


def count_proactive_speaks_today(now=None, activity_path=None):
    """Today's spoken proactive counts from the activity feed:
    {"briefing", "meeting_warning", "daily_nudge", "total"}.
    A missing log is zero, not an error; a malformed line is
    skipped. Only outcome "spoken" counts — a stored, quiet or
    failed fire is not a speak."""
    moment = now or datetime.datetime.now()
    today = moment.date() if isinstance(moment, datetime.datetime) \
        else moment
    counts = {"briefing": 0, "meeting_warning": 0, "daily_nudge": 0,
              "total": 0}
    try:
        lines = _activity_path(activity_path).read_text(
            encoding="utf-8", errors="replace").splitlines()
    except (FileNotFoundError, OSError):
        return counts
    for line in lines:
        parsed = _parse_activity_line_briefing(line)
        if parsed is None:
            continue
        day, event, outcome = parsed
        if day != today or outcome != "spoken":
            continue
        if event == "morning_briefing" and "@" in line:
            claim = line.rsplit("claim ", 1)[-1].strip().split()[0] \
                if "claim " in line else ""
            zone = claim.split("@", 1)[1] if "@" in claim else ""
            current = _briefing_zone_name(
                moment if isinstance(moment, datetime.datetime)
                else None)
            if zone and zone != current:
                continue
        key = {"morning_briefing": "briefing",
               "meeting_warning": "meeting_warning",
               "daily_nudge": "daily_nudge"}.get(event)
        if key is None:
            continue
        counts[key] += 1
        counts["total"] += 1
    return counts


def proactive_speak_allowed(kind, now=None, activity_path=None,
                            meeting_key=None, warnings_path=None):
    """The spam-ceiling check (C-14d-2): (allowed, reason).
    "briefing" — refused when a briefing already spoke today;
    "daily_nudge" — refused when a nudge already spoke today
    (the nudge's own claim is authoritative; this is the ceiling
    read); "meeting_warning" — refused when this meeting already
    got its one warning (the warned set is the record, the feed
    count is the cross-check). Anything else is refused: the
    ceiling only knows these three kinds."""
    counts = count_proactive_speaks_today(now=now,
                                          activity_path=activity_path)
    if kind == "briefing":
        if counts["briefing"] >= MAX_BRIEFING_SPEAKS_PER_DAY:
            return False, ("the morning briefing already spoke today "
                           "(spam ceiling: one per morning)")
        return True, ""
    if kind == "daily_nudge":
        if counts["daily_nudge"] >= MAX_NUDGE_SPEAKS_PER_DAY:
            return False, ("the daily nudge already spoke today "
                           "(spam ceiling: one per day)")
        return True, ""
    if kind == "meeting_warning":
        if not meeting_key:
            return False, "a meeting warning needs its meeting key"
        state = _load_warnings_state(warnings_path)
        warned_today = state.get("warned", {}).get(
            (now or datetime.datetime.now()).date().isoformat(), [])
        if meeting_key in warned_today:
            return False, ("already warned for this meeting "
                           "(spam ceiling: one per meeting)")
        return True, ""
    return False, "unknown proactive kind %r" % (kind,)


# ---------------------------------------------------------------------------
# Section collectors (each returns its section dict, or None when
# the surface is not picked; a failed read is {"ok": False,
# "error": ...}, never a raise and never an invented empty day).
# ---------------------------------------------------------------------------

def collect_email_section(triage_fn=None):
    """The briefing's email section from 14a's triage output
    (counts + needs-reply senders; never titles or bodies —
    the digest's counts-only rule applied to mail). Gated on
    "gmail" in the D-RET-1 pick: unpicked means no section."""
    if "gmail" not in daily_job_surfaces():
        return None
    if triage_fn is None:
        try:
            from .google_services_gmail import triage_inbox as _triage
            triage_fn = _triage
        except Exception as exc:  # noqa: BLE001 — no triage, no section
            return {"ok": False,
                    "error": "email triage unavailable (%s)" % exc}
    try:
        data = triage_fn()
    except Exception as exc:  # noqa: BLE001 — a dead triage is a failure
        return {"ok": False,
                "error": "couldn't read your mail just now (%s)" % exc}
    if not isinstance(data, dict) or not data.get("ok"):
        error = (data.get("error") if isinstance(data, dict)
                 else "couldn't read your mail just now.")
        return {"ok": False, "error": str(error)}
    return {"ok": True, "unread": int(data.get("unread") or 0),
            "needs_reply": list(data.get("needs_reply") or []),
            "fyi": len(data.get("fyi") or []),
            "snoozed": len(data.get("snoozed") or [])}


def collect_files_due_section(now=None, reminders_fn=None):
    """The briefing's files-due section. No file in the tree
    carries a due date (file_qa has no due concept), so the
    honest source is the scheduler's reminders due today — the
    user's own due items, read through the existing
    _collect_reminders path (the nudge's pinned source). The
    section is therefore named "Due today", not "Files due":
    it reports what it actually read. A failed read is a
    disclosed failure, never zero."""
    if "files" not in daily_job_surfaces():
        return None
    moment = now or datetime.datetime.now()
    today = moment.date() if isinstance(moment, datetime.datetime) \
        else moment
    try:
        if reminders_fn is None:
            from .scheduled_agents import _collect_reminders

            reminders, error = _collect_reminders()
        else:
            reminders, error = reminders_fn()
    except Exception as exc:  # noqa: BLE001 — a dead source is a failure
        return {"ok": False,
                "error": "couldn't read what's due just now (%s)" % exc}
    if error:
        return {"ok": False, "error": str(error)}
    due = []
    for item in reminders or []:
        if not isinstance(item, dict):
            continue
        fire_at = item.get("fire_at")
        try:
            when = (datetime.datetime.fromisoformat(fire_at)
                    if isinstance(fire_at, str) else fire_at)
        except ValueError:
            continue
        if isinstance(when, datetime.datetime) and when.date() == today:
            due.append({"label": str(item.get("message")
                                     or item.get("label") or "Untitled"),
                        "fire_at": str(fire_at)})
    due.sort(key=lambda d: d["fire_at"])
    return {"ok": True, "due": due}


def _parse_tabs_text(text):
    """(count, [titles]) for the list_tabs "N tab(s) open:"
    text, or (None, []) when the text is not that shape."""
    if not isinstance(text, str):
        return None, []
    lines = [ln.strip() for ln in text.strip().splitlines()
             if ln.strip()]
    if not lines or "tab(s) open" not in lines[0]:
        return None, []
    try:
        count = int(lines[0].split(" tab(s) open")[0].strip())
    except (ValueError, IndexError):
        return None, []
    titles = []
    for ln in lines[1:]:
        label = ln.split(": ", 1)[1] if ": " in ln else ln
        label = label.replace(" <- active", "").strip()
        if label:
            titles.append(label)
    return count, titles


def collect_browser_tabs_section(tabs_fn=None):
    """The briefing's browser-tabs section from the existing
    list_tabs seam (the user's real browser, via the extension /
    browser-automation path). Counts + up to five titles — the
    user's own open pages, like the briefing's event titles. Not
    connected (or any failure) is a disclosed failure, never an
    invented empty browser."""
    if "browser" not in daily_job_surfaces():
        return None
    if tabs_fn is None:
        try:
            from .desktop.browser_nav import _impl_list_tabs as _tabs
            tabs_fn = _tabs
        except Exception as exc:  # noqa: BLE001 — no seam, no section
            return {"ok": False,
                    "error": "browser tabs unavailable (%s)" % exc}
    try:
        text = tabs_fn()
    except Exception as exc:  # noqa: BLE001 — a dead seam is a failure
        return {"ok": False,
                "error": "couldn't read your browser tabs just now (%s)"
                         % exc}
    if not isinstance(text, str):
        return {"ok": False,
                "error": "browser tabs couldn't be read just now."}
    count, titles = _parse_tabs_text(text)
    if count is None:
        # The seam's own sentence (e.g. "browser not connected")
        # is the honest failure — carried verbatim, never
        # reworded into an empty browser.
        return {"ok": False, "error": text.strip()}
    return {"ok": True, "count": count, "tabs": titles}


# ---------------------------------------------------------------------------
# The claim (presence_briefing_last_date — the same QSettings key
# the GUI tick claims, so the two paths can never double-fire).
# ---------------------------------------------------------------------------

def _briefing_zone_name(moment=None) -> str:
    tz = getattr(moment, "tzinfo", None)
    if tz is not None:
        key = getattr(tz, "key", None)
        if key:
            return str(key)
        name = tz.tzname(moment) if moment is not None else None
        if name and name not in ("UTC",):
            try:
                from .daily_helpers import local_zoneinfo

                zone = local_zoneinfo()
                if getattr(zone, "key", None):
                    return str(zone.key)
            except Exception:
                pass
            return str(name)
    try:
        from .daily_helpers import local_zoneinfo

        zone = local_zoneinfo()
        return str(getattr(zone, "key", None) or zone)
    except Exception:
        return "local"


def _briefing_claim_value(today, moment=None) -> str:
    return "%s@%s" % (today.isoformat(), _briefing_zone_name(moment))


def briefing_claimed_today(today=None, settings=None, moment=None):
    """True when today's briefing was already claimed (spoken).
    A morning is a local date in a zone: crossing the date line
    westward repeats the calendar date, and that repeated date
    in the new zone is a new morning, not yesterday's claim.
    Legacy plain-date claims still count for that date in any
    zone. `settings` is the QSettings store (the GUI passes its
    own); None reads the default store — and a store that cannot
    be reached reads as unclaimed, never as claimed."""
    from .config_spec import qsettings_get

    day = today or datetime.date.today()
    try:
        last = qsettings_get(_BRIEFING_CLAIM_KEY, settings=settings)
    except Exception:
        return False
    last = str(last or "")
    if last == day.isoformat():
        return True
    return last == _briefing_claim_value(day, moment)


def claim_briefing_day(today=None, settings=None, moment=None):
    """Claim today for the briefing (claim-then-speak: the
    date-and-zone claim is written BEFORE the speak). Returns
    (ok, reason) — a write that cannot persist is a refusal to
    speak, never a silent double-fire."""
    from .config_spec import qsettings_set

    day = today or datetime.date.today()
    try:
        qsettings_set(_BRIEFING_CLAIM_KEY,
                      _briefing_claim_value(day, moment),
                      settings=settings)
    except Exception as exc:  # noqa: BLE001 — an unclaimed day is unspoken
        return False, "could not claim today for the briefing (%s)" % exc
    return True, ""


# ---------------------------------------------------------------------------
# Presence + active-call defaults (lazy imports — the idle probe
# and the Phone Link driver are Windows/heavy paths).
# ---------------------------------------------------------------------------

def _default_presence_fn():
    """True = someone is there (recent input), False = absent,
    None = unknown. Unknown is NOT presence: the briefing never
    speaks to a room it cannot prove occupied."""
    try:
        from .w7_wiring_presence import _idle_probe_signal
        return _idle_probe_signal()
    except Exception:  # noqa: BLE001 — a broken probe is "unknown"
        return None


def _default_on_call_fn():
    """True when a call is active on the paired phone (Q14-D7:
    suppress during an active call). Unknown / unreadable is
    False — a call that cannot be proven does not suppress, and
    the watcher path holds non-critical notices on its own _in_call
    read as well."""
    try:
        from .phone_link import read_phone_link_status
        status = read_phone_link_status()
    except Exception:  # noqa: BLE001 — an unreadable call state is no call
        return False
    if not isinstance(status, dict):
        return False
    return status.get("call_state") in ("in_call", "dialing", "ringing")


def _default_speak_fn(registry=None):
    """Speak through the funnel's speak_text, as the digest does
    (scheduled_agents._default_speak_fn) — one speak path for
    every proactive speak."""
    from .scheduled_agents import _default_speak_fn

    if registry is None:
        try:
            from .funnel.tools_registry import tools as _tools
            registry = _tools
        except Exception:  # noqa: BLE001 — no registry, no speak
            return None
    return _default_speak_fn(registry)


def _briefing_time(settings=None):
    """The configured briefing time ("HH:MM", default 07:30)."""
    from .config_spec import qsettings_get

    try:
        return str(qsettings_get("presence/briefing_time",
                                 settings=settings) or "07:30")
    except Exception:  # noqa: BLE001 — an unreadable time is the default
        return "07:30"


def _briefing_enabled(settings=None):
    """Whether the presence briefing is enabled at all."""
    from .config_spec import qsettings_get

    try:
        return bool(qsettings_get("presence/briefing_enabled",
                                  settings=settings))
    except Exception:  # noqa: BLE001 — an unreadable flag is disabled
        return False


def _store_briefing_record(text, spoken, now, kind="briefing"):
    """Store the fired briefing as a digest record (the
    load_last_digest path — the user asks for it and hears the
    stored text). Returns (ok, reason)."""
    from .scheduled_agents import _store_digest

    import uuid as _uuid

    record = {
        "id": _uuid.uuid4().hex,
        "at": now.isoformat(timespec="seconds"),
        "kind": kind,
        "text": text,
        "words": len(text.split()),
        "self_eval": None,
        "spoken": spoken,
        "items": {"briefing": True},
    }
    return _store_digest(record)


BRIEFING_CATCHUP_MINUTES = 180


def _parse_briefing_target(value):
    try:
        hour_s, minute_s = str(value).strip().split(":")[:2]
        hour, minute = int(hour_s), int(minute_s)
    except (ValueError, AttributeError):
        return 7, 30
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return 7, 30
    return hour, minute


def _briefing_activity_today(moment, activity_path=None):
    outcomes = []
    try:
        lines = _activity_path(activity_path).read_text(
            encoding="utf-8", errors="replace").splitlines()
    except (FileNotFoundError, OSError):
        return outcomes
    for line in lines:
        parsed = _parse_activity_line_briefing(line)
        if parsed is None:
            continue
        day, event, outcome = parsed
        if day == moment.date() and event == "morning_briefing":
            outcomes.append(outcome)
    return outcomes


def fire_morning_briefing(now=None, presence_fn=None, speak_fn=None,
                          briefing_fn=None, settings=None,
                          activity_path=None, quiet_store_path=None,
                          on_call_fn=None, warnings_path=None,
                          registry=None, briefing_time=None):
    """Fire one morning briefing, claim-then-speak (C-14d-1/2).

    The fire window opens at the configured minute and stays
    open for BRIEFING_CATCHUP_MINUTES: sleep, a late start, or
    a disconnected minute no longer silently loses the day —
    the briefing speaks late (late_minutes disclosed) as soon
    as the gates clear, still exactly once via the claim.
    Withheld attempts inside the window store + log only the
    first time that day, so the per-minute tick cannot spam
    the digest store while it retries. Past the window with
    no attempt recorded today, the briefing is stored once
    and recorded as missed — reported, never silently dropped
    and never spoken hours late as if it were morning.

    Order — cheap checks before expensive ones: enabled? →
    already heard (the claim)? → inside the fire window? →
    quiet hours? → presence? → active call? → spam ceiling? →
    CLAIM the day → render at fire time → speak → store + log.
    A fire that cannot speak STORES the briefing
    (load_last_digest) for the user to ask for and never speaks
    to an empty room, a quiet room, or a room on a call. Never
    raises; every outcome is a dict {"ok", "outcome", "reason",
    "elapsed_ms", ...} with outcome in disabled / not_time /
    missed / already_heard / quiet / no_presence / on_call /
    ceiling / claim_failed / spoken / speak_failed.
    ``briefing_fn`` builds the text (default
    get_morning_briefing, fed the missed-meetings catch-up);
    ``speak_fn`` speaks it (default the funnel speak_text)."""
    t0 = _time.monotonic()
    moment = now or datetime.datetime.now().astimezone()
    today = moment.date()
    today_s = _briefing_claim_value(today, moment)
    elapsed = lambda: int(round((_time.monotonic() - t0) * 1000))
    if not _briefing_enabled(settings=settings):
        return {"ok": False, "outcome": "disabled",
                "reason": "the presence briefing is not enabled",
                "elapsed_ms": elapsed()}
    hour, minute = _parse_briefing_target(
        briefing_time or _briefing_time(settings=settings))
    target = "%02d:%02d" % (hour, minute)
    target_dt = moment.replace(hour=hour, minute=minute,
                               second=0, microsecond=0)
    if briefing_claimed_today(today, settings=settings, moment=moment):
        stored = None
        try:
            from .scheduled_agents import load_last_digest
            stored = load_last_digest()
        except Exception:  # noqa: BLE001 — no stored text is no stored text
            stored = None
        return {"ok": False, "outcome": "already_heard",
                "reason": ("you've already heard today's briefing — "
                           "ask for it again and I'll read the stored "
                           "text"),
                "stored_text": (stored.get("text") if stored else None),
                "elapsed_ms": elapsed()}
    if moment < target_dt:
        return {"ok": False, "outcome": "not_time",
                "reason": "not the briefing time (%s)" % target,
                "elapsed_ms": elapsed()}
    late_minutes = int((moment - target_dt).total_seconds() // 60)
    build = briefing_fn or get_morning_briefing
    attempted_today = bool(
        _briefing_activity_today(moment, activity_path))
    if late_minutes > BRIEFING_CATCHUP_MINUTES:
        if attempted_today:
            return {"ok": False, "outcome": "not_time",
                    "reason": ("the briefing window (%s) has passed; "
                               "today's briefing was already stored "
                               "unspoken" % target),
                    "late_minutes": late_minutes,
                    "elapsed_ms": elapsed()}
        text = build()
        stored_ok, stored_reason = _store_briefing_record(
            text, {"ok": False,
                   "reason": "briefing time passed while away"},
            moment)
        _record_briefing_activity(
            "morning_briefing", "missed",
            "trigger %s, claim %s — window passed, stored unspoken"
            % (target, today_s),
            activity_path=activity_path, now=moment)
        return {"ok": False, "outcome": "missed",
                "reason": ("the briefing time (%s) passed before "
                           "VYUK could speak it — stored, ask for "
                           "it any time" % target),
                "text": text, "stored": stored_ok,
                "store_reason": stored_reason,
                "late_minutes": late_minutes,
                "elapsed_ms": elapsed()}
    try:
        from .w7_wiring_daily import notify_allowed
        allowed, gate_reason = notify_allowed(
            moment, store_path=quiet_store_path)
    except Exception as exc:  # noqa: BLE001 — a dead gate is a closed gate
        allowed, gate_reason = False, "quiet-hours gate unreadable (%s)" % exc
    catchup_box = {}

    def _catchup():
        if "value" not in catchup_box:
            catchup_box["value"] = take_missed_meetings(warnings_path, today=today)
        return catchup_box["value"]

    def _withheld(outcome, reason, activity_outcome, detail):
        if attempted_today:
            return {"ok": False, "outcome": outcome, "reason": reason,
                    "stored": False, "already_stored": True,
                    "late_minutes": late_minutes,
                    "elapsed_ms": elapsed()}
        peeked = peek_missed_meetings(warnings_path, today=today)
        text = build(catchup=peeked) if peeked else build()
        stored_ok, stored_reason = _store_briefing_record(
            text, {"ok": False, "reason": reason}, moment)
        _record_briefing_activity(
            "morning_briefing", activity_outcome,
            "trigger %s, claim %s — %s" % (target, today_s, detail),
            activity_path=activity_path, now=moment)
        return {"ok": False, "outcome": outcome, "reason": reason,
                "text": text, "stored": stored_ok,
                "store_reason": stored_reason,
                "late_minutes": late_minutes,
                "elapsed_ms": elapsed()}

    if not allowed:
        return _withheld("quiet", gate_reason, "quiet", gate_reason)
    present = (presence_fn or _default_presence_fn)()
    if present is not True:
        word = "unknown" if present is None else "absent"
        return _withheld(
            "no_presence",
            "presence not confirmed (%s) — briefing stored, not spoken"
            % word,
            "stored_unspoken", "presence %s" % word)
    if (on_call_fn or _default_on_call_fn)():
        return _withheld(
            "on_call",
            "on an active call — briefing stored, not spoken",
            "stored_unspoken", "active call")
    allowed_ceiling, ceiling_reason = proactive_speak_allowed(
        "briefing", now=moment, activity_path=activity_path)
    if not allowed_ceiling:
        return _withheld("ceiling", ceiling_reason,
                         "stored_unspoken", ceiling_reason)
    claimed, claim_reason = claim_briefing_day(today, settings=settings, moment=moment)
    if not claimed:
        return {"ok": False, "outcome": "claim_failed",
                "reason": claim_reason, "elapsed_ms": elapsed()}
    _cu = _catchup()
    text = build(catchup=_cu) if _cu else build()
    speak = speak_fn or _default_speak_fn(registry=registry)
    if speak is None:
        _record_briefing_activity(
            "morning_briefing", "failed",
            "trigger %s, claim %s — no speaker" % (target, today_s),
            activity_path=activity_path, now=moment)
        return {"ok": False, "outcome": "speak_failed",
                "reason": "no speaker available", "text": text,
                "late_minutes": late_minutes,
                "elapsed_ms": elapsed()}
    try:
        spoken = speak(text)
    except Exception as exc:  # noqa: BLE001 — a dead speaker is not spoken
        spoken = {"ok": False, "reason": "speak failed: %s" % exc}
    if not isinstance(spoken, dict) or not spoken.get("ok"):
        reason = (spoken.get("reason", "speak failed")
                  if isinstance(spoken, dict) else "speak failed")
        stored_ok, stored_reason = _store_briefing_record(
            text, {"ok": False, "reason": reason}, moment)
        _record_briefing_activity(
            "morning_briefing", "failed",
            "trigger %s, claim %s — %s" % (target, today_s, reason),
            activity_path=activity_path, now=moment)
        return {"ok": False, "outcome": "speak_failed", "reason": reason,
                "text": text, "stored": stored_ok,
                "store_reason": stored_reason,
                "late_minutes": late_minutes,
                "elapsed_ms": elapsed()}
    stored_ok, stored_reason = _store_briefing_record(
        text, {"ok": True, "reason": ""}, moment)
    detail = "trigger %s, claim %s" % (target, today_s)
    if late_minutes:
        detail += " — spoken %d minutes late" % late_minutes
    _record_briefing_activity(
        "morning_briefing", "spoken", detail,
        activity_path=activity_path, now=moment)
    return {"ok": True, "outcome": "spoken", "text": text,
            "stored": stored_ok, "store_reason": stored_reason,
            "late_minutes": late_minutes,
            "elapsed_ms": elapsed()}


# ---------------------------------------------------------------------------
# Meeting warnings (C-14d-1 layer 2): one spoken warning per
# meeting, MEETING_WARNING_LEAD_MINUTES before it starts, only
# when presence confirms someone is there; no duplicates; a
# meeting that started while the owner was away gets one
# catch-up line in the next briefing, never a pile of stale
# warnings. The warnings run on the existing per-minute GUI tick
# (the same beat as _check_calendar_heads_up) — a steps-kind job
# would need a new funnel tool (a census change) and a digest
# input cannot fire at meeting time, so the tick is the cheaper
# path; the ceiling and the warned set are enforced here.
# ---------------------------------------------------------------------------

def _load_warnings_state(path=None):
    """{"warned": {date: [keys]}, "missed": [{key, title, start,
    date}]} — a missing or corrupt store is empty, never an
    error."""
    target = _warnings_path(path)
    try:
        raw = _json.loads(target.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — a broken store is an empty store
        return {"warned": {}, "missed": []}
    if not isinstance(raw, dict):
        return {"warned": {}, "missed": []}
    warned = raw.get("warned") if isinstance(raw.get("warned"), dict) \
        else {}
    missed = raw.get("missed") if isinstance(raw.get("missed"), list) \
        else []
    return {"warned": {str(k): [str(x) for x in v if isinstance(x, str)]
                       for k, v in warned.items()
                       if isinstance(v, list)},
            "missed": [m for m in missed if isinstance(m, dict)]}


def _save_warnings_state(state, path=None):
    """Atomic whole-store write (mkstemp + os.replace). Returns
    True only when the bytes landed; a failed write is reported,
    never swallowed — a warning that cannot record itself must
    not claim to have warned."""
    target = _warnings_path(path)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        import tempfile as _tempfile

        fd, tmp_name = _tempfile.mkstemp(prefix=target.name + ".",
                                         dir=str(target.parent))
        try:
            with _os.fdopen(fd, "w", encoding="utf-8") as fh:
                _json.dump(state, fh, indent=1, sort_keys=True)
            _os.replace(tmp_name, target)
        except Exception:
            try:
                _os.unlink(tmp_name)
            except OSError:
                pass
            raise
    except OSError as exc:
        return False
    return True


def _warning_event_key(event, start):
    """The once-only key for a meeting: its id when it has one,
    else title + start (two meetings with the same title and
    start are the same warning)."""
    event_id = str(event.get("id") or "").strip()
    if event_id:
        return "id:%s" % event_id
    title = str(event.get("summary") or event.get("title") or "").strip()
    return "title:%s|%s" % (title, start.isoformat())


def _event_start_dt(event, now):
    """The (start datetime, title) of a timed event, or None for
    all-day / unparseable events. Naive starts read as the
    caller's local time."""
    try:
        from .google_services_calendar import _event_start
        parsed = _event_start(event)
    except Exception:  # noqa: BLE001 — an unreadable event is no warning
        return None
    if parsed is None or parsed[0] != "timed":
        return None
    _kind, begin, _finish = parsed
    if not isinstance(begin, datetime.datetime):
        return None
    if begin.tzinfo is None and now.tzinfo is not None:
        begin = begin.replace(tzinfo=now.tzinfo)
    title = " ".join(str(event.get("summary") or event.get("title")
                         or "(untitled event)").split())
    if len(title) > 120:
        title = title[:117].rstrip() + "..."
    return begin, title or "(untitled event)"


def _fresh_missed(missed, today=None):
    day = today or datetime.date.today()
    fresh = []
    for entry in missed or []:
        if not isinstance(entry, dict):
            continue
        try:
            when = datetime.date.fromisoformat(str(entry.get("date")))
        except ValueError:
            continue
        if day - datetime.timedelta(days=1) <= when <= day:
            fresh.append(entry)
    return fresh


def _missed_line(missed):
    first = missed[0]
    if len(missed) == 1:
        return "'%s' started at %s." % (
            first.get("title") or "(untitled event)",
            str(first.get("start") or "")[:5])
    return ("%d meetings started — '%s' at %s and %d more."
            % (len(missed), first.get("title") or "(untitled event)",
               str(first.get("start") or "")[:5], len(missed) - 1))


def peek_missed_meetings(path=None, today=None):
    """The missed-meetings catch-up line without consuming it —
    a withheld briefing renders it into the stored text while
    the line stays owed to the next spoken briefing. Stale
    entries (older than yesterday) never render."""
    state = _load_warnings_state(path)
    missed = _fresh_missed(state.get("missed"), today)
    if not missed:
        return None
    return _missed_line(missed)


def take_missed_meetings(path=None, today=None):
    """Consume the missed-meetings catch-up: one line for the
    next briefing, or None when nothing was missed. Several
    missed meetings collapse to one line — never a pile. The
    store is cleared and the clear must land before the line
    is handed out, so a failed write keeps the line owed
    instead of naming it twice; entries older than yesterday
    are dropped unreported rather than surfacing as stale
    news."""
    state = _load_warnings_state(path)
    missed = _fresh_missed(state.get("missed"), today)
    if state.get("missed"):
        state["missed"] = []
        if not _save_warnings_state(state, path):
            return None
    if not missed:
        return None
    return _missed_line(missed)


def check_meeting_warnings(now=None, lead_minutes=None,
                           presence_fn=None, speak_fn=None,
                           calendar_fn=None, state_path=None,
                           activity_path=None, registry=None,
                           quiet_store_path=None):
    """One warning pass: for each of today's timed meetings,
    warn once when it is within `lead_minutes` of starting and
    presence confirms someone is there; record as missed (once)
    any meeting that started unwarned. Quiet hours hold the
    warning unmarked — it still fires when quiet ends inside
    the lead window, and becomes the missed catch-up if the
    meeting starts first; proactive speech never breaks quiet
    hours. The warned claim is recorded and saved BEFORE
    speaking (claim-then-speak, like the briefing) and rolled
    back when the speak reports failure, so a crash cannot
    duplicate a warning. Returns {"ok", "warned", "missed",
    "skipped_no_presence", "skipped_quiet", "elapsed_ms"} —
    "warned" is the spoken texts, "missed" the titles newly
    recorded. Never raises; a failed calendar read is
    reported, never an empty day."""
    t0 = _time.monotonic()
    moment = now or datetime.datetime.now().astimezone()
    lead = MEETING_WARNING_LEAD_MINUTES
    if lead_minutes is not None:
        try:
            if isinstance(lead_minutes, bool):
                raise ValueError("bool lead")
            lead_value = float(lead_minutes)
            if lead_value != lead_value or lead_value in (
                    float("inf"), float("-inf")) \
                    or lead_value != int(lead_value) \
                    or not 1 <= lead_value <= 1440:
                raise ValueError("lead out of range")
            lead = int(lead_value)
        except Exception:  # noqa: BLE001
            lead = MEETING_WARNING_LEAD_MINUTES
    elapsed = lambda: int(round((_time.monotonic() - t0) * 1000))
    if calendar_fn is None:
        def _default_calendar():
            from .google_services_calendar import todays_schedule_data
            data = todays_schedule_data()
            if not data.get("ok"):
                raise RuntimeError(data.get("error", "calendar unreadable"))
            return data["events"]
        calendar_fn = _default_calendar
    try:
        events = calendar_fn()
    except Exception as exc:  # noqa: BLE001 — a failed read is disclosed
        return {"ok": False, "warned": [], "missed": [],
                "skipped_no_presence": 0, "skipped_quiet": 0,
                "reason": "couldn't read your calendar just now (%s)" % exc,
                "elapsed_ms": elapsed()}
    if not isinstance(events, list):
        return {"ok": False, "warned": [], "missed": [],
                "skipped_no_presence": 0, "skipped_quiet": 0,
                "reason": "calendar returned an unexpected result",
                "elapsed_ms": elapsed()}
    state = _load_warnings_state(state_path)
    today = moment.date()
    today_s = today.isoformat()
    warned_map = state.setdefault("warned", {})
    changed = False
    for day_s in list(warned_map):
        try:
            day = datetime.date.fromisoformat(day_s)
        except ValueError:
            del warned_map[day_s]
            changed = True
            continue
        if day < today - datetime.timedelta(days=2):
            del warned_map[day_s]
            changed = True
    fresh = _fresh_missed(state.get("missed"), today)
    if len(fresh) != len(state.get("missed") or []):
        changed = True
    state["missed"] = fresh
    warned_today = warned_map.setdefault(today_s, [])
    missed_keys = {str(m.get("key")) for m in state.get("missed") or []}
    warned, missed, skipped, skipped_quiet = [], [], 0, 0
    present = None
    quiet_allowed = None
    speak = speak_fn
    for event in events:
        if not isinstance(event, dict):
            continue
        parsed = _event_start_dt(event, moment)
        if parsed is None:
            continue
        start, title = parsed
        key = _warning_event_key(event, start)
        minutes = (start - moment).total_seconds() / 60.0
        if minutes > lead or minutes <= 0:
            if minutes <= 0 and key not in warned_today \
                    and key not in missed_keys:
                state.setdefault("missed", []).append({
                    "key": key, "title": title,
                    "start": start.strftime("%H:%M"), "date": today_s})
                missed.append(title)
                missed_keys.add(key)
                changed = True
            continue
        if key in warned_today:
            continue
        if quiet_allowed is None:
            try:
                from .w7_wiring_daily import notify_allowed
                quiet_allowed, _gate_reason = notify_allowed(
                    moment, store_path=quiet_store_path)
            except Exception:  # noqa: BLE001 — a dead gate is a closed gate
                quiet_allowed = False
        if not quiet_allowed:
            skipped_quiet += 1
            continue
        allowed, _reason = proactive_speak_allowed(
            "meeting_warning", now=moment, activity_path=activity_path,
            meeting_key=key, warnings_path=state_path)
        if not allowed:
            continue
        if present is None:
            present = (presence_fn or _default_presence_fn)()
        if present is not True:
            skipped += 1
            continue
        whole = int(round(minutes))
        if whole < 1:
            text = ("Starting in under a minute: %s at %s."
                    % (title, start.strftime("%H:%M")))
        else:
            text = ("In %d minute%s: %s at %s."
                    % (whole, "" if whole == 1 else "s",
                       title, start.strftime("%H:%M")))
        if speak is None:
            speak = _default_speak_fn(registry=registry)
        if speak is None:
            skipped += 1
            continue
        warned_today.append(key)
        if not _save_warnings_state(state, state_path):
            warned_today.remove(key)
            skipped += 1
            continue
        try:
            spoken = speak(text)
        except Exception as exc:  # noqa: BLE001 — a dead speaker is not spoken
            spoken = {"ok": False, "reason": "speak failed: %s" % exc}
        if not isinstance(spoken, dict) or not spoken.get("ok"):
            warned_today.remove(key)
            _save_warnings_state(state, state_path)
            skipped += 1
            continue
        warned.append(text)
        _record_briefing_activity(
            "meeting_warning", "spoken",
            "trigger %s at %s, claim %s" % (title, start.strftime("%H:%M"), key),
            activity_path=activity_path, now=moment)
    if changed:
        _save_warnings_state(state, state_path)
    return {"ok": True, "warned": warned, "missed": missed,
            "skipped_no_presence": skipped,
            "skipped_quiet": skipped_quiet,
            "elapsed_ms": elapsed()}
