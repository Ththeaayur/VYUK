"""Part of the core/google_services.py split (B25): google_services_calendar. Move only — see core/google_services.py for the facade."""

import datetime
import os
import re
import time as _time
from .google_services_helpers import CALENDAR_EVENTS_SCOPE, _MONTHS, _WEEKDAYS, _google_api_failure, _short  # INTENTIONAL (B25): shared names
from .google_services_services import _calendar_service_or_none, _is_scope_error, _scope_missing_message, _service_or_failure, _write_service_or_failure  # INTENTIONAL (B25): service family
from . import injection  # INTENTIONAL (B25): module-level injection, as in the old module
from .connector_sync import (  # GAPS-7: the shared sync engine
    DEFAULT_PAGE_SIZE, MAX_LIST_ITEMS, describe_partial, paginate)

_LOCAL_TZ_CACHE = {"key": None, "zone": None, "at": 0.0}


def _local_tz():
    try:
        link = os.readlink("/etc/localtime")
    except OSError:
        link = ""
    key = (os.environ.get("TZ", ""), link)
    now = _time.monotonic()
    if (_LOCAL_TZ_CACHE["key"] == key
            and _LOCAL_TZ_CACHE["zone"] is not None
            and now - _LOCAL_TZ_CACHE["at"] < 60):
        return _LOCAL_TZ_CACHE["zone"]
    from .daily_helpers import local_zoneinfo

    zone = local_zoneinfo()
    _LOCAL_TZ_CACHE.update(key=key, zone=zone, at=now)
    return zone


def _parse_event_dt(value: str, tz_name: str = ""):
    if not isinstance(value, str):
        return None
    try:
        when = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except Exception:
        return None
    if when.tzinfo is None:
        zone = None
        if tz_name:
            try:
                from zoneinfo import ZoneInfo

                zone = ZoneInfo(str(tz_name).strip())
            except Exception:  # noqa: BLE001
                zone = None
        when = when.replace(tzinfo=zone or _local_tz())
    try:
        return when.astimezone(_local_tz())
    except Exception:
        return None


def _event_start(event: dict):
    """Returns ("allday", date, end_date_exclusive|None) or
    ("timed", start_dt, end_dt|None), or None when the event
    carries nothing parseable. A floating dateTime (no offset)
    is read in the event's own timeZone when Google carries
    one — reading it as local time moved a 09:00 New York call
    to 09:00 wherever the user happens to be (round 11)."""
    if not isinstance(event, dict):
        return None
    start = event.get("start") if isinstance(event.get("start"), dict) else {}
    end = event.get("end") if isinstance(event.get("end"), dict) else {}
    if isinstance(start.get("date"), str) and start.get("date"):
        try:
            day = datetime.date.fromisoformat(start["date"])
        except Exception:  # noqa: BLE001
            day = None
        if day is None:
            pass
        else:
            end_day = None
            if isinstance(end.get("date"), str) and end.get("date"):
                try:
                    end_day = datetime.date.fromisoformat(end["date"])
                except Exception:  # noqa: BLE001
                    end_day = None
            if end_day is not None and end_day <= day:
                end_day = (day + datetime.timedelta(days=1)
                           if day < datetime.date.max else None)
            return ("allday", day, end_day)
    if isinstance(start.get("dateTime"), str) \
            and _is_date_only(start["dateTime"]):
        day = datetime.date.fromisoformat(start["dateTime"].strip())
        end_day = None
        raw_end = end.get("dateTime") or end.get("date")
        if isinstance(raw_end, str) and _is_date_only(raw_end):
            end_day = datetime.date.fromisoformat(raw_end.strip())
        if end_day is None or end_day <= day:
            end_day = (day + datetime.timedelta(days=1)
                       if day < datetime.date.max else None)
        return ("allday", day, end_day)
    if start.get("dateTime"):
        begin = _parse_event_dt(start["dateTime"],
                                start.get("timeZone") or "")
        if begin is None:
            return None
        finish = (_parse_event_dt(end["dateTime"],
                                  end.get("timeZone")
                                  or start.get("timeZone") or "")
                  if end.get("dateTime") else None)
        if finish is None and _is_date_only(end.get("date")):
            end_day = datetime.date.fromisoformat(
                str(end["date"]).strip())
            finish = datetime.datetime(
                end_day.year, end_day.month, end_day.day,
                tzinfo=_local_tz())
        return ("timed", begin, finish)
    return None


def _event_type(event: dict) -> str:
    if not isinstance(event, dict):
        return ""
    return str(event.get("eventType") or "").strip().lower()


def _shows_free(event: dict) -> bool:
    if not isinstance(event, dict):
        return False
    if str(event.get("transparency") or "").strip().lower() \
            == "transparent":
        return True
    return _event_type(event) in ("workinglocation", "birthday")


_HIDDEN_TEXT = re.compile(
    "[\u200b\u200e\u200f\u202a-\u202e\u2066-\u2069\ufeff"
    "\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")


def _has_hidden_text(value) -> bool:
    return bool(_HIDDEN_TEXT.search(str(value or "")))


def _clean_line(value, cap=200) -> str:
    text = " ".join(_HIDDEN_TEXT.sub("", str(value or "")).split())
    if len(text) > cap:
        text = text[:cap - 3].rstrip() + "..."
    return text


def _flag_true(value) -> bool:
    if value is True:
        return True
    if isinstance(value, str):
        return value.strip().lower() in ("true", "yes", "1")
    return isinstance(value, int) and not isinstance(value, bool) \
        and value == 1


def _flag_false(value) -> bool:
    if value is False:
        return True
    if isinstance(value, str):
        return value.strip().lower() in ("false", "no", "0", "off")
    return isinstance(value, int) and not isinstance(value, bool) \
        and value == 0


def _self_response(event: dict) -> str:
    attendees = event.get("attendees") if isinstance(event, dict) else None
    if not isinstance(attendees, (list, tuple)):
        return ""
    for attendee in attendees:
        if isinstance(attendee, dict) and _flag_true(attendee.get("self")):
            return str(attendee.get("responseStatus") or "").strip().lower()
    return ""


def _response_note(event: dict) -> str:
    status = _self_response(event)
    if status == "tentative":
        return " (you replied maybe)"
    if status == "needsaction":
        return " (you have not replied to this invite)"
    return ""


def _wall_issue_in_zone(naive, zone) -> str:
    first = naive.replace(tzinfo=zone, fold=0)
    second = naive.replace(tzinfo=zone, fold=1)
    back = first.astimezone(datetime.timezone.utc).astimezone(
        zone).replace(tzinfo=None)
    if back != naive:
        return "gap"
    if first.utcoffset() != second.utcoffset():
        return "ambiguous"
    return ""


def _tz_note(event: dict) -> str:
    start = event.get("start") if isinstance(event, dict) else None
    if not isinstance(start, dict) \
            or not isinstance(start.get("dateTime"), str):
        return ""
    tz_name = str(start.get("timeZone") or "").strip()
    try:
        raw = datetime.datetime.fromisoformat(
            start["dateTime"].replace("Z", "+00:00"))
    except Exception:  # noqa: BLE001
        return ""
    if raw.tzinfo is None:
        zone = _local_tz()
        if tz_name:
            try:
                from zoneinfo import ZoneInfo

                zone = ZoneInfo(tz_name)
            except Exception:  # noqa: BLE001
                return (" (stored time zone unreadable; "
                        "shown in local time)")
        issue = _wall_issue_in_zone(raw, zone)
        if issue == "gap":
            return (" (stored time does not happen that day - "
                    "the clocks jump over it)")
        if issue == "ambiguous":
            return (" (stored time happens twice that day; "
                    "shown as the first one)")
        return ""
    if not tz_name:
        return ""
    try:
        from zoneinfo import ZoneInfo

        zone = ZoneInfo(tz_name)
    except Exception:  # noqa: BLE001
        return " (stored time zone unreadable; shown in local time)"
    if raw.astimezone(zone).utcoffset() != raw.utcoffset():
        return (" (stored time zone disagrees with its offset; "
                "shown by the offset in local time)")
    return ""


def _format_event(event: dict, today: datetime.date, with_date_prefix: bool) -> str:
    parsed = _event_start(event)
    title = _clean_line(event.get("summary")) or "(untitled event)"
    location = _clean_line(event.get("location"), 120)
    suffix = f" ({location})" if location else ""
    suffix += _response_note(event) + _tz_note(event)
    if str(event.get("transparency") or "").strip().lower() \
            == "transparent":
        suffix += " (shown as free)"
    elif _event_type(event) == "workinglocation":
        suffix += " (working location)"
    raw_end = event.get("end") if isinstance(
        event.get("end"), dict) else {}
    if raw_end.get("dateTime") and parsed is not None \
            and parsed[0] == "timed" and parsed[2] is None:
        suffix += " (stored end could not be read)"
    if parsed is None:
        return f"• {title}{suffix}"
    kind, begin, finish = parsed
    prefix = ""
    day = begin if kind == "allday" else begin.date()
    if with_date_prefix and day != today:
        prefix = f"{_WEEKDAYS[day.weekday()]} {day.day} {_MONTHS[day.month - 1]} · "
    if kind == "allday":
        if finish is not None and finish > begin + datetime.timedelta(days=1):
            last = finish - datetime.timedelta(days=1)
            year = f" {last.year}" if last.year != begin.year else ""
            return (f"• {prefix}All day  {title}{suffix} "
                    f"(until {last.day} {_MONTHS[last.month - 1]}{year})")
        return f"• {prefix}All day  {title}{suffix}"
    if finish is not None and finish <= begin:
        return (f"• {prefix}{begin:%H:%M}  {title}{suffix} "
                "(stored end is not after the start)")
    if finish is not None:
        if finish.date() != begin.date():
            return (
                f"• {begin:%H:%M} {_WEEKDAYS[begin.weekday()]} "
                f"{begin.day} {_MONTHS[begin.month - 1]} - "
                f"{finish:%H:%M} {_WEEKDAYS[finish.weekday()]} "
                f"{finish.day} {_MONTHS[finish.month - 1]}  "
                f"{title}{suffix}")
        return f"• {prefix}{begin:%H:%M}–{finish:%H:%M}  {title}{suffix}"
    return f"• {prefix}{begin:%H:%M}  {title}{suffix}"


def _is_primary_item(item) -> bool:
    return _flag_true(item.get("primary"))


