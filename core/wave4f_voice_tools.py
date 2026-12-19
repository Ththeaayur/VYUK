"""Wave 4f voice tools (wiring-fix plan §3, rows W-07–W-94 tail).

The long tail: independent one-liners plus the blind-spot
libraries, each given its voice path here (or, for W-39 /
W-90 / W-91, closed by owner decision in the gate — no tool
is built for those rows).

Row map (tool — row):
  run_day                 W-08  "Run my day"
  daily_nudge             W-14  daily-nudge enrolment by voice
  caption_photos          W-28  Tier 2 photo captioner
  find_photo_by_caption   W-28  search by caption
  forget_photos           W-29  delete the photo index
  set_autostart           W-38  "Start VYUK when I turn on my PC"
  watch_folder            W-40  live folder watch (arm / stop)
  check_watched_folders   W-40  what arrived in watched folders
  forget_fact             W-41  "Forget that I like coffee"
  on_this_day             W-42  "What happened on this day last year?"
  review_learned          W-43  "What have you learned about me?"
  how_do_i_know           W-48  people graph, read
  remember_connection     W-48  people graph, user-stated entry
  add_bookmark            W-52  (registered in
                          core/desktop/browser_history.py — the
                          module that owns the bookmarks file)
  grant_site              W-53  "Yes, grant it"
  download_update         W-55  download + stage the update
  rollback_update         W-55  roll back to the previous build
                          ("Check for updates" is Wave 4c's
                          check_for_updates, reused, not rebuilt)
  run_doctor              W-56  "Run the doctor"
  calibrate_microphone    W-92  "Calibrate my microphone"
  my_itinerary            W-93  itinerary from email
  what_changed_about_me   W-94  relational-memory READ surface only
                          (D-94: turning-points ledger +
                          preference evolution; no voice write)

Shapes chosen for the plan's open questions (recorded here,
as the plan asks):
  W-08 run_day: a SINGLE run_day tool, not a routine. The day's
    plan is not a saved routine — it is composed live from the
    morning briefing, today's reminders, today's routines and
    the next calendar events, each leg run through the existing
    production function. A failed leg is recorded and the day
    continues (the test_day_in_the_life_proof pattern); the
    summary never claims a failed leg.
  W-40 folder watch: a WATCHER SERVICE (FolderWatchService in
    core/desktop/folder_watch.py — one process-wide FolderWatch
    + the armed-folders store) PLUS a scheduled-agents poll job
    (kind "folder_watch", hourly) that drains the service and
    speaks new arrivals. The service is the driver; the job is
    the delivery. check_watched_folders drains on demand
    between polls.
  W-48 people graph: MANUAL user-stated entry only. The module's
    hard rule (no inferred edges — never from co-attendance,
    message frequency, shared surname or photo co-occurrence)
    rules out the contacts-import / calendar-attendees /
    message-history seams: every one of them would manufacture
    edges the user never stated. remember_connection stores
    only what the owner states, with provenance
    "user_stated <date>"; how_do_i_know reads the graph back.
"""

from __future__ import annotations

import datetime
import re

#: Test seams (the Phase 20 _PHASE20_INJECT pattern): tests
#: supply callables here for the pieces that cannot run on a
#: Linux CI box (no Windows registry, no microphone). Production
#: leaves this empty.
#:   "set_autostart": fn(enabled: bool) -> str
#:   "capture_rms": fn(seconds: float) -> list[float]
#:   "nudge_store_path": Path — the daily-nudge store for tests
#:   (the production store is tree-root data/, not DATA_DIR)
_WAVE4F_INJECT: dict = {}


def _memory_store():
    """The live memory store (lazy import — tests replace the
    singleton on core.memory.memory, and this re-reads it)."""
    from .memory.memory import memory_store

    return memory_store


# ---------------------------------------------------------------------------
# W-08 — run my day
# ---------------------------------------------------------------------------

def _run_day_briefing() -> str:
    from .morning_briefing import get_morning_briefing

    return get_morning_briefing()


def _run_day_reminders() -> list[dict]:
    from .scheduler import scheduler

    return scheduler.get_all_reminders()


def _run_day_routines() -> tuple[list[dict], str | None]:
    from .scheduled_agents import _collect_routines

    return _collect_routines()


def _run_day_calendar() -> list[dict]:
    from .google_services_calendar import next_events

    return next_events(within_hours=24)


def run_day() -> str:
    """\"Run my day\" — the day's plan, run leg by leg in order:
    the morning briefing, today's reminders, today's routines,
    the next calendar events. A leg that fails is recorded and
    the day continues to the next leg — the summary never claims
    a failed leg. Never raises."""
    today = datetime.datetime.now().astimezone().date()
    legs: list[str] = []
    failed: list[str] = []
    try:
        briefing = _run_day_briefing()
        legs.append("Briefing:\n%s" % (briefing or "").strip())
    except Exception as exc:  # noqa: BLE001 — a failed leg is evidence
        failed.append("briefing (%s)" % exc)
        legs.append("Briefing: I couldn't read the briefing just now.")
    try:
        due = []
        for reminder in _run_day_reminders() or []:
            if not isinstance(reminder, dict) or reminder.get("fired"):
                continue
            fire_at = str(reminder.get("fire_at") or "")
            try:
                when = datetime.datetime.strptime(
                    fire_at[:16], "%Y-%m-%d %H:%M").date()
            except (TypeError, ValueError):
                when = None
            if when is None or when <= today:
                due.append(reminder)
        if due:
            lines = ["Reminders due today:"]
            for reminder in due[:10]:
                lines.append("- %s (%s)" % (
                    reminder.get("label") or reminder.get("message") or "?",
                    reminder.get("fire_at") or ""))
            legs.append("\n".join(lines))
        else:
            legs.append("Reminders due today: none.")
    except Exception as exc:  # noqa: BLE001
        failed.append("reminders (%s)" % exc)
        legs.append("Reminders: I couldn't read them just now.")
    try:
        routines, routines_error = _run_day_routines()
        if routines_error:
            raise RuntimeError(routines_error)
        due_routines = []
        for routine in routines or []:
            nxt = str((routine or {}).get("next_run") or "")
            try:
                when = datetime.datetime.strptime(
                    nxt[:16], "%Y-%m-%d %H:%M").date()
            except (TypeError, ValueError):
                when = None
            if when is not None and when <= today:
                due_routines.append(routine)
        if due_routines:
            lines = ["Routines due today:"]
            for routine in due_routines[:10]:
                lines.append("- %s (next %s)" % (
                    routine.get("name") or "?",
                    routine.get("next_run") or ""))
            legs.append("\n".join(lines))
        else:
            legs.append("Routines due today: none.")
    except Exception as exc:  # noqa: BLE001
        failed.append("routines (%s)" % exc)
        legs.append("Routines: I couldn't read them just now.")
    try:
        events = _run_day_calendar() or []
        if events:
            lines = ["Next up:"]
            for event in events[:5]:
                start = event.get("start")
                when = ""
                if isinstance(start, datetime.datetime):
                    when = start.strftime("%H:%M")
                elif start:
                    when = str(start)
                lines.append("- %s%s%s" % (
                    event.get("title") or "?",
                    (" at " + when) if when else "",
                    (" (%s)" % event.get("location"))
                    if event.get("location") else ""))
            legs.append("\n".join(lines))
        else:
            legs.append("Next up: nothing in the next 24 hours — or "
                        "the calendar isn't connected; the briefing "
                        "above says which.")
    except Exception as exc:  # noqa: BLE001
        failed.append("calendar (%s)" % exc)
        legs.append("Calendar: I couldn't read it just now.")
    out = ["Here's your day:"] + legs
    if failed:
        out.append("I couldn't run: %s — the rest of the day ran."
                   % ", ".join(failed))
    else:
        out.append("That's the day — briefing, reminders, routines "
                   "and what's next.")
    return "\n\n".join(out)


