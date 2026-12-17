"""Part of the core/google_services.py split (B25-style):
google_services_sync. The sync_updates tool (GAPS-7) — "what's new
in my mail and calendar since the last check", one incremental pass
over both connectors through the shared sync engine.

Before GAPS-7 there was no sync at all: each listing was one page
capped at 25 with no retry and no memory. This tool is the
engine's user-facing surface: it pages until exhausted, retries
transient failures, and remembers a watermark per source, so a
re-sync fetches only what's new:

- mail: Gmail `is:unread after:<since_date>` — since_date is the
  last sync's date minus one day of overlap (a message dated
  yesterday that arrives today is still caught), and message ids
  already reported are dropped from the re-fetch;
- calendar: events.list with updatedMin=<last_sync> over the
  upcoming 14 days — an event counts as new when its id is unseen
  or its `updated` stamp moved since the last sync.

The watermark advances ONLY on a complete sync AND a verified
state save (SyncState.put re-reads the file — the A1-store
pattern). A partial sync reports what did land, says the watermark
did not advance, and retries the same window next time — a partial
set is never silently presented as whole, and never moves the
watermark past items it did not fetch. A missing or corrupt state
file reads as empty: the next sync re-fetches everything and says
so (first sync), it never blocks the sync.

Free by design (app-state): it reads Google and writes only its
own watermark file under data/. It never sends, deletes or creates
anything outside VYUK.
"""

import datetime

from . import injection
from .connector_sync import (SyncState, describe_partial)
from .google_services_helpers import _short
from .google_services_calendar import (
    _describe_raw_event, _fetch_events_paged, _format_event,
    _occurrence_key)
from .google_services_gmail import _list_messages, _render_message
from .google_services_services import (
    _mail_read_service_or_failure, _service_or_failure)

_GMAIL_KEY = "gmail_unread"
_CALENDAR_KEY = "calendar_upcoming"
_CALENDAR_WINDOW_DAYS = 14


def _display_since(iso: str) -> str:
    """A stored last-sync timestamp as "12 Nov 14:20" in local time,
    or "" when there is none / it won't parse."""
    if not iso:
        return ""
    try:
        when = datetime.datetime.fromisoformat(
            iso.replace("Z", "+00:00"))
    except Exception:
        return ""
    if when.tzinfo is None:
        when = when.replace(tzinfo=datetime.timezone.utc)
    return when.astimezone().strftime("%d %b %H:%M")


def _coerce_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("true", "yes", "1")
    return bool(value)


def _valid_since_date(value) -> str:
    text = str(value or "").strip()
    try:
        datetime.datetime.strptime(text, "%Y/%m/%d")
    except Exception:
        return ""
    return text


def _valid_last_sync(value) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except Exception:  # noqa: BLE001
        return ""
    return text


def _sync_gmail(svc, state: SyncState, full: bool) -> str:
    """One incremental Gmail pass. Returns the mail section."""
    if full:
        state.reset(_GMAIL_KEY)
    saved = state.get(_GMAIL_KEY)
    since_date = _valid_since_date(saved.get("since_date"))
    raw_seen = saved.get("seen_ids")
    seen_ids = {str(item) for item in raw_seen} \
        if isinstance(raw_seen, list) else set()
    since_display = _display_since(
        _valid_last_sync(saved.get("last_sync")))
    query = "is:unread"
    if since_date:
        query += " after:%s" % since_date
    listing = _list_messages(svc, query, None)
    stubs = listing.get("messages") or []
    today = datetime.datetime.now().astimezone().date()
    new = [s for s in stubs if (s.get("id") or "") not in seen_ids]
    body_lines: list[str] = []
    failed = 0
    failed_ids: set[str] = set()
    for stub in new:
        rendered = _render_message(svc, stub, today)
        if rendered:
            body_lines.extend(rendered)
        else:
            failed += 1
            failed_ids.add(str(stub.get("id") or ""))
    if since_display:
        head = f"New mail since {since_display}: "
    else:
        head = "New mail (first sync): "
    if not listing.get("complete", True):
        # Partial: report what did land, do NOT advance the
        # watermark — the next sync retries the same window.
        lines = [head + f"{len(new)} new"
                 f"{describe_partial(listing)}."]
        if body_lines:
            lines.append(injection.wrap_untrusted(
                "email", "\n".join(body_lines)))
        lines.append("(The sync was incomplete, so the watermark did "
                     "not advance — the next sync retries the same "
                     "window.)")
        return "\n".join(lines)
    # Complete: advance the watermark — one day of overlap, so a
    # message dated yesterday that arrives today is still caught,
    # and the seen ids drop it from the re-fetch. B5: a message
    # that failed to render is NOT added to seen_ids — the old
    # code stored every listed id, so a failed render was
    # forgotten forever and never reported again.
    now_iso = datetime.datetime.now(
        datetime.timezone.utc).isoformat()
    if failed:
        keep_since = since_date
        keep_last = _valid_last_sync(saved.get("last_sync"))
        ids = sorted(seen_ids | {
            (s.get("id") or "") for s in stubs
            if (s.get("id") or "") not in failed_ids})
    else:
        keep_since = (today - datetime.timedelta(days=1)).strftime(
            "%Y/%m/%d")
        keep_last = now_iso
        ids = [(s.get("id") or "") for s in stubs
               if (s.get("id") or "") not in failed_ids]
    ok, err = state.put(_GMAIL_KEY, {
        "last_sync": keep_last,
        "since_date": keep_since,
        "seen_ids": ids,
    })
    lines = [head + f"{len(new)} new."]
    if body_lines:
        lines.append(injection.wrap_untrusted(
            "email", "\n".join(body_lines)))
    if failed:
        lines.append(
            f"({failed} new message{'s' if failed != 1 else ''} "
            "couldn't be loaded - the mail watermark did not "
            "advance past them, so the next sync retries them.)")
    if not new and not failed:
        lines = [head.rstrip(": ") + " — nothing new."]
        lines[0] = lines[0].replace(
            "New mail since", "No new mail since").replace(
            "New mail (first sync)", "No new mail")
    if not ok:
        lines.append(
            f"(Couldn't save the sync state ({err}) — the next sync "
            "may repeat these.)")
    return "\n".join(lines)