def _calendar_ids(svc):
    """The calendars to read: every calendar on the user's list.

    Returns (ids, primary_id, complete). ``complete`` is False when
    the calendar list itself couldn't be fetched — the caller then
    reads only the primary calendar and the result says so, instead
    of silently presenting one calendar as the whole truth."""
    try:
        def fetch_page(token):
            kwargs = {}
            if token:
                kwargs["pageToken"] = token
            result = svc.calendarList().list(**kwargs).execute()
            return result.get("items") or [], result.get("nextPageToken")

        # GAPS-7: the calendar list itself is paged through the
        # shared engine — a long calendar list used to stop at the
        # API's first page with no way to continue.
        walked = paginate(fetch_page, page_size=DEFAULT_PAGE_SIZE)
        items = [item for item in walked["items"]
                 if isinstance(item, dict)
                 and isinstance(item.get("id"), str) and item.get("id")
                 and str(item.get("accessRole") or "").strip().lower()
                 not in ("freebusyreader", "none")
                 and (_is_primary_item(item)
                      or not (_flag_false(item.get("selected"))
                              or _flag_true(item.get("hidden"))))]
        ids = list(dict.fromkeys(item["id"] for item in items))
        if ids:
            primary = next(
                (item["id"] for item in items
                 if _is_primary_item(item)),
                ids[0],
            )
            return ids, primary, walked["complete"]
    except Exception:  # noqa: BLE001 — fall back to primary, disclosed
        pass
    return ["primary"], "primary", False


def _event_sort_key(event: dict):
    """Start-of-event ordering across calendars: timed events by
    their start, all-day events at their local midnight, anything
    unparseable last."""
    parsed = _event_start(event)
    if parsed is None:
        return (1, datetime.datetime.max.replace(tzinfo=_local_tz()))
    kind, begin, _finish = parsed
    if kind == "allday":
        return (0, datetime.datetime(
            begin.year, begin.month, begin.day, tzinfo=_local_tz()))
    return (0, begin)


def _is_cancelled(event: dict) -> bool:
    return (isinstance(event, dict)
            and str(event.get("status") or "").strip().lower()
            == "cancelled")


def _occurrence_key(event: dict):
    original = event.get("originalStart") or {}
    start = event.get("start") or {}
    for source in (original, start):
        if not isinstance(source, dict):
            continue
        if source.get("dateTime"):
            when = _parse_event_dt(
                str(source["dateTime"]),
                str(source.get("timeZone") or ""))
            if when is not None:
                return ("instant",
                        when.astimezone(
                            datetime.timezone.utc).isoformat())
            return ("raw", str(source["dateTime"]))
        if source.get("date"):
            return ("date", str(source["date"]))
    return ("none", "")


def _updated_stamp(event: dict) -> float:
    raw = str(event.get("updated") or "")
    if not raw:
        return float("-inf")
    try:
        when = datetime.datetime.fromisoformat(
            raw.replace("Z", "+00:00"))
    except Exception:  # noqa: BLE001
        return float("-inf")
    if when.tzinfo is None:
        when = when.replace(tzinfo=datetime.timezone.utc)
    return when.timestamp()


def _dedupe_events(tagged, primary_id):
    """One copy of each event (round 11): the same invite on a
    shared calendar and the primary calendar, or a page walk
    shifted by a concurrent edit, used to list it twice.
    Identity is iCalUID plus the occurrence start (originalStart
    for a recurring instance), falling back to the event id.
    The occurrence is normalised to an instant, so the same
    invite stamped 09:00+05:30 on one calendar and 03:30Z on
    another is one event, not two (round 16). The freshest copy
    wins by its `updated` stamp: a stale primary copy no longer
    hides an invite update or cancellation that landed on a
    shared calendar. With no stamps to compare, a live copy
    wins over a cancelled one and the primary calendar wins."""
    best: dict = {}
    order: list = []
    for cid, event in tagged:
        if not isinstance(event, dict):
            continue
        occurrence = _occurrence_key(event)
        uid = str(event.get("iCalUID") or "")
        if uid:
            key = ("uid", uid, occurrence)
        elif event.get("id"):
            organizer = event.get("organizer") or {}
            org_email = str(organizer.get("email") or "").strip().lower() \
                if isinstance(organizer, dict) else ""
            title = _clean_line(event.get("summary")).lower()
            end_key = _occurrence_key({"start": event.get("end") or {}})
            if title and occurrence[0] != "none":
                key = ("copy", title, occurrence, end_key, org_email)
            else:
                key = ("id", str(event["id"]), occurrence)
        else:
            key = ("anon", len(order), occurrence)
        exception = bool(event.get("recurringEventId")
                         or event.get("originalStart"))
        master = bool(event.get("recurrence")) and not exception
        rank = (2 if master else 0,
                -_updated_stamp(event),
                0 if exception else 1,
                1 if _is_cancelled(event) else 0,
                0 if cid == primary_id else 1)
        if key not in best:
            best[key] = (rank, event, cid)
            order.append(key)
        elif key[0] == "copy" and best[key][2] == cid \
                and str(best[key][1].get("id") or "") \
                != str(event.get("id") or ""):
            anon = ("anon", len(order), occurrence)
            best[anon] = (rank, event, cid)
            order.append(anon)
        elif rank < best[key][0]:
            best[key] = (rank, event, cid)
    return [best[key][1] for key in order]


def _visible_events(items):
    """Events the user is actually attending (round 11): a
    declined invite and a cancelled instance are not on the
    user's day, however Google lists them. The sync path keeps
    the raw set (it reports cancellations); every speakable /
    structured read filters through here."""
    return [ev for ev in items or []
            if isinstance(ev, dict)
            and not _is_cancelled(ev)
            and not _is_self_declined(ev)]


def _fetch_events_paged(svc, start, end, max_per_calendar=None,
                        updated_min=None, calendar_ids=None,
                        show_deleted=False):
    """Events from every readable calendar in the window, merged in
    start order, through the shared sync engine (GAPS-7): each
    calendar is paged (pageToken until exhausted or
    max_per_calendar) with transient retries. Returns (items,
    report) — report: complete (False when any calendar was skipped
    or any page walk stopped early), scope_note (True when the
    calendar list itself or a secondary calendar failed — the
    caller's "only your primary calendar" trailer), partial (the
    engine's honest fragment when a page walk stopped early).

    A failure on the primary calendar with nothing fetched raises
    (the callers phrase it as a read failure, as before); a failure
    on a secondary calendar skips that calendar and marks the
    result incomplete, so one broken shared calendar can't sink the
    whole answer — and the answer discloses the gap. A page walk
    that fails after some pages keeps the pages it fetched and
    reports partial, instead of losing them to the raise.

    ``calendar_ids`` (B3) restricts the walk to those calendars —
    _resolve_event passes the one calendar the write will act on,
    so a match can never come from a calendar the write then
    addresses wrongly. ``show_deleted`` (B6) asks for cancelled
    events too (sync only); the API requires singleEvents for it,
    which is already set."""
    if calendar_ids is not None:
        ids = [c for c in calendar_ids if c]
        primary_id = ids[0] if ids else "primary"
        list_complete = True
    else:
        ids, primary_id, list_complete = _calendar_ids(svc)
    items: list[dict] = []
    tagged: list[tuple[str, dict]] = []
    complete = list_complete
    scope_note = not list_complete
    partial = ""
    for cid in ids:
        page_size = DEFAULT_PAGE_SIZE
        if max_per_calendar:
            page_size = max(1, min(int(max_per_calendar),
                                   DEFAULT_PAGE_SIZE))

        def fetch_page(token, cid=cid):
            kwargs = dict(
                calendarId=cid,
                timeMin=start.isoformat(),
                timeMax=end.isoformat(),
                singleEvents=True,
                orderBy="startTime",
                maxResults=page_size,
            )
            if updated_min:
                kwargs["updatedMin"] = updated_min
            if show_deleted:
                kwargs["showDeleted"] = True
            if token:
                kwargs["pageToken"] = token
            result = svc.events().list(**kwargs).execute()
            return (result.get("items") or [],
                    result.get("nextPageToken"))

        walked = paginate(fetch_page, page_size=page_size,
                          limit=max_per_calendar)
        if not walked["complete"]:
            complete = False
            if (walked["stopped"] == "error" and not walked["items"]
                    and cid == primary_id):
                raise RuntimeError(
                    walked["error"] or "calendar read failed")
            if walked["stopped"] == "error" and cid != primary_id:
                scope_note = True
            if not partial:
                partial = describe_partial(walked)
        tagged.extend((cid, item) for item in walked["items"])
    items = _dedupe_events(tagged, primary_id)
    items.sort(key=_event_sort_key)
    return items, {"complete": complete, "scope_note": scope_note,
                   "partial": partial}


def _fetch_events(svc, start, end, max_per_calendar=None,
                  updated_min=None, calendar_ids=None,
                  show_deleted=False):
    """The old 2-tuple contract (items, complete) — kept for the
    callers outside this module (skills_system6_diag,
    skills_productivity3_focus_day). The callers in this module use
    _fetch_events_paged for the accurate partial trailer."""
    items, report = _fetch_events_paged(
        svc, start, end, max_per_calendar=max_per_calendar,
        updated_min=updated_min, calendar_ids=calendar_ids,
        show_deleted=show_deleted)
    return items, report["complete"]


_SCOPE_NOTE = (
    "Only your primary calendar could be read — events on your "
    "other calendars aren't shown."
)


def _calendar_trailer(report: dict) -> str:
    """The honest trailer for a calendar read: the scope note when
    only part of the calendars could be read, plus the engine's
    partial fragment when a page walk stopped early (GAPS-7).
    Either cause alone used to collapse into the scope note; a
    stopped page walk is a different gap and says so."""
    trailer = ""
    if report.get("scope_note"):
        trailer += f"\n({_SCOPE_NOTE})"
    if report.get("partial"):
        trailer += (f"\n(Couldn't load all events"
                    f"{report['partial']}.)")
    return trailer


def _empty_trailer(report: dict) -> str:
    trailer = f" ({_SCOPE_NOTE})" if report.get("scope_note") else ""
    if report.get("partial"):
        trailer += (f" (Couldn't load all events"
                    f"{report['partial']}.)")
    return trailer


def _local_day_window(now=None):
    """(start, end) aware datetimes bounding the local calendar
    day containing `now`: local midnight to next local
    midnight in the real local zone, so a DST transition day
    is 23 or 25 hours — never a fixed 24-hour span that drops
    the fall-back day's last hour or pulls in an hour of
    tomorrow on spring-forward."""
    from .daily_helpers import local_zoneinfo

    zone = local_zoneinfo()
    moment = now or datetime.datetime.now(zone)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=zone)
    local = moment.astimezone(zone)
    start = datetime.datetime.combine(local.date(), datetime.time.min,
                                      tzinfo=zone)
    if local.date() >= datetime.date.max:
        end = datetime.datetime.combine(
            local.date(), datetime.time.max, tzinfo=zone)
    else:
        end = datetime.datetime.combine(
            local.date() + datetime.timedelta(days=1),
            datetime.time.min, tzinfo=zone)
    return start, end