# ---------------------------------------------------------------------------
# W-14 — daily-nudge enrolment by voice
# ---------------------------------------------------------------------------

def _nudge_store():
    from .daily_count import DailyCountStore

    path = _WAVE4F_INJECT.get("nudge_store_path")
    return DailyCountStore(store_path=path) if path is not None \
        else DailyCountStore()


def daily_nudge(action: str = "status", time: str = "") -> str:
    """The daily nudge, by voice: enrol ('remind me to stretch
    every day'), opt out, or check the enrolment. Enrolment is
    the on-demand opt-in (accept_offer + ensure_nudge_job — the
    same two calls the Settings surface makes); the
    first-voice-task precondition belongs to the OFFER, not to
    enrolment. ``time`` is "HH:MM" (default 7am). Never raises."""
    from . import daily_count as _dc

    action = str(action or "status").strip().lower()
    if action not in ("enrol", "opt_out", "status"):
        return ("Enrol, opt out, or status — tell me which one for "
                "the daily nudge.")
    store = _nudge_store()
    if action == "status":
        state = store.read()
        if not state.get("opted_in"):
            return ("The daily nudge is off — say 'remind me to "
                    "stretch every day' to turn it on.")
        return ("The daily nudge is on, at %s."
                % (state.get("nudge_time") or _dc.DEFAULT_NUDGE_TIME))
    if action == "opt_out":
        try:
            _dc.set_opt_out(store=store)
        except Exception as exc:  # noqa: BLE001
            return "I couldn't turn the daily nudge off just now (%s)." % exc
        return "The daily nudge is off — I won't remind you again."
    when = str(time or "").strip() or _dc.DEFAULT_NUDGE_TIME
    try:
        _dc.accept_offer(store=store, time=when)
    except ValueError:
        return (f"{when!r} isn't a time I can set the nudge to — "
                "tell me a time like 07:00 or 8 am.")
    except Exception as exc:  # noqa: BLE001
        return "I couldn't enrol the daily nudge just now (%s)." % exc
    try:
        ensured = _dc.ensure_nudge_job(store=store)
    except Exception as exc:  # noqa: BLE001
        return ("You're opted in for the daily nudge, but I couldn't "
                f"schedule it just now ({exc}) — say so and I'll try "
                "again.")
    if not isinstance(ensured, dict) or not ensured.get("ok"):
        reason = ""
        if isinstance(ensured, dict):
            reason = str(ensured.get("reason") or "")
        if "already set up" in reason:
            return ("The daily nudge is already on — same time, same "
                    "reminder. Nothing changed.")
        return ("You're opted in for the daily nudge, but I couldn't "
                "schedule it%s — say so and I'll try again."
                % (": " + reason if reason else ""))
    return ("Done — I'll nudge you every day at %s."
            % (store.read().get("nudge_time")
               or _dc.DEFAULT_NUDGE_TIME))


# ---------------------------------------------------------------------------
# W-28 — Tier 2 photo captions
# ---------------------------------------------------------------------------

def caption_photos(folders: str = "", limit: int = 10) -> str:
    """Caption the indexed photos that have none yet (W-28).
    The captioner (core/disk_index.py:caption_photos) runs the
    Phase 17 vision seam over each photo and stores the caption
    locally — nothing is uploaded. Never raises."""
    from .disk_index import caption_photos as _caption

    try:
        return _caption(folders or "", limit=limit)
    except Exception as exc:  # noqa: BLE001
        return "I couldn't caption your photos just now (%s)." % exc


def find_photo_by_caption(query: str = "", limit: int = 10) -> str:
    """\"Find the photo with cake\" — the photo, found by its
    stored caption (W-28). A photo with no caption cannot match;
    the answer says so and points at captioning first. Never
    raises."""
    from .disk_index import search_photos_by_caption as _search

    if not str(query or "").strip():
        return "Give me a word from the photo's caption — like 'cake'."
    try:
        found = _search(query, limit=limit)
    except Exception as exc:  # noqa: BLE001
        return "I couldn't search your photos just now (%s)." % exc
    if not isinstance(found, dict) or not found.get("available"):
        reason = ""
        if isinstance(found, dict):
            reason = str(found.get("reason") or "")
        return reason or ("No photos are indexed yet — index a photo "
                          "folder first.")
    results = found.get("results") or []
    if not results:
        if found.get("reason"):
            return str(found["reason"])
        return ("I checked %d indexed photo(s) and found none whose "
                "caption mentions %r."
                % (found.get("checked") or 0, query.strip()))
    lines = ["Found %d photo(s) whose caption mentions %r:"
             % (len(results), query.strip())]
    for photo in results[:10]:
        taken = photo.get("taken_at")
        when = ""
        if isinstance(taken, datetime.datetime):
            when = taken.strftime("%d %B %Y")
        elif taken:
            when = str(taken)
        lines.append("- %s%s — %s" % (
            photo.get("name") or photo.get("path") or "?",
            (" (taken %s)" % when) if when else "",
            photo.get("caption") or ""))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# W-29 — delete the photo index
# ---------------------------------------------------------------------------

def forget_photos() -> str:
    """\"Forget my photos\" (W-29). The funnel's confirm gate
    already asked — this handler runs the confirmed drop
    (core/file_qa.py:forget_photos, confirm=True): the whole
    photo index goes, the photo files stay where they are.
    Never raises."""
    from .file_qa import forget_photos as _forget

    try:
        return _forget(confirm=True)
    except Exception as exc:  # noqa: BLE001
        return "I couldn't forget the photo index just now (%s)." % exc


# ---------------------------------------------------------------------------
# W-38 — auto-start by voice
# ---------------------------------------------------------------------------

def set_autostart(enabled: bool = True) -> str:
    """\"Start VYUK when I turn on my PC\" (W-38): VYUK's own
    auto-start, on or off — the presence.set_autostart the GUI
    Settings switch calls (the startup-program tool explicitly
    excludes it). Never raises."""
    if not isinstance(enabled, bool):
        return ("Auto-start needs a plain yes or no \u2014 "
                "nothing was changed.")
    fn = _WAVE4F_INJECT.get("set_autostart")
    if fn is None:
        from .presence import set_autostart as _set

        fn = _set
    try:
        return fn(enabled)
    except Exception as exc:  # noqa: BLE001
        return "I couldn't change auto-start just now (%s)." % exc