def _event_identity(event: dict) -> str:
    uid = str(event.get("iCalUID") or "")
    if uid:
        kind, value = _occurrence_key(event)
        return "uid:%s|%s:%s" % (uid, kind, value)
    return "id:%s" % str(event.get("id") or "")


def _known_entry(known: dict, event: dict):
    entry = known.get(_event_identity(event))
    if entry is None:
        entry = known.get(str(event.get("id") or ""))
    if isinstance(entry, dict):
        return entry
    if isinstance(entry, str):
        return {"updated": entry}
    return None


def _sync_calendar(svc, state: SyncState, full: bool) -> str:
    """One incremental Calendar pass. Returns the calendar section."""
    if full:
        state.reset(_CALENDAR_KEY)
    saved = state.get(_CALENDAR_KEY)
    last_sync = _valid_last_sync(saved.get("last_sync"))
    known = saved.get("known") or {}
    if not isinstance(known, dict):
        known = {}
    since_display = _display_since(last_sync)
    now = datetime.datetime.now().astimezone()
    window_start = now.replace(hour=0, minute=0, second=0,
                               microsecond=0)
    end = now + datetime.timedelta(days=_CALENDAR_WINDOW_DAYS)
    now_iso = datetime.datetime.now(
        datetime.timezone.utc).isoformat()
    items, report = _fetch_events_paged(
        svc, window_start, end, updated_min=last_sync or None,
        show_deleted=True)
    try:
        from . import record_family as _rf

        if not _rf.tool_egress_covers(
                "google-calendar", "calendar-request"):
            _rf.record_egress_quiet(
                "google-calendar", "calendar-request",
                purpose="to sync your calendar"
                + ("" if report.get("complete", True)
                   else "; only part of it loaded"))
    except Exception:
        pass
    today = now.date()
    new = []
    changed = []
    cancelled = []
    for ev in items:
        if not isinstance(ev, dict) or not ev.get("id"):
            continue
        updated = str(ev.get("updated") or "")
        entry = _known_entry(known, ev)
        if entry is not None and str(
                entry.get("updated") or "") == updated:
            continue
        if str(ev.get("status") or "").strip().lower() == "cancelled":
            cancelled.append(ev)
        elif entry is not None:
            changed.append((entry, ev))
        else:
            new.append(ev)
    if since_display:
        head = f"New calendar events since {since_display}: "
    else:
        head = "New calendar events (first sync): "
    cancelled_lines = [
        f"• Cancelled — {_describe_raw_event(ev)}" for ev in cancelled]
    changed_lines = []
    for entry, ev in changed:
        old_label = str(entry.get("label") or "")
        new_label = _describe_raw_event(ev)
        if old_label and old_label != new_label:
            changed_lines.append(
                f"• Changed — {old_label} -> {new_label}")
        else:
            changed_lines.append(f"• Changed — {new_label}")
    summary_parts = []
    if new:
        summary_parts.append(f"{len(new)} new")
    if changed:
        summary_parts.append(f"{len(changed)} changed")
    if cancelled:
        summary_parts.append(f"{len(cancelled)} cancelled")
    if not report.get("complete", True):
        lines = [head + (", ".join(summary_parts) or "0 new")
                 + f"{report.get('partial') or ''}."]
        if new:
            lines.append(injection.wrap_untrusted(
                "calendar",
                "\n".join(_format_event(ev, today, True)
                          for ev in new)))
        if changed_lines:
            lines.append(injection.wrap_untrusted(
                "calendar", "\n".join(changed_lines)))
        if cancelled_lines:
            lines.append("\n".join(cancelled_lines))
        lines.append("(The sync was incomplete, so the watermark did "
                     "not advance — the next sync retries the same "
                     "window.)")
        return "\n".join(lines)
    known_new = {}
    for key, entry in known.items():
        if isinstance(entry, dict):
            known_new[str(key)] = entry
        elif isinstance(entry, str):
            known_new[str(key)] = {"updated": entry}
    for ev in items:
        if isinstance(ev, dict) and ev.get("id"):
            known_new[_event_identity(ev)] = {
                "updated": str(ev.get("updated") or ""),
                "label": _describe_raw_event(ev),
                "id": str(ev.get("id") or ""),
            }
            known_new.pop(str(ev.get("id") or ""), None)
    if len(known_new) > 2000:
        ranked = sorted(
            known_new.items(),
            key=lambda pair: str(
                pair[1].get("updated") or "")
            if isinstance(pair[1], dict) else "")
        known_new = dict(ranked[-2000:])
    ok, err = state.put(_CALENDAR_KEY, {
        "last_sync": now_iso,
        "known": known_new,
    })
    if not summary_parts:
        line = head.rstrip(": ") + " — nothing new."
        line = line.replace("New calendar events since",
                            "No new calendar events since").replace(
            "New calendar events (first sync)",
            "No new calendar events")
        lines = [line]
    else:
        lines = [head + ", ".join(summary_parts) + "."]
        if new:
            lines.append(injection.wrap_untrusted(
                "calendar",
                "\n".join(_format_event(ev, today, True) for ev in new)))
        if changed_lines:
            lines.append(injection.wrap_untrusted(
                "calendar", "\n".join(changed_lines)))
        if cancelled_lines:
            lines.append("\n".join(cancelled_lines))
    if not ok:
        lines.append(
            f"(Couldn't save the sync state ({err}) — the next sync "
            "may repeat these.)")
    return "\n".join(lines)