def todays_schedule_data() -> dict:
    """Today's schedule as structured data — for the deterministic
    morning-briefing tool (round-3 fix Q6). Returns
    {"ok": True, "events": [...], "report": {...}} or
    {"ok": False, "error": "..."}; never raises. ``events`` are the
    raw Google event dicts for today, in start order; ``report`` is
    the _fetch_events_paged report (complete / scope_note / partial).
    The string form above stays the speakable path for
    get_todays_schedule; this accessor is the same fetch, structured,
    so the briefing tool can tell a genuinely empty day from a failed
    read instead of parsing a sentence."""
    svc, failure = _service_or_failure("calendar", "your calendar")
    if svc is None:
        return {"ok": False, "error": failure}
    now = datetime.datetime.now().astimezone()
    start, end = _local_day_window(now)
    try:
        items, report = _fetch_events_paged(svc, start, end)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": _google_api_failure(e, "your calendar")}
    return {"ok": True, "events": _visible_events(items),
            "report": report}


def _guard_person_read(for_person):
    """The W-31 cross-profile guard for calendar reads.

    ``for_person`` names the person whose calendar was asked
    for; None (the usual call — "what's on today?") reads the
    active profile's own calendar. Returns a refusal string, or
    None when the read may proceed.
    """
    if not str(for_person or "").strip():
        return None
    from . import profiles
    from .config import DATA_DIR

    guard = profiles.guard_person_read(DATA_DIR, for_person)
    if guard["allowed"]:
        return None
    return guard["reason"]


def todays_schedule(for_person=None) -> str:
    """Everything on the user's calendars today, in start order."""
    refusal = _guard_person_read(for_person)
    if refusal is not None:
        return refusal
    svc, failure = _service_or_failure("calendar", "your calendar")
    if svc is None:
        return failure
    now = datetime.datetime.now().astimezone()
    start, end = _local_day_window(now)
    try:
        items, report = _fetch_events_paged(svc, start, end)
    except Exception as e:  # noqa: BLE001
        return _google_api_failure(e, "your calendar")
    items = _visible_events(items)
    if not items:
        return "Nothing on your calendar today." + _empty_trailer(report)
    today = now.date()
    # Event titles/locations are external content (anyone can send
    # the user an invite) — untrusted envelope (v5.3); VYUK's own
    # scope-note trailer stays outside it.
    body = injection.wrap_untrusted(
        "calendar", "\n".join(_format_event(ev, today, False) for ev in items))
    return body + _calendar_trailer(report)


def upcoming_events(days: int = 2, limit: int = 10,
                    for_person=None) -> str:
    """What's coming up over the next ``days`` days (now → +days)."""
    refusal = _guard_person_read(for_person)
    if refusal is not None:
        return refusal
    svc, failure = _service_or_failure("calendar", "your calendar")
    if svc is None:
        return failure
    try:
        days = max(1, min(int(days), 14))
    except Exception:  # noqa: BLE001
        days = 2
    try:
        limit = max(1, min(int(limit), MAX_LIST_ITEMS))
    except Exception:  # noqa: BLE001
        limit = 10
    now = datetime.datetime.now().astimezone()
    end = now + datetime.timedelta(days=days)
    try:
        items, report = _fetch_events_paged(svc, now, end)
    except Exception as e:  # noqa: BLE001
        return _google_api_failure(e, "your calendar")
    visible = _visible_events(items)
    items = visible[:limit]
    if not items:
        return (
            f"Nothing on your calendar in the next {days} "
            f"day{'s' if days != 1 else ''}."
            + _empty_trailer(report)
        )
    today = now.date()
    body = injection.wrap_untrusted(
        "calendar", "\n".join(_format_event(ev, today, True) for ev in items))
    trailer = _calendar_trailer(report)
    if len(visible) > limit:
        trailer += (
            f"\n(Showing the first {limit} of {len(visible)} "
            "events in that window.)")
    return body + trailer


def next_events(within_hours: int = 24, limit: int = 20) -> list[dict]:
    """Upcoming events as structured data — NOT a tool.

    Powers the window's calendar heads-ups (v2.5): the GUI polls this
    and speaks up shortly before something starts. Returns a list of
    {"id", "title", "start", "location", "all_day"} dicts, first
    start first, over now → now + ``within_hours``. ``start`` is
    always a timezone-aware datetime in local time (local midnight
    for all-day events). Unlike the speakable formatters above, this
    never returns a string and never raises — not connected, missing
    libraries, or any Google-side failure all come back as an empty
    list, which callers read as "nothing to say".
    """
    svc = _calendar_service_or_none()
    if svc is None:
        return []
    try:
        within_hours = max(1, min(int(within_hours), 24 * 7))
    except Exception:  # noqa: BLE001
        within_hours = 24
    try:
        limit = max(1, min(int(limit), 50))
    except Exception:  # noqa: BLE001
        limit = 20
    now = datetime.datetime.now().astimezone()
    end = now + datetime.timedelta(hours=within_hours)
    try:
        # B4: read ALL calendars, like every other calendar read —
        # the old primary-only walk silently missed heads-ups for
        # events on secondary calendars. A failed walk still
        # degrades to silence (the heads-ups contract), with
        # whatever pages did land.
        items, _report = _fetch_events_paged(svc, now, end)
        try:
            from . import record_family as _rf

            _rf.record_egress_quiet(
                "google-calendar", "calendar-request",
                purpose="for your schedule and heads-ups",
                dedupe_seconds=3600)
        except Exception:
            pass
        raw_items = _visible_events(items)
    except Exception:  # noqa: BLE001 — heads-ups degrade to silence
        return []
    events: list[dict] = []
    for event in raw_items:
        parsed = _event_start(event)
        if parsed is None:
            continue
        kind, begin, finish = parsed
        if _event_type(event) == "workinglocation":
            continue
        if kind == "allday" and begin <= now.date():
            continue
        if kind == "allday":
            start = datetime.datetime(
                begin.year, begin.month, begin.day, tzinfo=_local_tz()
            )
            end_day = finish or begin + datetime.timedelta(days=1)
            end = datetime.datetime(
                end_day.year, end_day.month, end_day.day,
                tzinfo=_local_tz())
            all_day = True
        else:
            start = begin
            end = finish
            all_day = False
        events.append(
            {
                "id": str(event.get("id") or ""),
                "title": _clean_line(event.get("summary"), 500)
                or "(untitled event)",
                "start": start,
                "end": end,
                "location": _clean_line(event.get("location"), 500)
                or None,
                "all_day": all_day,
                "recurring": bool(event.get("recurringEventId")
                                  or event.get("recurrence")),
            }
        )
    events.sort(key=lambda ev: ev["start"])
    return events[:limit]


def events_in_range(start_date, end_date, limit: int = 200) -> list[dict]:
    """Events in a date window, as structured data — NOT a tool.

    Powers the Calendar view (Stage 0 features batch 1): the month
    grid needs a whole month, and ``next_events`` caps its window
    at 7 days. Same dict shape as ``next_events`` ({"id", "title",
    "start", "location", "all_day"}), first start first, over
    ``start_date`` 00:00 → ``end_date`` 23:59:59 local time. Same
    never-raises contract: not connected, missing libraries, or any
    Google-side failure all come back as an empty list.
    """
    svc = _calendar_service_or_none()
    if svc is None:
        return []
    try:
        limit = max(1, min(int(limit), 500))
    except Exception:  # noqa: BLE001
        limit = 200
    try:
        if isinstance(start_date, datetime.datetime):
            start_date = start_date.date()
        if isinstance(end_date, datetime.datetime):
            end_date = end_date.date()
        start_dt = datetime.datetime(
            start_date.year, start_date.month, start_date.day,
            tzinfo=_local_tz())
        end_dt = datetime.datetime(
            end_date.year, end_date.month, end_date.day,
            23, 59, 59, tzinfo=_local_tz())
    except Exception:  # noqa: BLE001
        return []
    if end_dt < start_dt or (end_date - start_date).days > 400:
        return []
    try:
        items, _complete = _fetch_events(svc, start_dt, end_dt)
    except Exception:  # noqa: BLE001 — a failed walk degrades to silence
        return []
    events: list[dict] = []
    for event in _visible_events(items):
        parsed = _event_start(event)
        if parsed is None:
            continue
        kind, begin, finish = parsed
        recurring = bool(event.get("recurringEventId")
                         or event.get("recurrence"))
        if kind == "allday":
            last = begin
            if finish is not None and finish > begin:
                last = finish - datetime.timedelta(days=1)
            end_day = finish or begin + datetime.timedelta(days=1)
            event_start = datetime.datetime(
                begin.year, begin.month, begin.day, tzinfo=_local_tz())
            event_end = datetime.datetime(
                end_day.year, end_day.month, end_day.day,
                tzinfo=_local_tz())
            day = max(begin, start_date)
            while day <= min(last, end_date):
                events.append(
                    {
                        "id": str(event.get("id") or ""),
                        "title": _clean_line(
                            event.get("summary"), 500)
                        or "(untitled event)",
                        "start": datetime.datetime(
                            day.year, day.month, day.day,
                            tzinfo=_local_tz()),
                        "end": event_end,
                        "event_start": event_start,
                        "event_end": event_end,
                        "location": _clean_line(
                            event.get("location"), 500) or None,
                        "all_day": True,
                        "recurring": recurring,
                    }
                )
                if day >= datetime.date.max:
                    break
                day += datetime.timedelta(days=1)
            continue
        last_day = begin.date()
        if finish is not None and finish > begin:
            last_day = finish.date()
            if finish.time() == datetime.time.min:
                last_day -= datetime.timedelta(days=1)
        day = max(begin.date(), start_date)
        while day <= min(last_day, end_date):
            day_start = datetime.datetime(
                day.year, day.month, day.day, tzinfo=_local_tz())
            events.append(
                {
                    "id": str(event.get("id") or ""),
                    "title": _clean_line(event.get("summary"), 500)
                    or "(untitled event)",
                    "start": begin if day == begin.date() else day_start,
                    "end": finish,
                    "event_start": begin,
                    "event_end": finish,
                    "location": _clean_line(
                        event.get("location"), 500) or None,
                    "all_day": False,
                    "recurring": recurring,
                }
            )
            if day >= datetime.date.max:
                break
            day += datetime.timedelta(days=1)
    events.sort(key=lambda ev: ev["start"])
    return events[:limit]


def _is_self_declined(event: dict) -> bool:
    """True when the user declined this event: an attendee entry
    marked self whose responseStatus is "declined". Events the
    user created carry no self attendee (or an accepted one), so
    they never read as declined here."""
    try:
        return _self_response(event) == "declined"
    except Exception:  # noqa: BLE001 — a malformed attendee list
        return False  # never reads as declined