# ---------------------------------------------------------------------------
# W-40 — live folder watch
# ---------------------------------------------------------------------------

def _folder_watch_service():
    from .desktop.folder_watch import get_folder_watch_service

    return get_folder_watch_service()


def watch_folder(folder: str = "", enabled: bool = True) -> str:
    """\"Watch this folder and tell me when a file arrives\"
    (W-40). Arms the folder on the watcher service and ensures
    the hourly poll job that speaks arrivals; enabled=false
    stops watching it (and cancels the poll job when nothing
    is watched any more). The job ensure/cancel is best-effort:
    a failed schedule never un-arms a folder, and the answer
    says so. Never raises."""
    from . import scheduled_agents as _sa

    if not str(folder or "").strip():
        return ("Watch which folder? Give me the folder to watch — "
                "like your Downloads folder.")
    service = _folder_watch_service()
    if not enabled:
        result = service.disarm(folder)
        if not result.get("ok"):
            return ("I couldn't stop watching %s (%s)."
                    % (folder, result.get("reason") or "unknown reason"))
        if not service.list_watched():
            try:
                _sa.cancel_folder_watch_job()
            except Exception:  # noqa: BLE001 — best-effort cancel
                pass
        return ("Stopped watching %s." % result.get("folder") or folder)
    result = service.arm(folder)
    if not result.get("ok"):
        return ("I couldn't watch %s (%s)."
                % (folder, result.get("reason") or "unknown reason"))
    note = ""
    try:
        ensured = _sa.ensure_folder_watch_job()
    except Exception as exc:  # noqa: BLE001 — best-effort schedule
        ensured = {"ok": False, "reason": str(exc)}
    if not isinstance(ensured, dict) or not ensured.get("ok"):
        reason = ""
        if isinstance(ensured, dict):
            reason = str(ensured.get("reason") or "")
        if "already set up" not in reason:
            note = (" The hourly check couldn't be scheduled%s, so "
                    "I'll only tell you when you ask — say "
                    "'anything new in my watched folders?'."
                    % (": " + reason if reason else ""))
    return ("Watching %s — I'll tell you when a file arrives "
            "(checked every hour).%s"
            % (result.get("folder") or folder, note))


def check_watched_folders() -> str:
    """What arrived in the watched folders since the last check
    (W-40): the on-demand drain of the watcher service. Never
    raises."""
    try:
        return _folder_watch_service().check()
    except Exception as exc:  # noqa: BLE001
        return "I couldn't check your watched folders just now (%s)." % exc


# ---------------------------------------------------------------------------
# W-41 — forget a remembered fact
# ---------------------------------------------------------------------------

def forget_fact(fact: str = "") -> str:
    """\"Forget that I like coffee\" (W-41). The funnel's confirm
    gate already asked — this handler deletes every stored fact
    whose key or value mentions the phrase, across the DB, the
    file store and the expired archive, and names what went.
    A later 'What do I like?' no longer says coffee. Partial
    failures are named, never folded into a clean claim.
    Never raises."""
    phrase = str(fact or "").strip()
    if not phrase:
        return "Forget what? Tell me the fact to forget."
    try:
        store = _memory_store()
        from .memory import memory_files as _mf
        from .memory.knowledge import _query_terms
        from .memory.memory import looks_like_credential

        terms = _query_terms(phrase)

        def _matches(row):
            return bool(terms) and all(
                term in (
                    str(row.get("category") or "") + " "
                    + str(row.get("key") or "") + " "
                    + str(row.get("value") or "")).lower()
                for term in terms)

        def _shown(row):
            if looks_like_credential(row.get("key"),
                                     row.get("value")):
                return str(row.get("key") or "a stored credential")
            return str(row.get("value") or row.get("key") or "")

        db_matches = [row for row in (store.get_all_facts() or [])
                      if _matches(row)]
        db_identities = {
            (str(row.get("category") or "").strip().lower(),
             str(row.get("key") or "").strip())
            for row in db_matches}
        file_records, _skipped = _mf.list_facts(base=None)
        file_matches = [
            record for record in file_records
            if _matches(record) and (
                str(record.get("category") or "").strip().lower(),
                str(record.get("key") or "").strip())
            not in db_identities]
        archived_matches = [
            record for record in _mf.list_archived(base=None)
            if _matches(record) and (
                str(record.get("category") or "").strip().lower(),
                str(record.get("key") or "").strip())
            not in db_identities]
    except Exception as exc:
        return "I couldn't look up that fact just now (%s)." % exc
    total = len(db_matches) + len(file_matches) + len(archived_matches)
    if not total:
        return ("I don't have anything stored about %r — nothing "
                "to forget." % phrase)
    forgotten = 0
    failed = 0
    shown = []
    for row in db_matches:
        try:
            if store.delete_fact(int(row.get("id"))):
                forgotten += 1
                shown.append(_shown(row))
            else:
                failed += 1
        except Exception:
            failed += 1
    for record in file_matches + archived_matches:
        try:
            _mf.delete_fact(record.get("category", ""),
                            record.get("key", ""), base=None)
            if _mf.fact_file_exists(record.get("category", ""),
                                    record.get("key", ""),
                                    base=None):
                failed += 1
            else:
                forgotten += 1
                shown.append(_shown(record))
        except Exception:
            failed += 1
    if not forgotten:
        return ("I found %d fact(s) about %r but couldn't forget "
                "them — try again." % (total, phrase))
    named = "; ".join(shown[:3])
    if len(shown) > 3:
        named += "; and %d more" % (len(shown) - 3)
    if forgotten == 1 and not failed:
        return "Forgotten — %s." % (shown[0] or phrase)
    result = ("Forgotten — %d facts about %r: %s."
              % (forgotten, phrase, named))
    if failed:
        result += (" %d matching fact(s) could not be forgotten "
                   "and are still stored." % failed)
    return result


# ---------------------------------------------------------------------------
# W-42 — on this day last year
# ---------------------------------------------------------------------------

def on_this_day(date: str = "") -> str:
    """\"What happened on this day last year?\" (W-42) — the
    milestone log, read for this month-day across earlier years
    (core/memory/on_this_day.py, the same lines the briefing
    card shows). Empty is a normal answer, not an error — most
    days have no firsts. Never raises."""
    from .memory import on_this_day as _otd

    today = datetime.date.today()
    day = today
    text = str(date or "").strip()
    if text and text.lower() not in ("today",):
        try:
            day = datetime.date.fromisoformat(text)
        except ValueError:
            return (f"{text!r} isn't a date I can read — give me a "
                    "date like 2025-12-06, or just ask about today.")
    try:
        events = _otd.read_events()
        lines = _otd.summarise_day(events, today=day)
    except Exception as exc:  # noqa: BLE001
        return "I couldn't read the milestone log just now (%s)." % exc
    if not lines:
        return ("Nothing happened on %s in an earlier year — at "
                "least, nothing VYUK recorded."
                % day.strftime("%d %B"))
    return ("On %s in earlier years:\n- %s"
            % (day.strftime("%d %B"), "\n- ".join(lines)))