def sync_updates(sources: str = "both", full: bool = False) -> str:
    """What's new in the user's mail and calendar since the last
    sync (GAPS-7) — one incremental pass over both connectors
    through the shared sync engine: pages until exhausted, retries
    transient failures, and remembers a watermark per source so a
    re-sync fetches only what's new. ``sources`` is 'mail',
    'calendar' or 'both' (default 'both'); ``full`` re-syncs
    everything (the watermarks reset first) and reports it all as
    new. A source that isn't connected reports its own failure
    sentence and the other source still syncs."""
    sources = (sources or "both").strip().lower()
    if sources not in ("mail", "calendar", "both"):
        return ("Sync which — 'mail', 'calendar', or 'both'? "
                f"'{sources}' isn't one of those.")
    full = _coerce_bool(full)
    state = SyncState()
    from .google_services_token import (
        account_fingerprint, clear_account_local_state)

    fingerprint = account_fingerprint()
    stamped = str(state.get("_account").get("fingerprint") or "")
    if fingerprint and stamped and stamped != fingerprint:
        state.reset(_GMAIL_KEY)
        state.reset(_CALENDAR_KEY)
        clear_account_local_state()
        state = SyncState()
    if fingerprint:
        state.put("_account", {"fingerprint": fingerprint})
    sections: list[str] = []
    if sources in ("mail", "both"):
        # B1: the mail leg goes through the read gate — a default
        # sign-in has no gmail.readonly, so sync reports the
        # Advanced BYOK sentence for mail instead of attempting
        # reads that can only 403.
        svc, failure = _mail_read_service_or_failure("your mail")
        if svc is None:
            sections.append("Mail: " + failure)
        else:
            try:
                sections.append(_sync_gmail(svc, state, full))
            except Exception as exc:
                sections.append(
                    "Mail: Couldn't sync your mail just now "
                    f"({_short(exc)}). The mail watermark did "
                    "not advance, so the next sync retries the "
                    "same window.")
    if sources in ("calendar", "both"):
        svc, failure = _service_or_failure("calendar", "your calendar")
        if svc is None:
            sections.append("Calendar: " + failure)
        else:
            try:
                sections.append(_sync_calendar(svc, state, full))
            except Exception as exc:
                sections.append(
                    "Calendar: Couldn't sync your calendar just "
                    f"now ({_short(exc)}). The calendar "
                    "watermark did not advance, so the next "
                    "sync retries the same window.")
    if fingerprint and account_fingerprint() != fingerprint:
        clear_account_local_state()
        return ("The Google account changed while syncing, so "
                "that sync was discarded - sync again to see "
                "the new account's mail and calendar.")
    return "\n".join(sections)