def todays_timed_events() -> list[dict]:
    """Today's TIMED events as structured data — NOT a tool.

    Powers calendar-aware quiet (Stage 0 features batch 6,
    item 14): the quiet gate needs start AND end to know when
    a meeting is in progress, which ``next_events`` /
    ``events_in_range`` do not carry (their dicts have start
    only). Same never-raises contract: not connected, missing
    libraries, or any Google-side failure all come back as an
    empty list, which the gate reads as "no calendar".

    The shape is the ``next_events`` dict PLUS "end": {"id",
    "title", "start", "end", "location", "all_day": False}.
    ``start`` / ``end`` are timezone-aware datetimes in local
    time. Dropped, by the rulings: all-day events (an all-day
    "holiday" must never silence the whole day), declined
    events (the user's own "no"), cancelled events, and timed
    events with no parseable end (in-progress cannot be
    established without one). Window is today 00:00 → tomorrow
    00:00 local; the API's overlap semantics also return an
    event that started yesterday and runs past midnight.
    """
    svc = _calendar_service_or_none()
    if svc is None:
        return []
    try:
        now = datetime.datetime.now().astimezone()
        start_dt, end_dt = _local_day_window(now)
        items, _complete = _fetch_events(svc, start_dt, end_dt)
    except Exception:  # noqa: BLE001 — a failed read degrades
        return []  # to silence (no calendar), never a raise
    events: list[dict] = []
    for event in items or []:
        if not isinstance(event, dict):
            continue
        if str(event.get("status") or "").strip().lower() \
                == "cancelled":
            continue
        if _is_self_declined(event) or _shows_free(event):
            continue
        parsed = _event_start(event)
        if parsed is None:
            continue
        kind, begin, finish = parsed
        if kind != "timed" or finish is None:
            continue
        events.append(
            {
                "id": str(event.get("id") or ""),
                "title": _clean_line(event.get("summary"), 500)
                or "(untitled event)",
                "start": begin,
                "end": finish,
                "location": _clean_line(event.get("location"), 500)
                or None,
                "all_day": False,
            }
        )
    events.sort(key=lambda ev: ev["start"])
    return events


def _split_attendee_text(value: str):
    parts = []
    current = ""
    quote = ""
    angle = 0
    for char in value:
        if quote:
            current += char
            if char == quote:
                quote = ""
            continue
        if char == '"':
            quote = char
            current += char
        elif char == "<":
            angle += 1
            current += char
        elif char == ">":
            angle = max(0, angle - 1)
            current += char
        elif char in ",;" and angle == 0:
            parts.append(current.strip())
            current = ""
        else:
            current += char
    parts.append(current.strip())
    return parts