# ---------------------------------------------------------------------------
# W-43 — review what VYUK learned about me
# ---------------------------------------------------------------------------

def review_learned(limit: int = 5) -> str:
    """\"What have you learned about me?\" (W-43) — the review
    inbox, spoken: conflicts first, then inferred facts, then
    unseen learned facts, each with its why. Correcting one is
    a voice away: 'forget ...' removes it, 'remember ...' fixes
    it. Never raises."""
    from .memory import review_inbox as _inbox

    try:
        limit = max(1, min(int(limit), 20))
    except (TypeError, ValueError):
        limit = 5
    try:
        rows = _inbox.collect_inbox_rows(_memory_store()) or []
    except Exception as exc:  # noqa: BLE001
        return "I couldn't read what I've learned just now (%s)." % exc
    if not rows:
        return ("Nothing new to review — everything I've learned "
                "about you has been seen already.")
    lines = ["Here's what I've learned about you, newest first — "
             "say 'forget ...' to remove one, or 'remember ...' "
             "to correct it:"]
    for row in rows[:limit]:
        facts = row.get("facts") or []
        for fact in facts[:3]:
            day = str(fact.get("updated_at") or "")[:10]
            lines.append("- %s: %s (%s — %s%s)" % (
                fact.get("key") or "?",
                fact.get("value") or "?",
                row.get("kind") or "?",
                row.get("why") or "",
                ", last updated " + day if day else ""))
    if len(rows) > limit:
        lines.append("... and %d more — ask again to hear them."
                     % (len(rows) - limit))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# W-48 — people graph
# ---------------------------------------------------------------------------

def _people_graph():
    from .social_people_graph import load_default_graph

    return load_default_graph()


def _people_graph_path():
    return _WAVE4F_INJECT.get("people_graph_path")


def how_do_i_know(person: str = "", other_person: str = "") -> str:
    """\"How do I know X?\" (W-48) — the people graph, read back:
    X's connections, or the path from X to another person, with
    mutuals. Only user-stated connections are ever in the graph
    (see remember_connection), so an unknown name is an honest
    'I don't know yet', never an inferred guess. Never raises."""
    name = str(person or "").strip()
    if not name:
        return "How do you know who? Give me a name."
    other = str(other_person or "").strip()
    try:
        from .social_people_graph import load_default_graph

        graph = load_default_graph(_people_graph_path())
    except Exception as exc:  # noqa: BLE001
        return "I couldn't read the people graph just now (%s)." % exc
    if name not in graph.nodes:
        return ("I don't know anyone called %s yet — tell me how "
                "you know them ('remember that %s is ...') and "
                "I'll record it." % (name, name))
    if other:
        if other not in graph.nodes:
            return ("I don't know anyone called %s yet."
                    % other)
        path = graph.shortest_path(name, other)
        if path is None:
            return ("As far as I know, %s and %s aren't connected — "
                    "no path between them in what you've told me."
                    % (name, other))
        steps = []
        for first, second in zip(path, path[1:]):
            edge_types = sorted({e["type"] for e in graph.edges
                                 if {e["a"], e["b"]} == {first, second}})
            steps.append("%s — %s — %s" % (
                first, ", ".join(edge_types) or "connected to", second))
        mutuals = graph.mutuals(name, other)
        line = ("You know %s through %s:\n- %s"
                % (other, name, "\n- ".join(steps)))
        if mutuals:
            line += ("\nYou both know: %s." % ", ".join(mutuals))
        return line
    neighbours = graph.neighbours(name)
    if not neighbours:
        return ("I know the name %s, but nothing about how you know "
                "them yet." % name)
    lines = ["Here's how you know %s:" % name]
    for neighbour, edge_type, _direction in neighbours:
        lines.append("- %s (%s)" % (neighbour, edge_type))
    return "\n".join(lines)


def remember_connection(person_a: str = "", person_b: str = "",
                        relation: str = "") -> str:
    """\"Remember that Priya is my sister\" (W-48) — the one
    population seam the people graph's provenance rule allows:
    MANUAL user-stated entry. The edge is stored with provenance
    "user_stated <date>"; inferred edges are refused by the
    graph itself. Never raises."""
    first = str(person_a or "").strip()
    second = str(person_b or "").strip()
    edge_type = str(relation or "").strip()
    if not first or not second or not edge_type:
        return ("Tell me who, who, and how — like 'Priya is my "
                "sister' (two names and the connection).")
    today = datetime.date.today().isoformat()
    try:
        from .social_people_graph import (
            GraphError, load_default_graph, save_default_graph)

        graph = load_default_graph(_people_graph_path())
        graph.add_edge(first, second, edge_type,
                       "user_stated %s" % today)
        save_default_graph(graph, _people_graph_path())
    except GraphError as exc:
        return "I couldn't record that connection: %s." % exc
    except Exception as exc:  # noqa: BLE001
        return "I couldn't record that connection just now (%s)." % exc
    return ("Recorded — %s is %s's %s."
            % (first, second, edge_type))


# ---------------------------------------------------------------------------
# W-53 — grant a site
# ---------------------------------------------------------------------------

def grant_site(site: str = "") -> str:
    """\"Yes, grant it\" (W-53) — the click-anywhere promise, kept:
    ask the browser for the site (the browser-side grant is what
    chrome.permissions enforces) and store the grant only when
    the browser confirms it. An unconfirmed grant stores nothing
    and says so. Never raises."""
    host = str(site or "").strip()
    if not host:
        return "Grant which site? Give me the site to allow."
    if len(host) > 253:
        return ("I can't grant that - the site name is %d "
                "characters long, and a real site name is at "
                "most 253 characters. Nothing was stored."
                % len(host))
    try:
        from .browser import extension_route as _route

        grants = _route.request_site_grant(host)
    except ValueError as exc:
        return "I can't grant %s: %s." % (host, exc)
    except Exception as exc:  # noqa: BLE001
        return ("I couldn't ask the browser for %s just now "
                "(%s)." % (host, str(exc).strip() or
                           type(exc).__name__))
    if not isinstance(grants, dict) or not grants:
        return ("I asked the browser for %s, but it didn't confirm "
                "the grant — check the VYUK extension is connected "
                "and try again. Nothing was stored." % host)
    return ("Done — %s is granted. I'll try the click again now."
            % host)


# ---------------------------------------------------------------------------
# W-55 — update download / rollback by voice
# (check_for_updates is Wave 4c's tool — reused, not rebuilt)
# ---------------------------------------------------------------------------

def _check_rendering() -> str:
    """The Wave 4c check wording, reused verbatim for the
    'nothing to download' and 'not offered' answers."""
    from .update_voice_tools import check_for_updates as _check

    return _check()


def download_update() -> str:
    """\"Download the update\" (W-55): run the signature-verified
    feed check, then download and stage when an update is
    offered. Nothing is applied — staging runs at the next
    startup. Never raises."""
    try:
        from .health import updater

        result = updater.check()
    except Exception as exc:  # noqa: BLE001
        return "I couldn't check for updates just now (%s)." % exc
    if not isinstance(result, dict):
        return _check_rendering()
    state = result.get("state")
    if state == "available":
        if result.get("applies") is False:
            # U-13 (voice side): the running build is below this
            # version's min_version, so download_and_stage()
            # would refuse it — say the stepping-stone line from
            # the result already fetched (check_for_updates
            # speaks it; passing the result avoids a second
            # feed fetch) and stage nothing.
            from .update_voice_tools import (
                check_for_updates as _check_line)
            return _check_line(result)
        if result.get("manual_install"):
            from .update_voice_tools import (
                check_for_updates as _check_line)
            return _check_line(result)
        try:
            staged = updater.download_and_stage(result)
        except Exception as exc:  # noqa: BLE001
            return ("An update is available but I couldn't download "
                    "it (%s)." % exc)
        if not isinstance(staged, dict):
            return _check_rendering()
        stage_state = staged.get("state")
        if stage_state == "staged":
            return ("Downloaded and staged version %s — it applies "
                    "when VYUK restarts."
                    % (result.get("version") or ""))
        # Updates Phase 3 (4b): the refusal text lives in
        # "message" — the old read of detail/error dropped it
        # for EVERY staging error (low-disk included), so the
        # voice line named no reason at all. Read "message"
        # first, falling back to detail/error.
        detail = (staged.get("message") or staged.get("detail")
                  or staged.get("error") or "")
        if stage_state == "needs_manual":
            return (detail
                    or "This installed copy cannot update itself "
                       "in place. Download the new installer "
                       "and run it to update.")
        if stage_state == "metered_unknown":
            # Speak the engine's honest line verbatim and do NOT
            # auto-confirm: no download has started, and only an
            # explicit "download anyway" may start one (the GUI
            # offers that button; voice has no confirm flow here).
            return (detail
                    or "I couldn't tell if this connection is "
                       "metered, so I haven't started the "
                       "download.")
        if stage_state == "cancelled":
            return (detail
                    or "The update download was cancelled — the "
                       "partial file is kept so you can resume it "
                       "later.")
        return ("An update is available (version %s) but staging "
                "failed%s — nothing changed."
                % (result.get("version") or "",
                   ": " + detail if detail else ""))
    if state == "up_to_date":
        return "You're on the latest version — nothing to download."
    return _check_rendering()


def rollback_update() -> str:
    """\"Roll back the update\" (W-55): roll back to the previous
    build. The restore itself runs at the next startup
    (updater.apply_staged). Never raises.

    Updates Phase 4: the voice request is a user request, so it
    passes reason="user_requested" explicitly — the recorded
    reason then says the user asked, and the spoken line says
    so too, using the engine's own reason sentence."""
    try:
        from .health import updater

        result = updater.rollback_to_previous(
            reason="user_requested")
    except Exception as exc:  # noqa: BLE001
        return "I couldn't roll back just now (%s)." % exc
    if not isinstance(result, dict):
        return "I couldn't roll back just now — the updater gave me no answer."
    state = result.get("state")
    if state == "rollback_pending":
        reason_line = result.get("reason") or ""
        return ("Rolling back to version %s — restart VYUK to "
                "finish it.%s" % (result.get("version") or "",
                                  (" " + reason_line)
                                  if reason_line else ""))
    if state == "none":
        return "There's no previous build to roll back to."
    if state == "needs_manual":
        return (result.get("message")
                or "This installed copy cannot roll back in "
                   "place. Reinstall the version you want by "
                   "hand.")
    detail = result.get("detail") or result.get("error") or ""
    return ("I couldn't roll back%s."
            % (": " + detail if detail else ""))


# ---------------------------------------------------------------------------
# W-56 — Doctor by voice
# ---------------------------------------------------------------------------

#: The default Doctor subset (W-56): every check that is local,
#: fast and side-effect-free. EXCLUDED by design — the tool
#: description says so — check_brain (loads the brain),
#: check_cloud_doors / check_world / check_capability_probes /
#: check_real_chrome / check_mcp_servers / check_home_assistant
#: (network or a real browser), check_microphone / check_mic_drops
#: (live audio), check_piper_voice (synthesis), check_watchers
#: (background services). Any check can still be run by name.
_DOCTOR_DEFAULT_CHECKS = (
    "check_python", "check_layout", "check_process_load",
    "check_deps",
    "check_tool_registry", "check_pack_registrations",
    "check_config", "check_data", "check_state_files",
    "check_presence", "check_tool_payload", "check_tool_router",
    "check_ocr_engine", "check_secrets_storage",
    "check_data_egress", "check_write_proof", "check_receipt_store",
    "check_assets", "check_learning", "check_platform_backend",
    "check_macos_permissions", "check_price_table_freshness",
    "check_gemini_key_tier", "check_oauth_codes",
    "check_failure_clusters", "check_memory_profile",
)
_DOCTOR_DEEP_CHECKS = (
    "check_compile", "check_module_imports", "check_integrity",
)


def _load_doctor():
    try:
        import doctor as _doctor
    except Exception:  # noqa: BLE001
        import voice_assistant.doctor as _doctor  # type: ignore[no-redef]
    return _doctor


def run_doctor(checks: str = "") -> str:
    """\"Run the doctor\" (W-56): the self-tests, run in-process
    with their output captured, and the verdict spoken — how
    many passed, warned and failed, with the failures named.
    Default runs the safe local subset only: no network, no
    live microphone, no real browser, no brain load. Give a
    comma-separated check name to run just those checks
    ('check_microphone' runs the live mic test). Never raises."""
    try:
        doctor = _load_doctor()
    except Exception as exc:  # noqa: BLE001
        return "I couldn't run the doctor just now (%s)." % exc
    available = {getattr(fn, "__name__", "") for fn in
                 (getattr(doctor, "_CHECKS", ()) or ())}
    if available and not set(_DOCTOR_DEFAULT_CHECKS) <= available:
        missing = sorted(set(_DOCTOR_DEFAULT_CHECKS) - available)
        return ("I couldn't run the doctor — its check list changed "
                "and I don't know these checks any more: %s."
                % ", ".join(missing))
    wanted = [name.strip() for name in str(checks or "").split(",")
              if name.strip()]
    suffix = ""
    if wanted:
        unknown = [name for name in wanted if name not in available]
        if unknown:
            shown = ", ".join(name[:60] for name in unknown[:5])
            return ("I don't know these doctor checks: %s - the "
                    "doctor's own list is what I can run." % shown)
        names = wanted
    else:
        names = list(_DOCTOR_DEFAULT_CHECKS)
        suffix = (" This was the fast local subset - the deep "
                  "checks (%s) only run when named, because "
                  "they walk the whole install."
                  % ", ".join(_DOCTOR_DEEP_CHECKS))
    import contextlib
    import io

    passed = warned = failed = 0
    failures: list[str] = []
    for name in names:
        fn = getattr(doctor, name, None)
        if fn is None:
            failed += 1
            failures.append("%s — missing from the doctor module" % name)
            continue
        buffer = io.StringIO()
        try:
            with contextlib.redirect_stdout(buffer):
                fn()
        except Exception as exc:  # noqa: BLE001 — one failed check is a result
            failed += 1
            failures.append("%s — crashed (%s)" % (name, exc))
            continue
        for line in buffer.getvalue().splitlines():
            match = re.match(r"\[(PASS|WARN|FAIL)\]\s*(.*)$", line.strip())
            if not match:
                continue
            status, rest = match.groups()
            if status == "PASS":
                passed += 1
            elif status == "WARN":
                warned += 1
            else:
                failed += 1
                failures.append(rest.strip())
    if failed:
        lines = ["The doctor found %d problem(s) — %d passed, %d "
                 "warnings, %d failed." % (failed, passed, warned, failed)]
        for failure in failures[:5]:
            lines.append("- %s" % failure)
        if len(failures) > 5:
            lines.append("... and %d more — open the Doctor page for "
                         "the full list." % (len(failures) - 5))
        return "\n".join(lines) + suffix
    if warned:
        return ("The doctor ran %d checks: %d passed, %d warnings, "
                "no failures." % (len(names), passed, warned)
                + suffix)
    return ("The doctor ran %d checks: all passed."
            % len(names) + suffix)