def _parse_attendees(value):
    """An attendees arg -> (emails, error). Accepts a list of
    email strings or one comma-separated string. A name without
    an @ is an error, never silently dropped — the caller must
    resolve names to email addresses (via contacts) first, so a
    "meeting with Priya" never becomes a silent solo event
    (W-45)."""
    if value is None:
        return [], None
    if isinstance(value, str):
        raw = _split_attendee_text(value)
    elif isinstance(value, (list, tuple)):
        raw = []
        for part in value:
            if isinstance(part, str):
                raw.extend(_split_attendee_text(part))
            else:
                raw.append(str(part).strip())
    else:
        return [], ("attendees must be email addresses, not %s"
                    % type(value).__name__)
    angled = []
    for part in raw:
        match = re.fullmatch(r"[^<>]*<([^<>]+)>", part)
        angled.append(match.group(1).strip() if match else part)
    raw = angled
    emails = []
    seen = set()
    for email in raw:
        if email and email.lower() not in seen:
            seen.add(email.lower())
            emails.append(email)
    if len(emails) > 100:
        return [], ("That is %d guests - I can invite at most "
                    "100 at once." % len(emails))
    for email in emails:
        local, sep, domain = email.partition("@")
        labels = domain.split(".")
        if (not sep or not local or len(email) > 254
                or len(local) > 64 or " " in email
                or email.count("@") != 1 or len(labels) < 2
                or any(not label or len(label) > 63
                       or label.startswith("-")
                       or label.endswith("-")
                       or not re.fullmatch(r"[A-Za-z0-9-]+", label)
                       for label in labels)
                or local.startswith(".") or local.endswith(".")
                or ".." in local
                or not re.fullmatch(
                    r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~.-]+", local)):
            return [], ("'%s' isn't an email address — I need an "
                        "email for each guest, so resolve the name "
                        "in contacts first." % _clean_line(email, 80))
    return emails, None


def _is_date_only(value) -> bool:
    text = str(value or "").strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return False
    try:
        datetime.date.fromisoformat(text)
    except Exception:  # noqa: BLE001
        return False
    return True


_RECURRENCE_PHRASE = re.compile(
    r"\b(every\s+(\d+\s+)?(days?|weeks?|months?|years?|morning|"
    r"evening|night|monday|tuesday|wednesday|thursday|friday|"
    r"saturday|sunday|weekday|weekend)|each\s+(day|week|month|"
    r"year|morning|evening|night|monday|tuesday|wednesday|"
    r"thursday|friday|saturday|sunday)|daily|weekly|monthly|"
    r"yearly|annually|annual\s+(check|review|meeting|appointment)|quarterly|biweekly|fortnightly|"
    r"recurring|repeats?\s+(every|on|weekly|daily|monthly)|"
    r"on\s+(mondays|tuesdays|wednesdays|thursdays|fridays|"
    r"saturdays|sundays)|every\s+other\s+(day|week|month|year|"
    r"monday|tuesday|wednesday|thursday|friday|saturday|sunday)|"
    r"(twice|thrice|three\s+times)\s+(a|per)\s+(week|month|year)|"
    r"(first|second|third|fourth|last)\s+(monday|tuesday|"
    r"wednesday|thursday|friday|saturday|sunday)\s+of\s+"
    r"(the\s+|each\s+|every\s+)?month|weekdays|weekends|"
    r"each\s+fortnight|every\s+\d+(st|nd|rd|th)\s+of\s+"
    r"(the\s+|each\s+|every\s+)?month|rrule\s*:|freq\s*=|"
    r"every\s+(second|third|fourth|fifth)\s+(monday|tuesday|"
    r"wednesday|thursday|friday|saturday|sunday)|"
    r"(twice|thrice|three\s+times)\s+(a|per)\s+day|"
    r"everyday|nightly|day\s+after\s+day|"
    r"every\s+single\s+(day|week|month|year|morning|evening|"
    r"night|monday|tuesday|wednesday|thursday|friday|saturday|"
    r"sunday)|once\s+(a|per)\s+(day|week|month|year)|"
    r"every\s+(few|couple\s+of)\s+(days|weeks|months)|"
    r"every\s+\d+(st|nd|rd|th)\s+(monday|tuesday|wednesday|"
    r"thursday|friday|saturday|sunday)|"
    r"(mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun)"
    r"(\s*/\s*(mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun))+|"
    r"(mondays|tuesdays|wednesdays|thursdays|fridays|saturdays|"
    r"sundays)\s+and\s+(mondays|tuesdays|wednesdays|thursdays|"
    r"fridays|saturdays|sundays)|every\s+fortnight|"
    r"every\s+afternoon|each\s+afternoon|alternate\s+"
    r"(days|weeks|mondays|tuesdays|wednesdays|thursdays|"
    r"fridays|saturdays|sundays)|hourly|every\s+hour|"
    r"semi-?annually|each\s+(weekday|weekend)|"
    r"every\s+(mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun)|"
    r"on\s+(mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun)s?)\b",
    re.IGNORECASE)


def _recurrence_phrase_note(title: str, description: str) -> str:
    text = f"{title or ''} {description or ''}"
    found = False
    for match in _RECURRENCE_PHRASE.finditer(text):
        prefix = text[max(0, match.start() - 24):match.start()].lower()
        if re.search(r"\b(not|no|never|isn't|isnt|non-)\s+"
                     r"(\w+\s+){0,2}$", prefix):
            continue
        found = True
        break
    if found:
        return (" That is a single event - repeating events "
                "cannot be created here yet, so set the repeat "
                "in Google Calendar if it should recur.")
    return ""


def _wall_clock_issue(value) -> str:
    text = str(value or "").strip()
    if ":" not in text[10:]:
        return ""
    try:
        naive = datetime.datetime.fromisoformat(
            text.replace("Z", "+00:00"))
    except Exception:  # noqa: BLE001
        return ""
    if naive.tzinfo is not None:
        return ""
    return _wall_issue_in_zone(naive, _local_tz())


def _wall_clock_refusal(value, label: str) -> str:
    issue = _wall_clock_issue(value)
    if issue == "gap":
        return (f"The {label} time does not happen that day - "
                "the clocks jump over it. Give a time before "
                "or after the jump.")
    if issue == "ambiguous":
        return (f"The {label} time happens twice that day - "
                "the clocks go back. Give it with a UTC offset "
                "so I know which one you mean.")
    return ""


def create_event(title: str = "", start: str = "", end: str = "",
                 description: str = "", location: str = "",
                 calendar_id: str = "primary",
                 attendees=None) -> str:
    """Creates a calendar event (v5.2 — one of the two write tools).

    Gated twice, by design: the executor's human confirm gate
    (core/funnel/tools_registry.py) must approve the call, and the stored sign-in
    must carry the calendar.events scope — a read-only sign-in gets
    the scope sentence, never a false "not connected". Times are
    ISO strings ("2026-10-23T17:15:00"); a timezone offset in the
    string is honoured, a naive time is read as local. ``attendees``
    (W-45) is a list of guest email addresses (or one
    comma-separated string) — names must be resolved to emails
    first, never guessed; a guest that cannot be invited is
    warned about, never silently dropped from the event."""
    if not isinstance(title, str) or not isinstance(start, str) \
            or not isinstance(end, str) \
            or (description is not None
                and not isinstance(description, str)) \
            or (location is not None
                and not isinstance(location, str)) \
            or (calendar_id is not None
                and not isinstance(calendar_id, str)):
        from . import tool_outcome as _outcome
        return _outcome.failed(
            "The title, times, description and location need "
            "to be text.", "bad argument shape")
    title = title.strip()
    if not title:
        return "The event needs a title — what should I call it?"
    if len(title) > 500 or "\n" in title or "\r" in title \
            or _has_hidden_text(title):
        from . import tool_outcome as _outcome
        return _outcome.failed(
            "That title is too long or spans lines - give a "
            "short one-line title.", "bad title")
    if location and (len(location) > 500 or "\n" in location
                     or "\r" in location
                     or _has_hidden_text(location)):
        from . import tool_outcome as _outcome
        return _outcome.failed(
            "That location is too long or spans lines - give "
            "a short one-line location.", "bad location")
    if description and (len(description) > 8000
                        or _has_hidden_text(description)):
        from . import tool_outcome as _outcome
        return _outcome.failed(
            "That description is too long to put on an event.",
            "description too long")
    start_date_only = _is_date_only(start)
    end_date_only = _is_date_only(end)
    if start_date_only != end_date_only:
        return (
            "The start and end need to match - both dates for "
            "an all-day event, or both times for a timed one.")
    all_day_span = None
    if start_date_only:
        begin_day = datetime.date.fromisoformat(str(start).strip())
        end_day = datetime.date.fromisoformat(str(end).strip())
        if end_day < begin_day:
            return (
                "That event would end before it starts — check "
                "the start and end dates.")
        if end_day == begin_day:
            if end_day >= datetime.date.max:
                return ("That date is too far ahead to put "
                        "on the calendar.")
            end_day += datetime.timedelta(days=1)
        all_day_span = (begin_day, end_day)
        begin = finish = None
    else:
        begin = _parse_event_dt(start or "")
        finish = _parse_event_dt(end or "")
        if begin is None or finish is None:
            return (
                "I couldn't understand those times — start and end need "
                "to be ISO times, like 2026-10-23T17:15:00."
            )
        if finish <= begin:
            return (
                "That event would end before it starts — check the "
                "start and end times."
            )
        for value, label in ((start, "start"), (end, "end")):
            refusal = _wall_clock_refusal(value, label)
            if refusal:
                from . import tool_outcome as _outcome
                return _outcome.failed(refusal, "wall clock time")
    recurrence_note = _recurrence_phrase_note(title, description)
    emails, attendees_error = _parse_attendees(attendees)
    if attendees_error is not None:
        # F-F501: no event was created — the invite list cannot
        # be honoured — so the verdict is failed, not a plain
        # string the receipts would read "succeeded", and never
        # a silent solo event in place of the invited one.
        from . import tool_outcome as _outcome  # R1b: seam wiring
        return _outcome.failed(attendees_error, "bad attendees")
    if emails:
        from .privacy_copy import message_with_disclosure
        description = message_with_disclosure(description or "")
        from . import abuse_guard as _ag
        reason, _note = _ag.gate_outbound_message(
            emails, title, description)
        if reason is not None:
            from . import tool_outcome as _outcome
            return _outcome.failed(reason, "abuse guardrail")
    cid = (calendar_id or "primary").strip() or "primary"
    svc, failure = _write_service_or_failure(
        "calendar", "your calendar", CALENDAR_EVENTS_SCOPE,
        "adding events")
    if svc is None:
        # F-F501: no event was created — the service could not be
        # built (not connected, sign-in expired, libraries
        # missing, or the write scope absent) — so the verdict is
        # failed, not a plain string the receipts would read
        # "succeeded". The failure sentence itself names the cause.
        from . import tool_outcome as _outcome  # R1b: seam wiring
        return _outcome.failed(failure, "calendar service unavailable")
    duplicate_note = ""
    try:
        if all_day_span is not None:
            win_start, _ = _day_bounds(all_day_span[0])
            _, win_end = _day_bounds(
                all_day_span[1] - datetime.timedelta(days=1))
        else:
            win_start = begin - datetime.timedelta(minutes=1)
            win_end = finish + datetime.timedelta(minutes=1)
        existing, _complete = _fetch_events(
            svc, win_start, win_end,
            calendar_ids=[cid])
        for other in existing or []:
            if _is_cancelled(other) or _is_self_declined(other) \
                    or _shows_free(other):
                continue
            if _clean_line(other.get("summary")).lower() \
                    != title.lower():
                continue
            parsed = _event_start(other)
            if parsed is None:
                continue
            if all_day_span is not None:
                same = parsed[0] == "allday" \
                    and parsed[1] == all_day_span[0] \
                    and (parsed[2] or parsed[1]
                         + datetime.timedelta(days=1)) \
                    == all_day_span[1]
            else:
                same = parsed[0] == "timed" \
                    and parsed[1] == begin and parsed[2] == finish
            if same:
                duplicate_note = (
                    " Note: an identical event already exists"
                    + (f" (event id {other.get('id')})"
                       if other.get("id") else "")
                    + " - this is a second copy.")
                break
    except Exception:  # noqa: BLE001
        duplicate_note = ""
    import uuid

    if all_day_span is not None:
        event = {
            "id": uuid.uuid4().hex,
            "summary": title,
            "start": {"date": all_day_span[0].isoformat()},
            "end": {"date": all_day_span[1].isoformat()},
        }
    else:
        event = {
            "id": uuid.uuid4().hex,
            "summary": title,
            "start": {"dateTime": begin.isoformat()},
            "end": {"dateTime": finish.isoformat()},
        }
    if description:
        event["description"] = description
    if location:
        event["location"] = location
    if emails:
        event["attendees"] = [{"email": email} for email in emails]
    try:
        insert_kwargs = {}
        if emails:
            insert_kwargs["sendUpdates"] = "all"
        created = svc.events().insert(
            calendarId=cid, body=event,
            **insert_kwargs).execute()
    except Exception as e:  # noqa: BLE001 — B7 (F-F501): a failed
        # create must be an _outcome.failed, never a plain string
        # the receipts would audit as success.
        from . import tool_outcome as _outcome  # R1b: seam wiring
        if _is_scope_error(e):
            return _outcome.failed(
                _scope_missing_message("adding events"), "scope missing")
        if _is_ambiguous_write_error(e):
            landed = _get_event(
                svc, cid, event["id"])
            if isinstance(landed, dict) and landed.get("id"):
                created = landed
            elif landed is None:
                return _outcome.failed(
                    "The connection dropped while creating that "
                    "event, and I checked: it was not created, "
                    "so it is safe to try again.",
                    "create failed, verified absent")
            else:
                return _outcome.unverified(
                    "The connection dropped while creating that "
                    "event, so it may have been created - check "
                    "your calendar before asking again, or it "
                    f"could end up there twice. ({_short(e)})",
                    "create outcome unknown")
        else:
            return _outcome.failed(
                f"Couldn't create that event just now ({_short(e)}).",
                "create failed")
    if emails:
        from . import abuse_guard as _ag
        try:
            _ag.record_outbound_message(emails, title, description)
        except Exception:
            pass
    # Phase 18 §1 (D-LED-1): the event left the machine — one
    # ledger entry. The purpose names the approval, never the
    # title or times.
    try:
        from . import record_family as _rf

        _rf.record_egress(
            "google-calendar", "calendar-event",
            purpose="you approved it")
    except Exception:  # noqa: BLE001 — ledger never breaks a create
        pass
    if not isinstance(created, dict):
        created = {}
    returned_title = created.get("summary")
    returned = _event_start(created) if created.get("start") else None
    mismatch = bool(
        isinstance(returned_title, str) and returned_title.strip()
        and returned_title.strip() != title)
    if returned is not None:
        if all_day_span is not None:
            mismatch = mismatch or returned[0] != "allday" \
                or returned[1] != all_day_span[0] or (
                    returned[2] is not None
                    and returned[2] != all_day_span[1])
        else:
            mismatch = mismatch or returned[0] != "timed" \
                or returned[1] != begin or (
                    returned[2] is not None and returned[2] != finish)
    if mismatch:
        from . import tool_outcome as _outcome
        return _outcome.unverified(
            "The calendar answered with a different event - "
            f"{_describe_raw_event(created)} - so I cannot "
            "confirm the event you asked for was created as "
            "named. Check the calendar before asking again.",
            "create response mismatch")
    if not created.get("id") or returned is None:
        from . import tool_outcome as _outcome
        return _outcome.unverified(
            "The calendar answered without the created event, "
            "so I cannot confirm it was created - check the "
            "calendar before asking again, or it could end up "
            "there twice.",
            "create response unverifiable")
    eid = created.get("id") or ""
    today = datetime.datetime.now().astimezone().date()
    line = _format_event(event, today, True)
    if line.startswith("• "):
        line = line[2:]
    result = f"Event created — {line}"
    if eid:
        result += f" (event id {eid})"
    if emails:
        # W-45: the invite is verified against the created
        # event — a guest the API dropped is warned about, never
        # a silent solo event. A response that carries no
        # attendees list at all cannot verify either way, so it
        # stays silent (a partial/fake response is not proof the
        # invite failed).
        returned = created.get("attendees")
        if returned is not None and not isinstance(returned, list):
            result += (
                " I could not verify the guests from the "
                "calendar's answer - check the invite.")
        if isinstance(returned, list):
            have = {str(a.get("email") or "").strip().lower()
                    for a in returned if isinstance(a, dict)}
            missing = [e for e in emails if e.lower() not in have]
            if missing:
                result += (
                    " But %s %s not on the invite — check it in "
                    "the calendar."
                    % (", ".join(missing),
                       "is" if len(missing) == 1 else "are"))
    if all_day_span is None:
        zone_name = getattr(_local_tz(), "key", "") or "local"
        result += f" (times in {zone_name})"
    past_note = ""
    if all_day_span is not None:
        if all_day_span[1] <= today:
            past_note = " Note: that day is already past."
    elif finish <= datetime.datetime.now(_local_tz()):
        past_note = " Note: that time is already past."
    return result + "." + past_note + duplicate_note + recurrence_note


def _wall_time(day: datetime.date, hour: int):
    tz = _local_tz()
    naive = datetime.datetime(day.year, day.month, day.day, hour)
    aware = naive.replace(tzinfo=tz)
    back = aware.astimezone(datetime.timezone.utc).astimezone(
        tz).replace(tzinfo=None)
    if back != naive:
        naive = back
        aware = naive.replace(tzinfo=tz)
    return aware


def _day_bounds(day: datetime.date):
    """(start, end) datetimes for one local day, 00:00 → 23:59:59."""
    start = _wall_time(day, 0)
    if day >= datetime.date.max:
        end = datetime.datetime.combine(
            day, datetime.time(23, 59, 59), tzinfo=_local_tz())
    else:
        end = _wall_time(day + datetime.timedelta(days=1), 0) \
            - datetime.timedelta(seconds=1)
    return start, end


def _parse_day(value: str):
    """An ISO date (\"2026-11-23\") → date, else None. A bare
    datetime is read as its local date."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not re.fullmatch(
            r"\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?"
            r"(Z|[+-]\d{2}:?\d{2})?)?", text):
        return None
    time_part = re.search(
        r"[T ](\d{2}):(\d{2})(:(\d{2})(\.\d+)?)?", text)
    if time_part and (int(time_part.group(1)) > 23
                      or int(time_part.group(2)) > 59
                      or (time_part.group(4)
                          and int(time_part.group(4)) > 60)):
        return None
    try:
        if re.search(r"(Z|[+-]\d{2}:?\d{2})$", text):
            moment = datetime.datetime.fromisoformat(
                text.replace("Z", "+00:00"))
            return moment.astimezone(_local_tz()).date()
        return datetime.date.fromisoformat(text[:10])
    except Exception:  # noqa: BLE001
        return None


def _whole_int(value, default):
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str) and re.fullmatch(r"[+-]?\d+", value.strip()):
        digits = value.strip().lstrip("+-").lstrip("0") or "0"
        if len(digits) > 15:
            return -10 ** 15 if value.strip().startswith("-") \
                else 10 ** 15
        return int(value.strip())
    return default


def find_free_slots(date: str = "", duration_minutes: int = 60,
                    start_hour: int = 8, end_hour: int = 20) -> str:
    """Free blocks on one day that fit a meeting of
    ``duration_minutes`` minutes, between ``start_hour`` and
    ``end_hour`` local time. A READ — the free/busy answer itself
    is the owner's schedule, so the funnel's owner-read gate
    (L-24) refuses it in an unproven live-origin session; the
    function itself never writes. A failed or partial calendar
    walk is reported as a failure, never as a free day — the
    morning-briefing precedent (a failed fetch is never an empty
    claim). All-day events block the whole day; a timed event
    with no end is read as one hour.
    """
    day = _parse_day(date) if date else datetime.datetime.now(
        ).astimezone().date()
    if day is None:
        return ("I couldn't understand that date — give it as "
                "2026-11-23.")
    duration = _whole_int(duration_minutes, 60)
    duration = max(5, min(duration, 480))
    start_h = _whole_int(start_hour, 8)
    end_h = _whole_int(end_hour, 20)
    start_h = max(0, min(start_h, 23))
    end_h = max(1, min(end_h, 24))
    if end_h <= start_h:
        return "The search window ends before it starts — check the hours."
    svc, failure = _service_or_failure("calendar", "your calendar")
    if svc is None:
        return failure
    day_start, day_end = _day_bounds(day)
    try:
        items, complete = _fetch_events(svc, day_start, day_end)
    except Exception as e:  # noqa: BLE001
        return _google_api_failure(e, "your calendar")
    window_start = _wall_time(day, start_h)
    if end_h < 24:
        window_end = _wall_time(day, end_h)
    elif day >= datetime.date.max:
        window_end = datetime.datetime.combine(
            day, datetime.time(23, 59, 59), tzinfo=_local_tz())
    else:
        window_end = _wall_time(day + datetime.timedelta(days=1), 0)
    now_local = datetime.datetime.now(_local_tz())
    past_note = ""
    if day < now_local.date():
        past_note = " (That day is in the past.)"
    elif day == now_local.date() and window_end <= now_local:
        return (f"That window on {day.isoformat()} has already "
                "passed today - pick later hours or another day.")
    elif day == now_local.date() and window_start < now_local:
        window_start = min(now_local, window_end)
        if window_start.second or window_start.microsecond:
            window_start = window_start.replace(
                second=0, microsecond=0) + datetime.timedelta(
                    minutes=1)
            window_start = min(window_start, window_end)
        past_note = " (Only the rest of today is shown.)"
    window_minutes = int(
        (window_end.timestamp() - window_start.timestamp()) // 60)
    if duration > window_minutes:
        return (f"That window is only {window_minutes} minutes, "
                f"shorter than the {duration}-minute block you "
                "asked for - widen the hours." + past_note)
    bad_end = False
    unreadable_end = False
    unreadable_event = False
    unreplied_busy = False
    tentative_busy = False
    busy: list[tuple[datetime.datetime, datetime.datetime]] = []
    for event in items or []:
        # B8: a meeting the user declined is not busy — the old
        # loop never called _is_self_declined(), so a declined
        # event blocked free-slot answers (and could falsely
        # report "the day is full").
        if _is_self_declined(event) or _is_cancelled(event) \
                or _shows_free(event):
            continue
        parsed = _event_start(event)
        if parsed is None:
            unreadable_event = True
            continue
        kind, begin, finish = parsed
        if kind == "allday":
            if not (begin <= day and (finish is None or day < finish)):
                continue
            if _self_response(event) == "needsaction":
                unreplied_busy = True
            elif _self_response(event) == "tentative":
                tentative_busy = True
            line = (f"No free time on {day.isoformat()} - "
                    f"\"{_clean_line(event.get('summary'), 120) or '(untitled event)'}\" "
                    "is an all-day event.")
            if unreplied_busy:
                line += (" (That is an invite you have not "
                         "replied to.)")
            elif tentative_busy:
                line += (" (That is an invite you replied "
                         "maybe to.)")
            if not complete:
                line += (" (Some of your calendars couldn't be "
                         "read, so this may miss events on them.)")
            return line + past_note
        if finish is None or finish <= begin:
            if finish is not None:
                bad_end = True
            else:
                raw_end = event.get("end") if isinstance(
                    event.get("end"), dict) else {}
                if raw_end.get("dateTime"):
                    unreadable_end = True
            finish = begin + datetime.timedelta(hours=1)
        start = max(begin.astimezone(datetime.timezone.utc),
                    window_start.astimezone(datetime.timezone.utc))
        end = min(finish.astimezone(datetime.timezone.utc),
                  window_end.astimezone(datetime.timezone.utc))
        if end > start:
            busy.append((start, end))
            if _self_response(event) == "needsaction":
                unreplied_busy = True
            elif _self_response(event) == "tentative":
                tentative_busy = True
    busy.sort()
    merged: list[list[datetime.datetime]] = []
    for start, end in busy:
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    window_start = window_start.astimezone(datetime.timezone.utc)
    window_end = window_end.astimezone(datetime.timezone.utc)
    free: list[tuple[datetime.datetime, datetime.datetime]] = []
    cursor = window_start
    for start, end in merged:
        if start - cursor >= datetime.timedelta(minutes=duration):
            free.append((cursor, start))
        cursor = max(cursor, end)
    if window_end - cursor >= datetime.timedelta(minutes=duration):
        free.append((cursor, window_end))

    def _hhmm(when):
        if end_h == 24 and when == window_end:
            return "24:00"
        return f"{when.astimezone(_local_tz()):%H:%M}"

    label = day.isoformat()
    if not free:
        line = (f"No {duration}-minute free block on {label} between "
                f"{_hhmm(window_start)} and {_hhmm(window_end)}"
                " — the day is full.")
    else:
        slots = ", ".join(
            f"{_hhmm(s)}–{_hhmm(e)}" for s, e in free)
        line = (f"Free on {label} for {duration} minutes: {slots}.")
    if unreplied_busy:
        line += (" (Busy time includes an invite you have "
                 "not replied to.)")
    if tentative_busy:
        line += (" (Busy time includes an invite you replied "
                 "maybe to.)")
    if bad_end:
        line += (" (One event's stored end is not after its "
                 "start; I treated it as one hour.)")
    if unreadable_end:
        line += (" (One event's stored end could not be read; "
                 "I treated it as one hour.)")
    if unreadable_event:
        line += (" (One event's stored time could not be read, "
                 "so this may miss busy time.)")
    if not complete:
        line += (" (Some of your calendars couldn't be read, so "
                 "this may miss events on them.)")
    return line + past_note


def _resolve_event(svc, event: str, date: str, calendar_id: str,
                   include_declined: bool = False):
    """Raw Google events matching a title fragment on one day — or,
    with no date, today through the next 7 days. Returns
    (matches, failure): matches is the list (possibly empty),
    failure a sentence when the walk itself failed. B3: the walk
    is restricted to ``calendar_id`` — the old code searched ALL
    calendars and then cancel/reschedule acted on ``cid``
    (default "primary"), so an event found on a secondary
    calendar yielded a misleading "already gone" (the GET 404d
    on primary)."""
    fragment = _clean_line(event).lower() \
        if isinstance(event, str) else ""
    if date:
        day = _parse_day(date)
        if day is None:
            return [], "I couldn't understand that date — give it as 2026-11-23."
        start, end = _day_bounds(day)
    else:
        today = datetime.datetime.now().astimezone().date()
        start, _ = _day_bounds(today)
        _, end = _day_bounds(today + datetime.timedelta(days=7))
    try:
        items, report = _fetch_events_paged(
            svc, start, end,
            calendar_ids=[(calendar_id or "primary").strip()
                          or "primary"])
    except Exception as e:  # noqa: BLE001
        return [], _google_api_failure(e, "your calendar")
    raw = [ev for ev in items or []
           if fragment in _clean_line(ev.get("summary")).lower()]
    matches = [ev for ev in raw
               if not _is_cancelled(ev)
               and (include_declined or not _is_self_declined(ev))]
    exact = [ev for ev in matches
             if _clean_line(ev.get("summary")).lower()
             == _clean_line(fragment).lower()]
    if exact:
        matches = exact
    if raw and not matches:
        if all(_is_cancelled(ev) for ev in raw):
            return [], ("That event is already cancelled, so "
                        "there is nothing to change.")
        return [], ("You declined that event, so there is "
                    "nothing to change.")
    if not report.get("complete"):
        return [], ("I couldn't read all of that calendar, so "
                    "I cannot be sure which event you mean - "
                    "nothing was changed. Try again.")
    return matches, ""


def _not_found_line(event, date) -> str:
    title = _clean_line(event, 120)
    if date:
        return (f"I couldn't find \"{title}\" on "
                f"{_clean_line(date, 40)} on your calendar.")
    return (f"I couldn't find \"{title}\" on your calendar "
            "in the next 7 days - give me the day if it is "
            "further out.")


def _ambiguous_line(matches) -> str:
    lines = "\n".join(
        f"\u2022 {_describe_raw_event(ev)}" for ev in matches[:5])
    series = {str(ev.get("recurringEventId") or "")
              for ev in matches if isinstance(ev, dict)}
    note = ""
    if len(series) == 1 and "" not in series:
        note = (" These are occurrences of one repeating "
                "series; name the day for a single occurrence, "
                "or change the whole series in Google Calendar.")
    return (f"That matches {len(matches)} events - which one?"
            f"{note}\n{lines}")


def _describe_raw_event(event: dict) -> str:
    """\"Dentist, 23 Nov 15:00–16:00\" for a raw Google event."""
    title = _clean_line(event.get("summary")) or "(untitled event)"
    parsed = _event_start(event)
    if parsed is None:
        return title
    kind, begin, finish = parsed
    if kind == "allday":
        return f"{title}, {begin.isoformat()} (all day)"
    if finish is None:
        return f"{title}, {begin:%d %b %H:%M}"
    return f"{title}, {begin:%d %b %H:%M}–{finish:%H:%M}"


def _get_event(svc, calendar_id: str, event_id: str):
    """One event by id, or None when Google says it is gone
    (404) or the fetch fails. The 404 is the proof a delete
    took — it is a return value here, never a raise."""
    try:
        return svc.events().get(
            calendarId=(calendar_id or "primary").strip() or "primary",
            eventId=event_id).execute()
    except Exception as e:  # noqa: BLE001
        status = getattr(getattr(e, "resp", None), "status", None)
        if status == 404 or "404" in str(e):
            return None
        return {"__fetch_error__": _short(e)}


def _is_attendee_copy(target: dict, calendar_id: str, svc=None) -> bool:
    cid = (calendar_id or "primary").strip() or "primary"
    on_primary = cid == "primary"
    if cid != "primary":
        if svc is None:
            return False
        _ids, primary_id, complete = _calendar_ids(svc)
        if cid != primary_id and complete:
            return False
        on_primary = cid == primary_id or not complete
    organizer = target.get("organizer") if isinstance(target, dict) \
        else None
    if not isinstance(organizer, dict):
        return False
    if _flag_false(organizer.get("self")):
        return True
    if _flag_true(organizer.get("self")):
        return False
    return (organizer.get("self") is None
            and isinstance(organizer.get("email"), str)
            and bool(organizer["email"].strip())
            and on_primary)


def _guest_kwargs(target: dict) -> dict:
    if isinstance(target, dict) \
            and isinstance(target.get("attendees"), (list, tuple)) \
            and any(isinstance(a, dict)
                    and isinstance(a.get("email"), str)
                    and a["email"].strip()
                    and not _flag_true(a.get("self"))
                    for a in target["attendees"]):
        return {"sendUpdates": "all"}
    return {}



def _is_ambiguous_write_error(exc) -> bool:
    status = getattr(getattr(exc, "resp", None), "status", None)
    if status is not None:
        return False
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    text = str(exc).lower()
    return any(marker in text for marker in (
        "timeout", "timed out", "connection reset",
        "connection aborted", "eof occurred", "broken pipe"))


def _conflict_since_read(svc, calendar_id: str, target: dict):
    stamp = str(target.get("updated") or "")
    etag = str(target.get("etag") or "")
    if not stamp and not etag:
        return None
    eid = str(target.get("id") or "")
    if not eid:
        return None
    current = _get_event(svc, calendar_id, eid)
    if current is None:
        return ("That event is already gone - it was deleted "
                "after I read it, so nothing was changed.")
    if isinstance(current, dict) and current.get("__fetch_error__"):
        return ("I couldn't re-check that event before changing "
                f"it ({current['__fetch_error__']}), so nothing "
                "was changed - try again.")
    if not isinstance(current, dict):
        return None
    if stamp and str(current.get("updated") or "") != stamp:
        return ("That event changed after I read it - it now "
                f"reads {_describe_raw_event(current)}. Nothing "
                "was changed; ask again and I will act on the "
                "current version.")
    if etag and str(current.get("etag") or "") not in ("", etag):
        return ("That event changed after I read it - it now "
                f"reads {_describe_raw_event(current)}. Nothing "
                "was changed; ask again and I will act on the "
                "current version.")
    return None


def _instance_note(target: dict) -> str:
    if isinstance(target, dict) and target.get("recurringEventId"):
        return (" That was one occurrence of a repeating event; "
                "the rest of the series is unchanged.")
    return ""


def _write_scope_refusal(target: dict, allow_declined: bool = False):
    if not isinstance(target, dict):
        return None
    if _is_cancelled(target):
        return ("That event is already cancelled, so there is "
                "nothing to change.")
    if target.get("recurrence") and not target.get("recurringEventId"):
        return ("That is a whole repeating series, and I only "
                "change one occurrence at a time - name the "
                "event and the day for a single occurrence, or "
                "change the whole series in Google Calendar.")
    if not allow_declined and _is_self_declined(target):
        return ("You declined that event, so there is nothing "
                "to change.")
    return None


def _bad_text_args(*values) -> bool:
    return any(value is not None and not isinstance(value, str)
               for value in values)


def cancel_event(event: str = "", date: str = "", event_id: str = "",
                 calendar_id: str = "primary") -> str:
    """Cancels one calendar event, by id or by title (+ date).
    Confirm-gated at the funnel (like create_calendar_event) and
    never in a plan's never-ask set. Every failure is an
    _outcome.failed — a plain string would be read as success by
    the receipts while nothing was cancelled (F-F501). The delete
    is verified by re-read: the event must be gone (a GET that
    404s) before the success line names it (A5-sysreadback)."""
    from . import tool_outcome as _outcome  # R1b: seam wiring
    if _bad_text_args(event, date, event_id, calendar_id):
        return _outcome.failed(
            "The event, day and calendar need to be text.",
            "bad argument shape")
    if not (event or "").strip() and not (event_id or "").strip():
        return _outcome.failed(
            "Which event should I cancel? Give me its title "
            "(and the day, if it could be more than one).",
            "no event named")
    svc, failure = _write_service_or_failure(
        "calendar", "your calendar", CALENDAR_EVENTS_SCOPE,
        "cancelling events")
    if svc is None:
        return _outcome.failed(failure, "calendar service unavailable")
    cid = (calendar_id or "primary").strip() or "primary"
    if (event_id or "").strip():
        found = _get_event(svc, cid, event_id.strip())
        if found is None:
            return _outcome.failed(
                "That event is already gone — nothing to cancel.",
                "event not found")
        if isinstance(found, dict) and found.get("__fetch_error__"):
            return _outcome.failed(
                f"Couldn't check that event just now "
                f"({found['__fetch_error__']}).",
                "event fetch failed")
        target, title = found, _describe_raw_event(found)
    else:
        matches, walk_failure = _resolve_event(
            svc, event, date, cid, include_declined=True)
        if walk_failure:
            return _outcome.failed(walk_failure, "calendar read failed")
        if not matches:
            return _outcome.failed(
                _not_found_line(event, date), "event not found")
        if len(matches) > 1:
            return _outcome.failed(
                _ambiguous_line(matches), "ambiguous event")
        target = matches[0]
        title = _describe_raw_event(target)
    eid = str(target.get("id") or "")
    if not eid:
        return _outcome.failed(
            "That event has no id I can cancel by — try it from "
            "the calendar itself.",
            "event has no id")
    refusal = _write_scope_refusal(target, allow_declined=True)
    if refusal is not None:
        return _outcome.failed(refusal, "event scope refused")
    conflict = _conflict_since_read(svc, cid, target)
    if conflict is not None:
        return _outcome.failed(conflict, "event changed since read")
    if _is_attendee_copy(target, cid, svc):
        if _self_response(target) == "declined":
            return (f"Already declined - {title}. The "
                    "organizer's event is unchanged.")
        attendees = []
        for attendee in target.get("attendees") or []:
            if isinstance(attendee, dict):
                entry = dict(attendee)
                if _flag_true(entry.get("self")):
                    entry["responseStatus"] = "declined"
                attendees.append(entry)
        if not any(_flag_true(a.get("self")) for a in attendees):
            return _outcome.failed(
                "That invite is on your calendar but carries "
                "no reply slot for you, so I cannot decline "
                "it here - decline it in Google Calendar.",
                "no self attendee")
        try:
            svc.events().patch(
                calendarId=cid, eventId=eid,
                body={"attendees": attendees},
                sendUpdates="all").execute()
        except Exception as e:  # noqa: BLE001
            if _is_scope_error(e):
                return _outcome.failed(
                    _scope_missing_message("cancelling events"),
                    "scope missing")
            if not _is_ambiguous_write_error(e):
                return _outcome.failed(
                    f"Couldn't decline that invite just now "
                    f"({_short(e)}).", "decline failed")
        after = _get_event(svc, cid, eid)
        if not isinstance(after, dict) \
                or after.get("__fetch_error__") \
                or _self_response(after) != "declined":
            return _outcome.unverified(
                "I couldn't verify the decline took - check "
                "the calendar before asking again.",
                "decline unverified")
        return (f"Declined - {title}. That removes it from "
                "your day; the organizer's event itself is "
                "unchanged." + _instance_note(target))
    try:
        svc.events().delete(calendarId=cid, eventId=eid,
                            **_guest_kwargs(target)).execute()
    except Exception as e:  # noqa: BLE001
        if _is_scope_error(e):
            return _outcome.failed(
                _scope_missing_message("cancelling events"),
                "scope missing")
        if not _is_ambiguous_write_error(e):
            return _outcome.failed(
                f"Couldn't cancel that event just now ({_short(e)}).",
                "delete failed")
    gone = _get_event(svc, cid, eid)
    if gone is not None and not _is_cancelled(gone):
        if isinstance(gone, dict) and gone.get("__fetch_error__"):
            return _outcome.unverified(
                f"I couldn't verify whether the cancel took "
                f"({gone['__fetch_error__']}) - check the "
                "calendar before asking again.",
                "cancel unverified")
        return _outcome.failed(
            "The cancel didn't take — the event is still there.",
            "cancel unverified")
    return f"Cancelled — {title}." + _instance_note(target)


def reschedule_event(event: str = "", date: str = "", event_id: str = "",
                     new_start: str = "", new_end: str = "",
                     calendar_id: str = "primary") -> str:
    """Moves one calendar event to a new time, by id or by title
    (+ date). With no new_end the whole event shifts by the same
    amount as new_start. Confirm-gated at the funnel (like
    create_calendar_event) and never in a plan's never-ask set.
    Every failure is an _outcome.failed (F-F501). The move is
    verified by re-read: a GET after the patch must show the new
    times before the success line names them (A5-sysreadback).
    An all-day event moves by date only — a timed move for one
    is refused honestly."""
    from . import tool_outcome as _outcome  # R1b: seam wiring
    if _bad_text_args(event, date, event_id, new_start, new_end,
                      calendar_id):
        return _outcome.failed(
            "The event, day, new times and calendar need to "
            "be text.", "bad argument shape")
    if not (event or "").strip() and not (event_id or "").strip():
        return _outcome.failed(
            "Which event should I move? Give me its title "
            "(and the day, if it could be more than one).",
            "no event named")
    begin = _parse_event_dt(new_start or "")
    if begin is None:
        return _outcome.failed(
            "I couldn't understand the new start — give it as an "
            "ISO time, like 2026-11-23T17:00:00.",
            "new start unparseable")
    for value, label in ((new_start, "new start"),
                         (new_end, "new end")):
        refusal = _wall_clock_refusal(value, label) if value else ""
        if refusal:
            return _outcome.failed(refusal, "wall clock time")
    finish = _parse_event_dt(new_end or "") if new_end else None
    if new_end and finish is None:
        return _outcome.failed(
            "I couldn't understand the new end — give it as an "
            "ISO time, like 2026-11-23T18:00:00.",
            "new end unparseable")
    svc, failure = _write_service_or_failure(
        "calendar", "your calendar", CALENDAR_EVENTS_SCOPE,
        "moving events")
    if svc is None:
        return _outcome.failed(failure, "calendar service unavailable")
    cid = (calendar_id or "primary").strip() or "primary"
    if (event_id or "").strip():
        found = _get_event(svc, cid, event_id.strip())
        if found is None:
            return _outcome.failed(
                "That event is already gone — nothing to move.",
                "event not found")
        if isinstance(found, dict) and found.get("__fetch_error__"):
            return _outcome.failed(
                f"Couldn't check that event just now "
                f"({found['__fetch_error__']}).",
                "event fetch failed")
        target = found
    else:
        matches, walk_failure = _resolve_event(svc, event, date, cid)
        if walk_failure:
            return _outcome.failed(walk_failure, "calendar read failed")
        if not matches:
            return _outcome.failed(
                _not_found_line(event, date), "event not found")
        if len(matches) > 1:
            return _outcome.failed(
                _ambiguous_line(matches), "ambiguous event")
        target = matches[0]
    eid = str(target.get("id") or "")
    if not eid:
        return _outcome.failed(
            "That event has no id I can move by — try it from "
            "the calendar itself.",
            "event has no id")
    refusal = _write_scope_refusal(target)
    if refusal is not None:
        return _outcome.failed(refusal, "event scope refused")
    if _is_attendee_copy(target, cid, svc):
        return _outcome.failed(
            "That is someone else's invite - only the "
            "organizer can change it. I can decline it for "
            "you, or you can ask the organizer.",
            "attendee copy")
    conflict = _conflict_since_read(svc, cid, target)
    if conflict is not None:
        return _outcome.failed(conflict, "event changed since read")
    old = _describe_raw_event(target)
    parsed = _event_start(target)
    if parsed is not None and parsed[0] == "allday":
        if new_end or ":" in (new_start or "")[10:]:
            return _outcome.failed(
                "That's an all-day event — move it by date "
                f"({parsed[1].isoformat()}), not by time.",
                "all-day event needs a date")
        new_day = _parse_day(new_start)
        if new_day is None:
            return _outcome.failed(
                "I couldn't understand the new date — give it as "
                "2026-11-24.",
                "new date unparseable")
        span = parsed[2] - parsed[1] if parsed[2] is not None \
            else datetime.timedelta(days=1)
        if span < datetime.timedelta(days=1):
            span = datetime.timedelta(days=1)
        if new_day > datetime.date.max - span:
            return _outcome.failed(
                "That date is too far ahead to move the event to.",
                "new date too far")
        body = {"start": {"date": new_day.isoformat()},
                "end": {"date": (new_day + span).isoformat()}}
        # want[0] is a date here, matching what _event_start
        # returns for an all-day event — an isoformat string
        # would never equal it and every all-day move would
        # fail verification after landing.
        want = (new_day, new_day + span)
    else:
        if _is_date_only(new_start) or _is_date_only(new_end):
            return _outcome.failed(
                "That is a timed event - give the new time as "
                "well as the day, like 2026-11-23T17:00:00.",
                "timed event needs a time")
        if finish is None:
            if parsed is not None:
                _kind, old_begin, old_finish = parsed
                if old_begin is not None and old_finish is not None:
                    finish = begin + (old_finish - old_begin)
                else:
                    finish = begin + datetime.timedelta(hours=1)
            else:
                # The old event carries nothing parseable — move
                # it as a one-hour block at the new start.
                finish = begin + datetime.timedelta(hours=1)
        if finish is not None and finish <= begin:
            return _outcome.failed(
                "That move would end before it starts — check the "
                "new times.",
                "new end before new start")
        body = {"start": {"dateTime": begin.isoformat()},
                "end": {"dateTime": finish.isoformat()}}
        want = (begin, finish)
    try:
        svc.events().patch(
            calendarId=cid, eventId=eid, body=body,
            **_guest_kwargs(target)).execute()
    except Exception as e:  # noqa: BLE001
        if _is_scope_error(e):
            return _outcome.failed(
                _scope_missing_message("moving events"),
                "scope missing")
        if not _is_ambiguous_write_error(e):
            return _outcome.failed(
                f"Couldn't move that event just now ({_short(e)}).",
                "move failed")
    moved = _get_event(svc, cid, eid)
    if moved is None:
        return _outcome.unverified(
            "I couldn't verify the move - the event is gone "
            "now. Check the calendar.",
            "move unverified")
    if isinstance(moved, dict) and moved.get("__fetch_error__"):
        return _outcome.unverified(
            f"I couldn't verify whether the move took "
            f"({moved['__fetch_error__']}) - check the "
            "calendar before asking again.",
            "move unverified")
    check = _event_start(moved)
    if check is None:
        return _outcome.unverified(
            "I couldn't read the event's time back to verify "
            "the move - check the calendar.",
            "move unverified")
    if check[0] == "allday":
        if check[1] != want[0] or (
                check[2] is not None and check[2] != want[1]):
            return _outcome.failed(
                "The move didn't take — the event is still on the "
                "old day.",
                "move unverified")
        new_label = f"{check[1].isoformat()} (all day)"
    else:
        if check[1] != want[0] or check[2] != want[1]:
            return _outcome.failed(
                "The move didn't take — the event is still at the "
                "old time.",
                "move unverified")
        new_label = (f"{check[1]:%d %b %H:%M}–{check[2]:%H:%M}"
                     if check[2] is not None
                     else f"{check[1]:%d %b %H:%M}")
    past_note = ""
    if check[0] == "timed" and check[2] is not None and check[2] \
            <= datetime.datetime.now(_local_tz()):
        past_note = " Note: that time is already past."
    elif check[0] == "allday" and check[1] \
            < datetime.datetime.now(_local_tz()).date():
        past_note = " Note: that day is already past."
    return (f"Moved — {old} to {new_label}." + past_note
            + _instance_note(target))

def update_calendar_event(event: str = "", date: str = "",
                          event_id: str = "", title: str | None = None,
                          description: str | None = None,
                          location: str | None = None,
                          calendar_id: str = "primary") -> str:
    """Edits one calendar event's title, description or location,
    by id or by title (+ date). Moving it to a new time is
    reschedule_calendar_event's job — this one edits the details
    (W-46). Confirm-gated at the funnel (like create_calendar_event)
    and never in a plan's never-ask set. Every failure is an
    _outcome.failed — a plain string would be read as success by
    the receipts while nothing changed (F-F501). The edit is
    verified by re-read: a GET after the patch must show the new
    values before the success line names them (A5-sysreadback).
    A field passed as None is left alone; an empty string clears
    that field (description/location only — an empty title is
    refused, an event needs a title)."""
    from . import tool_outcome as _outcome  # R1b: seam wiring
    if _bad_text_args(event, date, event_id, title, description,
                      location, calendar_id):
        return _outcome.failed(
            "The event, day, new details and calendar need to "
            "be text.", "bad argument shape")
    if not (event or "").strip() and not (event_id or "").strip():
        return _outcome.failed(
            "Which event should I change? Give me its title "
            "(and the day, if it could be more than one).",
            "no event named")
    body: dict = {}
    if title is not None:
        new_title = (title or "").strip()
        if not new_title:
            return _outcome.failed(
                "The event needs a title - an empty title would "
                "leave it untitled.",
                "empty title")
        if len(new_title) > 500 or "\n" in new_title \
                or "\r" in new_title or _has_hidden_text(new_title):
            return _outcome.failed(
                "That title is too long or spans lines - give "
                "a short one-line title.", "bad title")
        body["summary"] = new_title
    if description is not None:
        if len(description or "") > 8000 \
                or _has_hidden_text(description):
            return _outcome.failed(
                "That description is too long to put on an "
                "event.", "description too long")
        body["description"] = description or ""
    if location is not None:
        if len(location or "") > 500 or "\n" in (location or "") \
                or "\r" in (location or "") \
                or _has_hidden_text(location):
            return _outcome.failed(
                "That location is too long or spans lines - "
                "give a short one-line location.",
                "bad location")
        body["location"] = location or ""
    if not body:
        return _outcome.failed(
            "What should I change — a new title, description or "
            "location? Nothing to change was given.",
            "nothing to change")
    svc, failure = _write_service_or_failure(
        "calendar", "your calendar", CALENDAR_EVENTS_SCOPE,
        "editing events")
    if svc is None:
        return _outcome.failed(failure, "calendar service unavailable")
    cid = (calendar_id or "primary").strip() or "primary"
    if (event_id or "").strip():
        found = _get_event(svc, cid, event_id.strip())
        if found is None:
            return _outcome.failed(
                "That event is already gone — nothing to change.",
                "event not found")
        if isinstance(found, dict) and found.get("__fetch_error__"):
            return _outcome.failed(
                f"Couldn't check that event just now "
                f"({found['__fetch_error__']}).",
                "event fetch failed")
        target = found
    else:
        matches, walk_failure = _resolve_event(svc, event, date, cid)
        if walk_failure:
            return _outcome.failed(walk_failure, "calendar read failed")
        if not matches:
            return _outcome.failed(
                _not_found_line(event, date), "event not found")
        if len(matches) > 1:
            return _outcome.failed(
                _ambiguous_line(matches), "ambiguous event")
        target = matches[0]
    eid = str(target.get("id") or "")
    if not eid:
        return _outcome.failed(
            "That event has no id I can change by — try it from "
            "the calendar itself.",
            "event has no id")
    refusal = _write_scope_refusal(target)
    if refusal is not None:
        return _outcome.failed(refusal, "event scope refused")
    if _is_attendee_copy(target, cid, svc):
        return _outcome.failed(
            "That is someone else's invite - only the "
            "organizer can change it. I can decline it for "
            "you, or you can ask the organizer.",
            "attendee copy")
    conflict = _conflict_since_read(svc, cid, target)
    if conflict is not None:
        return _outcome.failed(conflict, "event changed since read")
    try:
        svc.events().patch(
            calendarId=cid, eventId=eid, body=body,
            **_guest_kwargs(target)).execute()
    except Exception as e:  # noqa: BLE001
        if _is_scope_error(e):
            return _outcome.failed(
                _scope_missing_message("editing events"),
                "scope missing")
        if not _is_ambiguous_write_error(e):
            return _outcome.failed(
                f"Couldn't change that event just now ({_short(e)}).",
                "edit failed")
    changed = _get_event(svc, cid, eid)
    if changed is None:
        return _outcome.unverified(
            "I couldn't verify the edit - the event is gone "
            "now. Check the calendar.",
            "edit unverified")
    if isinstance(changed, dict) and changed.get("__fetch_error__"):
        return _outcome.unverified(
            f"I couldn't verify whether the edit took "
            f"({changed['__fetch_error__']}) - check the "
            "calendar before asking again.",
            "edit unverified")
    for key, want in (("summary", body.get("summary")),
                      ("description", body.get("description")),
                      ("location", body.get("location"))):
        if want is None:
            continue
        got = (changed.get(key) or "")
        if str(got) != str(want):
            return _outcome.failed(
                "The edit didn't take — the event still reads the "
                "old details.",
                "edit unverified")
    return (f"Changed — {_describe_raw_event(changed)}."
            + _instance_note(target))