# ---------------------------------------------------------------------------
# W-92 — room calibration by voice
# ---------------------------------------------------------------------------

def _default_capture_rms(seconds: float) -> list[float]:
    """Record ``seconds`` from the microphone and return per-window
    RMS values (0.1 s windows, 0..1) — the sweep / silence
    samples calibrate_room consumes."""
    from .skills_senses_checks import _record_seconds

    samples, rate = _record_seconds(float(seconds))
    import numpy as _np

    window = max(1, int(rate * 0.1))
    out = []
    for start in range(0, len(samples), window):
        chunk = samples[start:start + window].astype("float64") / 32768.0
        out.append(float((chunk * chunk).mean() ** 0.5))
    return out


def calibrate_microphone(device: str = "") -> str:
    """\"Calibrate my microphone\" (W-92): the room calibration
    (20 s sweep + 5 s silence) run for this microphone, and the
    profile saved. ONE-SHOT HONESTY: the funnel is a single
    turn, so this tool cannot speak the prompts before it starts
    listening — tell the user FIRST (before calling): talk
    normally for 20 seconds, then stay quiet for 5. If nobody
    talks during the sweep the gain comes out wrong; say so
    rather than pretending it worked. Never raises."""
    from .room_calibration import (
        CALIBRATION_PROMPTS, ROOM_SILENCE_CAPTURE_S,
        ROOM_SWEEP_CAPTURE_S, RoomProfileStore,
        calibrate_room, first_run_calibration_flow,
    )

    try:
        flow = first_run_calibration_flow()
    except Exception as exc:  # noqa: BLE001
        return "I couldn't start the microphone calibration just now (%s)." % exc
    device_id = " ".join(str(device or "").split())[:120] or "default"
    capture = _WAVE4F_INJECT.get("capture_rms") or _default_capture_rms
    try:
        sweep_rms = capture(ROOM_SWEEP_CAPTURE_S)
        silence_rms = capture(ROOM_SILENCE_CAPTURE_S)
    except Exception as exc:  # noqa: BLE001
        return ("I couldn't hear anything to calibrate with — the "
                "microphone didn't give me a recording (%s). "
                "Check the mic is connected and try again." % exc)
    def _clean_rms(values):
        out = []
        for value in list(values or []):
            if isinstance(value, bool) or not isinstance(
                    value, (int, float)):
                continue
            number = float(value)
            if number == number and number not in (
                    float("inf"), float("-inf")) and number >= 0:
                out.append(number)
        return out

    sweep_rms = _clean_rms(sweep_rms)
    silence_rms = _clean_rms(silence_rms)
    if not sweep_rms or max(sweep_rms) < 0.01:
        return ("I listened for 20 seconds but heard almost nothing "
                "— the gain I measured would be wrong. Talk at a "
                "normal level during the sweep and try again; "
                "nothing was saved.")
    try:
        profile = calibrate_room(device_id=device_id,
                                 sweep_rms=sweep_rms,
                                 silence_rms=silence_rms)
    except Exception as exc:  # noqa: BLE001
        return ("I recorded the room but couldn't build the "
                "calibration from it (%s)." % exc)
    try:
        from .config import DATA_DIR

        store = RoomProfileStore(file_path=DATA_DIR / "room_profiles.json")
        store.put(profile)
        store.save()
    except Exception as exc:  # noqa: BLE001
        return ("The calibration measured fine but I couldn't save "
                "the profile (%s) — the old settings still apply."
                % exc)
    prompts = flow.get("prompts") or CALIBRATION_PROMPTS
    return ("Calibrated (%s of the flow's %d prompts apply — the "
            "funnel can't speak them first, so I listened straight "
            "away). Gain %+0.1f dB, wake threshold %0.3f, noise floor "
            "%0.4f. The profile is saved for this microphone; it is "
            "not applied automatically yet, so your current gain "
            "and wake settings are unchanged."
            % (device_id, len(prompts), profile.gain_db,
               profile.wake_threshold_rms, profile.noise_floor_rms))


# ---------------------------------------------------------------------------
# W-93 — itinerary from email
# ---------------------------------------------------------------------------

def my_itinerary(days: int = 7, text: str = "") -> str:
    """\"What's my itinerary for next week?\" (W-93): the
    itinerary, parsed from email (core/itinerary_parse.py —
    the parser no travel tool calls). Give me the email text
    and I parse it directly; otherwise I search your Gmail for
    itinerary / flight / booking / confirmation mail from the
    next ``days`` days and parse what comes back. Booking
    references stay sealed — the spoken summary never includes
    one. Never raises."""
    from .itinerary_parse import parse_itinerary_email
    from .itinerary_parse import render_itinerary_summary

    body = str(text or "")
    if not body.strip():
        try:
            days = max(1, min(int(days), 365))
        except (TypeError, ValueError):
            days = 7
        today = datetime.date.today()
        after = today.strftime("%Y/%m/%d")
        before = (today + datetime.timedelta(days=days)).strftime("%Y/%m/%d")
        query = ("after:%s before:%s "
                 "(itinerary OR flight OR booking OR confirmation)"
                 % (after, before))
        try:
            from .google_services_gmail import search_email

            body = str(search_email(query, limit=6,
                                    include_body=True) or "")
        except Exception as exc:  # noqa: BLE001
            return ("I couldn't search your email for itineraries "
                    "just now (%s) — paste the email text and I'll "
                    "parse it." % exc)
        if not body.strip() or "no emails" in body.lower()[:200]:
            return ("I found no itinerary emails for the next %d "
                    "day(s)." % days)
    try:
        parsed = parse_itinerary_email(body)
        summary = render_itinerary_summary(parsed)
        if summary and summary.strip():
            return summary
        return ("I could not find any itinerary details in that "
                "text - no flight, dates, airports, or passenger "
                "name stood out. Paste the full booking or "
                "confirmation email and I will read it again.")
    except Exception as exc:  # noqa: BLE001
        return ("I couldn't read that itinerary (%s) — paste the "
                "email text and I'll try again." % exc)


# ---------------------------------------------------------------------------
# W-94 — relational-memory READ surface only (D-94)
# ---------------------------------------------------------------------------

def what_changed_about_me(person: str = "me") -> str:
    """\"What has changed about what I like?\" (W-94) — the
    minimal voice READ surface owner decision D-94 allows over
    the turning-points ledger and preference evolution: what
    changed, and what the current preferences are. No voice
    write or edit exists. Never raises."""
    name = str(person or "").strip() or "me"
    try:
        from .social_relational_memory import (
            current_preferences, default_store_path,
            explain_preference, list_turning_points,
        )

        store_path = default_store_path()
        points = list_turning_points(store_path, name) or []
        prefs = current_preferences(store_path, name,
                                    datetime.date.today()) or []
    except Exception as exc:  # noqa: BLE001
        return "I couldn't read your preference history just now (%s)." % exc
    if not points and not prefs:
        return ("Nothing recorded about %s's preferences yet — I "
                "haven't noticed any changes." % name)
    lines = []
    if points:
        lines.append("What changed for %s:" % name)
        for point in points[:10]:
            lines.append("- %s: %s — %s" % (
                point.get("date") or "?",
                point.get("event") or "?",
                point.get("significance") or ""))
    if prefs:
        lines.append("What %s likes now:" % name)
        for pref in prefs[:10]:
            try:
                lines.append("- %s" % explain_preference(pref))
            except Exception:  # noqa: BLE001 — one bad row never blocks the rest
                lines.append("- %s: %s" % (
                    pref.get("domain") or "?", pref.get("preference") or "?"))
    return "\n".join(lines)


def register_all(registry):
    """Register every Wave 4f voice tool (W-52's add_bookmark
    lives in core/desktop/browser_history.py, the module that
    owns the bookmarks file). The register() shape is the
    registry's own: name / description / parameters (with
    \"required\" inside) / handler. Groups live in
    core/catalogue_groups_data.py, not here; the \"Use for\"
    clauses in the descriptions carry the example utterances."""
    registry.register(
        name="run_day",
        description=("Run my day — the morning briefing, today's "
                     "reminders, today's routines and what's next, "
                     "run in order. A leg that fails is reported and "
                     "the day continues. Use for 'run my day', "
                     "'what's my day look like?'."),
        parameters={"type": "object", "properties": {}, "required": []},
        handler=run_day,
    )
    registry.register(
        name="daily_nudge",
        description=("The daily nudge (a reminder like 'stretch' "
                     "every day at a set time). Action enrol, opt_out "
                     "or status; time is HH:MM, default 07:00. "
                     "Enrolment is the on-demand opt-in — it needs "
                     "no prior offer. Use for 'remind me to stretch "
                     "every day', 'turn off the daily nudge', 'is "
                     "the daily nudge on?'."),
        parameters={
            "type": "object",
            "properties": {
                "action": {"type": "string",
                           "description": "enrol, opt_out or status"},
                "time": {"type": "string",
                         "description": "HH:MM, default 07:00"},
            },
            "required": [],
        },
        handler=daily_nudge,
    )
    registry.register(
        name="caption_photos",
        description=("Caption the indexed photos that have no caption "
                     "yet, using the vision seam, stored locally — "
                     "so they can be found by what is in them. "
                     "Folders is a comma-separated list (default: "
                     "the already-indexed folders); limit caps how "
                     "many photos are captioned this run, default 10. "
                     "Use for 'caption my photos', 'caption the "
                     "photos in Downloads'."),
        parameters={
            "type": "object",
            "properties": {
                "folders": {"type": "string",
                            "description": "Comma-separated photo "
                                           "folders; empty = already "
                                           "indexed folders"},
                "limit": {"type": "integer",
                          "description": "Max photos to caption "
                                         "this run, default 10"},
            },
            "required": [],
        },
        handler=caption_photos,
    )
    registry.register(
        name="find_photo_by_caption",
        description=("Find a photo by what is in it — searches the "
                     "stored photo captions for a word, like 'cake'. "
                     "A photo with no caption cannot match; caption "
                     "photos first if none is found. Use for 'find "
                     "the photo with cake', 'find the photo of the "
                     "birthday cake'."),
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string",
                          "description": "A word from the photo's caption"},
                "limit": {"type": "integer",
                          "description": "Max photos to return, default 10"},
            },
            "required": [],
        },
        handler=find_photo_by_caption,
    )
    registry.register(
        name="forget_photos",
        description=("Forget the photo index — every indexed photo "
                     "drops out of the index (the photo files stay "
                     "where they are). After this, searching your "
                     "photos finds nothing until you index them again. "
                     "Use for 'forget my photos', 'forget the photo "
                     "index'."),
        parameters={"type": "object", "properties": {}, "required": []},
        handler=forget_photos,
    )
    registry.register(
        name="set_autostart",
        description=("Turn VYUK's own auto-start on or off — whether "
                     "VYUK starts when the PC turns on. This is not "
                     "the startup-program tool (which manages other "
                     "apps). Use for 'start VYUK when I turn on my "
                     "PC', 'stop VYUK starting at login'."),
        parameters={
            "type": "object",
            "properties": {
                "enabled": {"type": "boolean",
                            "description": "true = start VYUK at login, "
                                           "false = don't"},
            },
            "required": [],
        },
        handler=set_autostart,
    )
    registry.register(
        name="watch_folder",
        description=("Watch a folder and tell me when a file arrives "
                     "— arms the folder on the live watcher (checked "
                     "every hour, plus whenever you ask). Give the "
                     "folder; enabled=false stops watching it. Use "
                     "for 'watch this folder and tell me when a file "
                     "arrives', 'stop watching my Downloads folder'."),
        parameters={
            "type": "object",
            "properties": {
                "folder": {"type": "string",
                           "description": "The folder to watch"},
                "enabled": {"type": "boolean",
                            "description": "true = watch, false = stop "
                                           "watching, default true"},
            },
            "required": [],
        },
        handler=watch_folder,
    )
    registry.register(
        name="check_watched_folders",
        description=("What arrived in my watched folders since the "
                     "last check — the on-demand drain of the live "
                     "folder watch. Use for 'anything new in my "
                     "watched folders?', 'what arrived in the "
                     "folders I'm watching?'."),
        parameters={"type": "object", "properties": {}, "required": []},
        handler=check_watched_folders,
    )
    registry.register(
        name="forget_fact",
        description=("Forget a remembered fact — every stored fact "
                     "whose key or value mentions the phrase is "
                     "deleted, and the answer names what went. Use "
                     "for 'forget that I like coffee', 'forget I "
                     "prefer tea'."),
        parameters={
            "type": "object",
            "properties": {
                "fact": {"type": "string",
                         "description": "The fact to forget, like "
                                        "'I like coffee'"},
            },
            "required": [],
        },
        handler=forget_fact,
    )
    registry.register(
        name="on_this_day",
        description=("What happened on this day in earlier years — "
                     "the milestone log, read for this month-day. "
                     "Date is YYYY-MM-DD or empty for today. Most "
                     "days have nothing recorded, and that is a "
                     "normal answer. Use for 'what happened on this "
                     "day last year?', 'what happened on "
                     "2025-12-06?'."),
        parameters={
            "type": "object",
            "properties": {
                "date": {"type": "string",
                         "description": "YYYY-MM-DD, or empty for today"},
            },
            "required": [],
        },
        handler=on_this_day,
    )
    registry.register(
        name="review_learned",
        description=("What have you learned about me? — the review "
                     "inbox, spoken: conflicts first, then inferred "
                     "facts, then unseen learned facts, each with "
                     "its why. Say 'forget ...' to remove one, or "
                     "'remember ...' to correct it. Use for 'what "
                     "have you learned about me?', 'show me what you "
                     "learned'."),
        parameters={
            "type": "object",
            "properties": {
                "limit": {"type": "integer",
                          "description": "Max items to hear, default 5"},
            },
            "required": [],
        },
        handler=review_learned,
    )
    registry.register(
        name="how_do_i_know",
        description=("How do I know this person? — the people graph, "
                     "read back: their connections, or the path from "
                     "them to another person with mutuals. Only "
                     "connections you stated are in the graph, so an "
                     "unknown name is an honest 'I don't know yet'. "
                     "Use for 'how do I know Priya?', 'how are "
                     "Priya and Rohan connected?'."),
        parameters={
            "type": "object",
            "properties": {
                "person": {"type": "string",
                           "description": "The person's name"},
                "other_person": {"type": "string",
                                 "description": "A second person's name, "
                                                "to trace the path "
                                                "between them"},
            },
            "required": [],
        },
        handler=how_do_i_know,
    )
    registry.register(
        name="remember_connection",
        description=("Remember a connection between two people — "
                     "like 'Priya is my sister'. This is the only "
                     "way connections enter the people graph: you "
                     "state them, with the date. Nothing is ever "
                     "inferred from contacts, calendars or messages. "
                     "Use for 'remember that Priya is my sister', "
                     "'Rohan is my colleague'."),
        parameters={
            "type": "object",
            "properties": {
                "person_a": {"type": "string",
                             "description": "The first person's name"},
                "person_b": {"type": "string",
                             "description": "The second person's name"},
                "relation": {"type": "string",
                             "description": "How they are connected, "
                                            "like 'sister' or 'colleague'"},
            },
            "required": [],
        },
        handler=remember_connection,
    )
    registry.register(
        name="grant_site",
        description=("Grant a site — ask the browser for the site "
                     "(the permission the browser enforces) after "
                     "click-anywhere asked 'say yes and I will ask "
                     "the browser for that site'. The grant is stored "
                     "only when the browser confirms it; an "
                     "unconfirmed grant stores nothing. Use for "
                     "'yes, grant it', 'grant example.com'."),
        parameters={
            "type": "object",
            "properties": {
                "site": {"type": "string",
                         "description": "The site to grant, like "
                                        "'example.com'"},
            },
            "required": [],
        },
        handler=grant_site,
    )
    registry.register(
        name="download_update",
        description=("Download the update — run the signature-verified "
                     "feed check and, when an update is offered, "
                     "download and stage it. It applies when VYUK "
                     "restarts; nothing is applied by this call. Use "
                     "for 'download the update', 'download the latest "
                     "update'."),
        parameters={"type": "object", "properties": {}, "required": []},
        handler=download_update,
    )
    registry.register(
        name="rollback_update",
        description=("Roll back the update — return to the previous "
                     "build. The restore itself runs when VYUK "
                     "restarts. Use for 'roll back the update', 'go "
                     "back to the previous version'."),
        parameters={"type": "object", "properties": {}, "required": []},
        handler=rollback_update,
    )
    registry.register(
        name="run_doctor",
        description=("Run the doctor — the self-tests, run now, and "
                     "the verdict spoken. By default only the safe "
                     "local subset runs: no network, no live "
                     "microphone, no real browser, no brain load. "
                     "Give a comma-separated check name to run just "
                     "those checks. Use for 'run the doctor', 'run "
                     "the doctor on the tool registry'."),
        parameters={
            "type": "object",
            "properties": {
                "checks": {"type": "string",
                           "description": "Comma-separated check names, "
                                          "empty = the safe default subset"},
            },
            "required": [],
        },
        handler=run_doctor,
    )
    registry.register(
        name="calibrate_microphone",
        description=("Calibrate my microphone — learn this room so "
                     "VYUK can hear you: a 20-second sweep while you "
                     "talk, then 5 seconds of silence, and the "
                     "profile is saved for this microphone. IMPORTANT: "
                     "tell the user FIRST (before calling): talk "
                     "normally for 20 seconds, then stay quiet for "
                     "5 — this tool cannot speak the prompts before "
                     "it starts listening. Device is the mic device "
                     "id, empty for the default mic. Use for "
                     "'calibrate my microphone', 'calibrate the "
                     "microphone for this room'."),
        parameters={
            "type": "object",
            "properties": {
                "device": {"type": "string",
                           "description": "Mic device id, empty = default"},
            },
            "required": [],
        },
        handler=calibrate_microphone,
    )
    registry.register(
        name="my_itinerary",
        description=("What's my itinerary? — parsed from email: the "
                     "flights, dates, airports and passengers, with "
                     "booking references kept sealed (never spoken). "
                     "Give the email text, or leave it empty and I "
                     "search your Gmail for itinerary mail from the "
                     "next few days. Use for 'what's my itinerary "
                     "for next week?', 'what's my itinerary for the "
                     "next 7 days?'."),
        parameters={
            "type": "object",
            "properties": {
                "days": {"type": "integer",
                         "description": "How many days ahead to search "
                                        "email for, default 7"},
                "text": {"type": "string",
                         "description": "The itinerary email text to "
                                        "parse; empty = search Gmail"},
            },
            "required": [],
        },
        handler=my_itinerary,
    )
    registry.register(
        name="what_changed_about_me",
        description=("What has changed about what I like? — the "
                     "turning-points ledger and preference evolution, "
                     "read only. No voice write or edit exists. "
                     "Person defaults to 'me'. Use for 'what has "
                     "changed about what I like?', 'what do I like "
                     "now?'."),
        parameters={
            "type": "object",
            "properties": {
                "person": {"type": "string",
                           "description": "Whose preferences to read, "
                                          "default 'me'"},
            },
            "required": [],
        },
        handler=what_changed_about_me,
    )
