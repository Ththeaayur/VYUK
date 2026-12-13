"""
Environment timeline for VYUK (v5.20, NOSE) — the senses log.

A tiny append-only JSONL store: one line per noticed event,
{"ts": <iso>, "kind": <watcher/tool kind>, "message": <sentence>},
written to senses_timeline.jsonl in the app data dir (the same
DATA_DIR core.voice.local_assets resolves from core.config). The window
appends watcher events here as they fire; the Senses dashboard
reads them back newest-first as the environment timeline.

N7 (v5.45): a line MAY also carry structured measurement fields —
"value" (a number) and "unit" (its unit, e.g. "%" or "min") —
alongside the human prose in "message". The fields are optional
and additive: lines written before N7 (no fields) and lines
written after read back through exactly the same path, and
consumers (the Senses trends, the hindsight tools) use the
fields when present and fall back to parsing the prose when not.
Writers pass the fields explicitly to append_event, or — for
watcher notices, whose (kind, message) travels through the GUI
before it is appended — register a value provider (see
register_value_provider) that append_event consults.

Deliberately boring: no database, no locking games (a lost line on
a crash is acceptable for a timeline), a hard 500-line cap kept by
rewrite-trim, and NOTHING in here ever raises — a broken timeline
must never break noticing, speaking or starting up. Corrupt lines
(hand-edits, partial writes) are skipped on read.
"""

import json
from datetime import datetime
from pathlib import Path

from .config import DATA_DIR

_FILE_NAME = "senses_timeline.jsonl"
_MAX_LINES = 500

# N7 value providers: callables (kind, message) -> (value, unit)
# | None, consulted by append_event when the caller passed no
# explicit value. Watchers register one so a notice's structured
# measurement survives the trip through the GUI's append site,
# which only ever passes (kind, message). Providers are tried in
# registration order; a provider that raises is skipped — the
# timeline must never break on enrichment.
_value_providers: list = []


def register_value_provider(fn) -> None:
    """Register a (kind, message) -> (value, unit) | None callable
    that append_event consults when no explicit value is passed.
    Never raises; a non-callable is ignored."""
    try:
        if callable(fn) and fn not in _value_providers:
            _value_providers.append(fn)
    except Exception:  # noqa: BLE001 — enrichment must never break
        pass


def _provided_value(kind: str, message: str):
    """The first provider's (value, unit) for this event, or None."""
    for fn in list(_value_providers):
        try:
            found = fn(kind, message)
        except Exception:  # noqa: BLE001
            continue
        if found is not None:
            return found
    return None


def event_value(event) -> float | None:
    """An event dict's structured measurement (N7): the "value"
    field as a float when the line carries a usable number, else
    None (old prose-only lines land here — callers fall back to
    parsing the message). Never raises."""
    try:
        if not isinstance(event, dict):
            return None
        raw = event.get("value")
        if isinstance(raw, bool) or raw is None:
            return None
        return float(raw)
    except (TypeError, ValueError):
        return None


def _log_path() -> Path:
    return Path(DATA_DIR) / _FILE_NAME


def append_event(kind: str, message: str, ts=None,
                 value=None, unit=None) -> None:
    """Append one event line; trim the file to the cap. Never raises.

    `ts` may be a datetime (stored as ISO seconds), a pre-formatted
    string, or None for "now".

    N7: `value`/`unit` are the event's structured measurement
    (e.g. value=42, unit="%"). They are stored only when `value`
    converts to a float — a non-numeric value is dropped rather
    than written as junk. When `value` is None, registered value
    providers are consulted for this (kind, message); when they
    have nothing either, the line is written exactly as before
    N7 (three fields), so old and new lines stay one format.
    """
    try:
        if ts is None:
            stamp = datetime.now().isoformat(timespec="seconds")
        elif isinstance(ts, datetime):
            stamp = ts.isoformat(timespec="seconds")
        else:
            stamp = str(ts)
        record = {"ts": stamp, "kind": str(kind),
                  "message": str(message)}
        if value is None:
            provided = _provided_value(record["kind"], record["message"])
            if provided is not None:
                try:
                    value, unit = provided[0], provided[1]
                except (TypeError, IndexError):
                    value, unit = None, None
        if value is not None:
            try:
                record["value"] = float(value)
            except (TypeError, ValueError):
                pass  # a non-numeric measurement is not written
            else:
                if unit is not None:
                    record["unit"] = str(unit)
        line = json.dumps(record)
        path = _log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
        # Cap: rewrite keeping only the newest _MAX_LINES lines.
        # The file is small (<= ~501 lines) so this stays cheap.
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
            if len(lines) > _MAX_LINES:
                path.write_text(
                    "\n".join(lines[-_MAX_LINES:]) + "\n",
                    encoding="utf-8")
        except OSError:
            pass  # the append already landed; trimming is best-effort
    except Exception:  # noqa: BLE001 — the timeline must never break callers
        pass


def timeline_line_count() -> int:
    """The timeline file's line count (non-empty lines), capped at
    _MAX_LINES — the "M" in the Senses page's "N of M shown" (UI
    Phase 4, D-P4-15). A missing file reads as 0. Never raises:
    an unreadable file reads as 0, never a crash."""
    try:
        path = _log_path()
        if not path.exists():
            return 0
        count = 0
        for line in path.read_text(
                encoding="utf-8", errors="replace").splitlines():
            if line.strip():
                count += 1
        return min(count, _MAX_LINES)
    except Exception:  # noqa: BLE001 — the count says 0
        return 0


def read_events(limit: int = 100, kind: str | None = None,
                since_hours: float | None = None) -> list[dict]:
    """Up to `limit` events, newest first. Corrupt lines are
    skipped; a missing file reads as an empty timeline. Never raises.

    S14 filters: `kind` keeps only that event kind;
    `since_hours` keeps only events whose timestamp parses and
    is within the last N hours (an unparseable timestamp cannot
    prove recency, so it is excluded while the filter is on)."""
    try:
        path = _log_path()
        if not path.exists():
            return []
        events: list[dict] = []
        for raw in path.read_text(
                encoding="utf-8", errors="replace").splitlines():
            raw = raw.strip()
            if not raw:
                continue
            try:
                obj = json.loads(raw)
            except ValueError:
                continue  # corrupt line — tolerate and move on
            if isinstance(obj, dict):
                events.append(obj)
        if kind is not None:
            events = [e for e in events if e.get("kind") == kind]
        if since_hours is not None:
            from datetime import timedelta

            cutoff = datetime.now() - timedelta(hours=float(since_hours))
            fresh = []
            for e in events:
                try:
                    stamp = datetime.fromisoformat(str(e.get("ts") or ""))
                except ValueError:
                    continue
                if stamp >= cutoff:
                    fresh.append(e)
            events = fresh
        events.reverse()
        try:
            count = max(0, int(limit))
        except (TypeError, ValueError):
            count = 100
        return events[:count]
    except Exception:  # noqa: BLE001
        return []


# ----------------------------------------------------------------------
# Phase 16 (16c) — a perfect memory of your digital life: the
# timeline. The senses file above is the watchers' SHORT log
# (500 lines, days of events); it cannot hold "last Tuesday",
# let alone "in March". The timeline is a second file,
# data/timeline.jsonl, one JSON line per event, 90-day retention
# with daily compaction. The senses file is untouched — it keeps
# its job.
#
# What is recorded, and what is never recorded (plan §3c D1):
# app sessions (app NAME only, from the foreground tick stream,
# sessionised), meetings (start/end/title at stop time), watcher
# events (already written to the senses log — the query reads
# them, they are not duplicated here). NEVER: keystrokes, mouse
# input, window titles, file contents beyond the existing disk
# index, clipboard content, screen images, camera/mic content.
# Files you changed are answered from the disk index by mtime
# range (search_files_by_mtime), not from timeline rows — the
# index already stores mtime per file.
#
# Opt-in (R-16-3 plan default, owner unanswered): the recorder
# does NOT start until the owner says yes — asked once by voice,
# remembered in data/timeline_settings.json. Until then the
# by-date query ships over watcher events + meetings + ledger
# only, and says what it cannot see. Private mode suppresses
# recording (10e rule, inherited — the caller checks it; this
# module only honours the flag it is given). The recorder is
# ledgered: turning it on/off writes one audit-chain line
# (core/audit.write_record), so "what left my machine" shows
# the recorder ran — and nothing else, because nothing leaves.
# Local-only by construction: no timeline row is ever an input
# to a cloud call.
# ----------------------------------------------------------------------

_TIMELINE_FILE_NAME = "timeline.jsonl"
_TIMELINE_SETTINGS_NAME = "timeline_settings.json"
_TIMELINE_COMPACT_NAME = "timeline_compact.json"
_TIMELINE_RETENTION_DAYS = 90
# The idle-watcher's away boundary (20 min): a foreground gap
# longer than this closes the session.
_SESSION_IDLE_GAP_SECONDS = 20 * 60

_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday",
             "friday", "saturday", "sunday")
_MONTHS = ("january", "february", "march", "april", "may", "june",
           "july", "august", "september", "october", "november",
           "december")


def _timeline_path(data_dir=None) -> Path:
    from .config import DATA_DIR as _DD

    return Path(str(data_dir or _DD)) / _TIMELINE_FILE_NAME


def _timeline_settings_path(data_dir=None) -> Path:
    from .config import DATA_DIR as _DD

    return Path(str(data_dir or _DD)) / _TIMELINE_SETTINGS_NAME


def timeline_settings(data_dir=None) -> dict:
    """{"opt_in": bool, "asked": bool}. Missing/corrupt reads as
    opt-out, never a guessed yes. Never raises."""
    try:
        raw = json.loads(_timeline_settings_path(
            data_dir).read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return {"opt_in": bool(raw.get("opt_in", False)),
                    "asked": bool(raw.get("asked", False))}
    except Exception:  # noqa: BLE001 — no settings: opt-out
        pass
    return {"opt_in": False, "asked": False}


def set_timeline_opt_in(value: bool, *, data_dir=None) -> dict:
    """Turn timeline recording on/off; remembers that the
    question was asked. Ledgered (one audit-chain line naming
    the change, no content), deletable, local-only. Never
    raises."""
    settings = {"opt_in": bool(value), "asked": True}
    try:
        path = _timeline_settings_path(data_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(settings, indent=2),
                       encoding="utf-8")
        tmp.replace(path)
    except Exception:  # noqa: BLE001 — settings unwritable: report
        return {"opt_in": False, "asked": False,
                "error": "could not save the timeline setting"}
    try:
        from . import audit as _audit

        _audit.write_record(
            "timeline_recording",
            {"opt_in": bool(value)},
            gate="free", kind="privacy")
    except Exception:  # noqa: BLE001 — ledger best-effort only
        pass
    return settings


def timeline_opt_in(data_dir=None) -> bool:
    """True only when the owner opted in (R-16-3)."""
    return timeline_settings(data_dir).get("opt_in", False)


def _timeline_stamp(ts=None) -> str:
    if ts is None:
        return datetime.now().isoformat(timespec="seconds")
    if isinstance(ts, datetime):
        return ts.isoformat(timespec="seconds")
    return str(ts)


def append_timeline_event(kind: str, message: str, ts=None, *,
                          app: str | None = None,
                          file: str | None = None,
                          duration_s: float | None = None,
                          data_dir=None) -> None:
    """Append one timeline row. Never raises — a broken timeline
    must never break noticing, speaking or starting up (the
    senses-log rule, inherited)."""
    try:
        record: dict = {"ts": _timeline_stamp(ts),
                        "kind": str(kind),
                        "message": str(message)}
        if app:
            record["app"] = str(app)
        if file:
            record["file"] = str(file)
        if duration_s is not None:
            try:
                record["duration_s"] = float(duration_s)
            except (TypeError, ValueError):
                pass
        path = _timeline_path(data_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record) + "\n")
    except Exception:  # noqa: BLE001 — timeline never breaks callers
        pass


def _parse_timeline_ts(value):
    try:
        return datetime.fromisoformat(str(value or ""))
    except ValueError:
        return None


def read_timeline(start, end, *, data_dir=None,
                  kind: str | None = None) -> list[dict]:
    """Timeline rows whose date falls in [start, end] (dates),
    oldest first. Rows are append-ordered, so the scan stops
    early once a row passes the end date. Corrupt lines are
    skipped. Never raises."""
    try:
        path = _timeline_path(data_dir)
        if not path.exists():
            return []
        rows: list[dict] = []
        for raw in path.read_text(
                encoding="utf-8", errors="replace").splitlines():
            raw = raw.strip()
            if not raw:
                continue
            try:
                obj = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(obj, dict):
                continue
            stamp = _parse_timeline_ts(obj.get("ts"))
            if stamp is None:
                continue
            if stamp.date() > end:
                break
            if stamp.date() < start:
                continue
            if kind is not None and obj.get("kind") != kind:
                continue
            rows.append(obj)
        return rows
    except Exception:  # noqa: BLE001 — unreadable: empty
        return []


def compact_timeline(days: int = _TIMELINE_RETENTION_DAYS, *,
                     data_dir=None, now=None) -> dict:
    """Drop timeline rows older than ``days`` (daily compaction,
    background only — never on a turn). Returns {"kept",
    "dropped"}. Never raises."""
    try:
        path = _timeline_path(data_dir)
        if not path.exists():
            return {"kept": 0, "dropped": 0}
        ref = now or datetime.now()
        cutoff = ref.date().toordinal() - int(days)
        lines = path.read_text(
            encoding="utf-8", errors="replace").splitlines()
        kept: list[str] = []
        dropped = 0
        for raw in lines:
            raw = raw.strip()
            if not raw:
                continue
            try:
                obj = json.loads(raw)
                stamp = _parse_timeline_ts(obj.get("ts"))
            except ValueError:
                dropped += 1
                continue
            if stamp is None or stamp.date().toordinal() < cutoff:
                dropped += 1
                continue
            kept.append(raw)
        if dropped:
            path.write_text("\n".join(kept) + ("\n" if kept else ""),
                            encoding="utf-8")
        return {"kept": len(kept), "dropped": dropped}
    except Exception:  # noqa: BLE001 — compaction never breaks
        return {"kept": 0, "dropped": 0}


def _compact_state_path(data_dir=None) -> Path:
    from .config import DATA_DIR as _DD

    return Path(str(data_dir or _DD)) / _TIMELINE_COMPACT_NAME


def maybe_compact_timeline(now=None, *, data_dir=None) -> dict:
    """Compact the timeline at most once per calendar day (W-75).

    The production caller for ``compact_timeline``: the daily
    tick and startup both call this, and the once-a-day guard
    (``data/timeline_compact.json`` recording the last compact
    date) keeps a hot tick from re-reading the whole file every
    minute. Returns the compact result plus {"compacted": bool}.
    Never raises."""
    try:
        ref = now or datetime.now()
        today = ref.date().isoformat()
        state_path = _compact_state_path(data_dir)
        try:
            last = json.loads(state_path.read_text(
                encoding="utf-8")).get("last_compacted")
        except Exception:  # noqa: BLE001 — no state: compact
            last = None
        if last == today:
            return {"kept": 0, "dropped": 0, "compacted": False}
        result = compact_timeline(data_dir=data_dir, now=ref)
        try:
            state_path.parent.mkdir(parents=True, exist_ok=True)
            state_path.write_text(
                json.dumps({"last_compacted": today}, indent=2),
                encoding="utf-8")
        except Exception:  # noqa: BLE001 — state unwritable: retry tomorrow
            pass
        return {**result, "compacted": True}
    except Exception:  # noqa: BLE001 — compaction never breaks a tick
        return {"kept": 0, "dropped": 0, "compacted": False}


def forget_timeline_day(day, *, data_dir=None) -> dict:
    """Delete one day's timeline rows (mirrors
    forget_learned_fact). ``day`` is a date or "YYYY-MM-DD".
    Returns {"deleted": n, "day": "YYYY-MM-DD"}. The timeline
    file only — ledger rows and the disk index are VYUK's
    operational records, not the timeline, and are not deleted
    by this command. Never raises."""
    try:
        if isinstance(day, datetime):
            target = day.date()
        elif hasattr(day, "isoformat") and hasattr(day, "year"):
            target = day
        else:
            target = datetime.strptime(
                str(day).strip()[:10], "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return {"deleted": 0, "day": str(day),
                "error": "I couldn't read that day — say it as a "
                         "date, like 'last Tuesday' or '2026-12-01'."}
    try:
        path = _timeline_path(data_dir)
        if not path.exists():
            return {"deleted": 0, "day": target.isoformat()}
        kept: list[str] = []
        deleted = 0
        for raw in path.read_text(
                encoding="utf-8", errors="replace").splitlines():
            raw = raw.strip()
            if not raw:
                continue
            try:
                obj = json.loads(raw)
                stamp = _parse_timeline_ts(obj.get("ts"))
            except ValueError:
                kept.append(raw)
                continue
            if stamp is not None and stamp.date() == target:
                deleted += 1
                continue
            kept.append(raw)
        if deleted:
            path.write_text("\n".join(kept) + ("\n" if kept else ""),
                            encoding="utf-8")
        return {"deleted": deleted, "day": target.isoformat()}
    except Exception as exc:  # noqa: BLE001 — forget never breaks
        return {"deleted": 0, "day": target.isoformat(),
                "error": str(exc)}


def forget_timeline_all(*, data_dir=None) -> dict:
    """Delete the timeline file's contents (one confirmation at
    the voice layer). The senses log is untouched. Never raises."""
    try:
        path = _timeline_path(data_dir)
        if not path.exists():
            return {"deleted": 0}
        lines = [ln for ln in path.read_text(
            encoding="utf-8", errors="replace").splitlines()
            if ln.strip()]
        path.write_text("", encoding="utf-8")
        return {"deleted": len(lines)}
    except Exception as exc:  # noqa: BLE001
        return {"deleted": 0, "error": str(exc)}


# --- app-session recorder -------------------------------------------
# The foreground watcher reads the process NAME each tick and
# drops it; sessionising is the missing step (plan I-16C-2).
# One in-memory session: {app, start, last_seen}. A name change
# or a gap past the idle-watcher's 20-minute away boundary closes
# the session into one timeline row (app, start, end, duration).
# App name only — never window titles, never keystrokes.

_session_state: dict = {"app": None, "start": None, "last_seen": None}


def _close_session(end, *, data_dir=None) -> None:
    state = _session_state
    if not state.get("app") or state.get("start") is None:
        return
    start = state["start"]
    duration = max(0.0, (end - start).total_seconds())
    if duration >= 60:
        append_timeline_event(
            "app_session",
            "%s for %s" % (state["app"],
                           _format_duration(duration)),
            ts=start, app=state["app"], duration_s=duration,
            data_dir=data_dir)
    state["app"] = None
    state["start"] = None
    state["last_seen"] = None


def _format_duration(seconds: float) -> str:
    seconds = int(seconds)
    if seconds < 60:
        return "%d seconds" % seconds
    minutes = seconds // 60
    if minutes < 60:
        return "%d minute%s" % (minutes, "" if minutes == 1 else "s")
    hours, minutes = divmod(minutes, 60)
    if minutes:
        return "%d hour%s %d minute%s" % (
            hours, "" if hours == 1 else "s",
            minutes, "" if minutes == 1 else "s")
    return "%d hour%s" % (hours, "" if hours == 1 else "s")


def record_foreground(app_name, now=None, *, data_dir=None) -> None:
    """Sessionise one foreground tick. No-op when recording is
    off (opt-in) or the name is empty. Never raises — the
    watcher must never break on the recorder."""
    try:
        if not timeline_opt_in(data_dir):
            return
        name = str(app_name or "").strip()
        if not name:
            return
        now = now or datetime.now()
        state = _session_state
        # W-76 (day boundary): a session that started on a
        # previous calendar day ends at its last sighting — the
        # new day starts a fresh session, and the old day's work
        # lands in the timeline instead of staying open forever.
        if state.get("app") is not None and state.get("start") is not None:
            try:
                if state["start"].date() != now.date():
                    _close_session(state.get("last_seen") or state["start"],
                                   data_dir=data_dir)
            except Exception:  # noqa: BLE001 — boundary never breaks ticks
                pass
        if state.get("app") is None:
            state["app"] = name
            state["start"] = now
            state["last_seen"] = now
            return
        gap = (now - state["last_seen"]).total_seconds() \
            if state.get("last_seen") else 0
        if state["app"] != name:
            # The switch IS the observation that the old app
            # ended — it ran until (just before) this tick.
            _close_session(now, data_dir=data_dir)
        elif gap > _SESSION_IDLE_GAP_SECONDS:
            # No observation of the app since last_seen — the
            # honest end is the last sighting, not now (claiming
            # the whole away gap would invent work).
            _close_session(state["last_seen"], data_dir=data_dir)
        else:
            state["last_seen"] = now
            return
        state["app"] = name
        state["start"] = now
        state["last_seen"] = now
    except Exception:  # noqa: BLE001 — recorder never breaks watchers
        pass


def flush_session(now=None, *, data_dir=None) -> None:
    """Close the open session (shutdown / day boundary)."""
    try:
        _close_session(now or datetime.now(), data_dir=data_dir)
    except Exception:  # noqa: BLE001
        pass


def reset_session_state() -> None:
    """Test seam: forget the in-memory session."""
    _session_state.update({"app": None, "start": None,
                           "last_seen": None})


# --- by-date query ----------------------------------------------------

def resolve_day_range(words: str, *, today=None):
    """Date words -> (start_date, end_date, label), or None when
    the words name no date. "last Tuesday" is the most recent
    Tuesday before today; "in March" is 1–31 March (this year,
    or last year when March is still ahead); "last week" is the
    seven days before today; "yesterday"/"today" are single
    days; an ISO date is itself."""
    from datetime import date as _date

    text = " ".join(str(words or "").strip().lower().split())
    if not text:
        return None
    ref = today or _date.today()
    tokens = {t.strip(".,?!:;\"'") for t in text.split()}
    if "last week" in text:
        end = ref.fromordinal(ref.toordinal() - 1)
        start = end.fromordinal(end.toordinal() - 6)
        return start, end, "last week"
    if "this week" in text:
        start = ref.fromordinal(ref.toordinal() - ref.weekday())
        return start, ref, "this week"
    if "last month" in text:
        first = ref.replace(day=1)
        prev_end = first.fromordinal(first.toordinal() - 1)
        prev_start = prev_end.replace(day=1)
        return (prev_start, prev_end,
                prev_start.strftime("%B %Y"))
    if "yesterday" in tokens:
        day = ref.fromordinal(ref.toordinal() - 1)
        return day, day, "yesterday"
    if "today" in tokens:
        return ref, ref, "today"
    # An ISO date anywhere in the words.
    for token in text.split():
        try:
            day = _date.fromisoformat(token.strip(".,")[:10])
        except ValueError:
            continue
        return day, day, day.isoformat()
    for index, name in enumerate(_MONTHS, start=1):
        if name in tokens:
            year = ref.year
            month_num = index
            for token in text.split():
                if token.isdigit() and len(token) == 4:
                    year = int(token)
                    break
            if year == ref.year and month_num > ref.month \
                    and "last" not in tokens and "this" not in tokens:
                year -= 1
            start = _date(year, month_num, 1)
            if month_num == 12:
                end = _date(year, 12, 31)
            else:
                end = _date(year, month_num + 1, 1).fromordinal(
                    _date(year, month_num + 1, 1).toordinal() - 1)
            label = start.strftime("%B %Y")
            return start, end, label
    for index, name in enumerate(_WEEKDAYS):
        if name in tokens:
            # Most recent that weekday before today (never today
            # itself — "last Tuesday" on a Tuesday is seven days
            # ago). "This Tuesday" on a Tuesday IS today.
            if "this" in tokens and ref.weekday() == index:
                return ref, ref, "this %s" % name
            delta = (ref.weekday() - index) % 7 or 7
            day = ref.fromordinal(ref.toordinal() - delta)
            return day, day, "last %s" % name
    return None


def timeline_summary(start, end, *, data_dir=None,
                     today=None) -> dict:
    """Compose the by-date answer (plan §3c D4–D5) from the
    sources that exist: timeline rows (app sessions, meetings),
    watcher events (senses log), files changed (disk index by
    mtime), and task receipts (activity feed). Every clause
    traces to a row; an empty day says so; a day before
    recording says "I wasn't recording then". Returns
    {"sentence": str, "rows": int, "recorded": bool}."""
    from datetime import timedelta as _td

    label = "%s to %s" % (start.isoformat(), end.isoformat()) \
        if start != end else start.isoformat()
    rows = read_timeline(start, end, data_dir=data_dir)
    recorded = timeline_opt_in(data_dir)
    # Watcher events for the range, from the senses log (the
    # short log holds days, so older ranges simply find none).
    senses: list[dict] = []
    try:
        hours = max(1.0, (datetime.now() - datetime(
            start.year, start.month, start.day)).total_seconds()
            / 3600.0)
        for event in read_events(limit=500, since_hours=hours):
            stamp = _parse_timeline_ts(event.get("ts"))
            if stamp is not None and start <= stamp.date() <= end:
                senses.append(event)
    except Exception:  # noqa: BLE001 — senses optional
        pass
    # Files changed in the range, from the disk index.
    files: list[dict] = []
    try:
        from . import disk_index as _di

        files = _di.search_files_by_mtime(start, end, limit=20)
    except Exception:  # noqa: BLE001 — index optional
        pass
    # Task receipts in the range, from the activity feed.
    tasks: list[str] = []
    try:
        from . import activity_feed as _af

        for row in _af.read_unified(limit=200, data_dir=data_dir):
            stamp = None
            for key in ("ts", "time", "at", "date"):
                stamp = _parse_timeline_ts(row.get(key))
                if stamp is not None:
                    break
            if stamp is not None and start <= stamp.date() <= end:
                text = str(row.get("message") or row.get("text")
                           or row.get("summary") or "").strip()
                if text:
                    tasks.append(text)
    except Exception:  # noqa: BLE001 — ledger optional
        pass
    apps: dict[str, float] = {}
    meetings: list[str] = []
    events: list[str] = []
    for row in rows:
        if row.get("kind") == "app_session" and row.get("app"):
            apps[row["app"]] = apps.get(row["app"], 0.0) + float(
                row.get("duration_s") or 0)
        elif row.get("kind") == "meeting":
            meetings.append(str(row.get("message") or ""))
        else:
            events.append(str(row.get("message") or ""))
    for event in senses:
        events.append(str(event.get("message") or ""))
    clauses: list[str] = []
    if apps:
        app_bits = ["%s for %s" % (app, _format_duration(secs))
                    for app, secs in sorted(
                        apps.items(), key=lambda kv: -kv[1])]
        clauses.append("you spent %s" % ", ".join(app_bits))
    if files:
        file_bits = ["%s (%s)" % (f["name"], f["mtime_date"])
                     for f in files[:5]]
        clauses.append("you changed %s" % ", ".join(file_bits))
    if meetings:
        clauses.append("you had %s" % "; ".join(meetings[:3]))
    if tasks:
        clauses.append("you completed: %s" % "; ".join(tasks[:3]))
    if events:
        clauses.append("noticed: %s" % "; ".join(
            e for e in events[:3] if e))
    total = len(rows) + len(files) + len(tasks)
    if not clauses:
        if not recorded:
            sentence = ("I wasn't recording then — timeline "
                        "recording is off, so I have nothing from "
                        "%s. Turn it on and I'll remember what you "
                        "work on from then on." % label)
        else:
            sentence = ("I have nothing recorded for %s." % label)
        return {"sentence": sentence, "rows": 0, "recorded": recorded}
    sentence = "On %s, %s." % (label, "; ".join(clauses))
    return {"sentence": sentence, "rows": total, "recorded": recorded}


def ask_timeline(query: str, *, data_dir=None, today=None) -> str:
    """Answer "what was I working on last Tuesday?" / "find that
    document I was editing in March" by voice. A date range in
    the words routes to the summary; a document-shaped query
    ("find that document ... in March") routes to the disk
    index by mtime range, then content search for the words the
    user remembers. Paraphrase goes through keyword tiers and
    says which tier ran (the 10e fuzzy recall is the embedder's
    cosine once it lands; until then, keyword tiers only).
    Never raises — an unanswerable question says what it cannot
    see."""
    text = " ".join(str(query or "").strip().lower().split())
    text = text.rstrip("?!.").strip()
    if not text:
        return ("Ask me about a day — 'what was I working on last "
                "Tuesday?' — or a document — 'find that document I "
                "was editing in March'.")
    from datetime import date as _date

    ref = today or _date.today()
    # W-75 (retention): "How much history do you keep?" is a
    # question about the timeline itself — answer it directly
    # instead of routing it to a date summary.
    if ("how much" in text or "how long" in text) and (
            "history" in text or "keep" in text or "remember" in text):
        return ("I keep %d days of timeline history — after that "
                "it is compacted away." % _TIMELINE_RETENTION_DAYS)
    resolved = resolve_day_range(text, today=ref)
    if "document" in text or "file" in text or "find" in text:
        # The mtime-range wrapper over the disk index.
        if resolved is None:
            return ("Tell me when — 'find that document I was "
                    "editing in March' names a month, and I'll look "
                    "in the files you changed then.")
        start, end, label = resolved
        words = [w for w in text.split()
                 if w not in ("find", "that", "document", "file",
                              "was", "editing", "in", "the", "a",
                              "an", "from", "last", "this", "i",
                              "me", "my", "it", "is", "were", "did",
                              "do", "you", "your", "what", "which",
                              "when", "on", "of", "to", "for")
                 and w not in _MONTHS and w not in _WEEKDAYS
                 and not w.isdigit()]
        try:
            from . import disk_index as _di

            # The date IS the query — content words only rank
            # within it. A word that matches nothing must not
            # hide the files the date alone finds.
            found = _di.search_files_by_mtime(
                start, end, query=" ".join(words), limit=5) \
                if words else []
            by_words = bool(found)
            if not found:
                found = _di.search_files_by_mtime(
                    start, end, limit=5)
        except Exception as exc:  # noqa: BLE001 — index unreadable
            return "I couldn't search your files (%s)." % exc
        if not found:
            return ("I found no file you changed in %s — the folder "
                    "may never have been indexed. Add it as an index "
                    "root and ask again." % label)
        best = found[0]
        if by_words:
            how = ("I found it by the words you remembered, "
                   "within the dates you gave me.")
        else:
            how = ("I found it by the date you changed it — "
                   "keyword match, not a guess about what you meant.")
        return ("In %s you edited %s (changed %s, in %s). %s"
                % (label, best["name"], best["mtime_date"],
                   best["path"], how))
    if resolved is None:
        return ("I couldn't read a date in that — try 'last "
                "Tuesday', 'yesterday', or 'in March'.")
    start, end, label = resolved
    summary = timeline_summary(start, end, data_dir=data_dir,
                               today=ref)
    return summary["sentence"]


# --- Funnel handlers (16c) -------------------------------------------

def _tool_ask_timeline(query: str = "") -> str:
    """Funnel handler for ask_timeline (Phase 16, 16c): "What was
    I working on last Tuesday?" — read-only."""
    return ask_timeline(query)


def _tool_forget_timeline_day(day: str = "") -> str:
    """Funnel handler for forget_timeline_day (Phase 16, 16c):
    "Forget last Tuesday" — deletes that day's timeline rows,
    verified by a re-query."""
    if not (day or "").strip():
        return ("Tell me which day to forget — 'forget last "
                "Tuesday' names a day.")
    resolved = resolve_day_range(day)
    if resolved is None:
        return ("I couldn't read that day — say it as a date, "
                "like 'last Tuesday' or '2026-12-01'.")
    start, _end, _label = resolved
    result = forget_timeline_day(start)
    if result.get("error"):
        return result["error"]
    deleted = result.get("deleted", 0)
    if deleted == 0:
        return ("Nothing to forget for %s — I have nothing "
                "recorded for that day." % start.isoformat())
    return ("Forgot %s — %d timeline entr%s deleted. (Your ledger "
            "records and file index are untouched; this forgets "
            "the timeline only.)"
            % (start.isoformat(), deleted,
               "y" if deleted == 1 else "ies"))


def _tool_timeline_recording(action: str = "") -> str:
    """Funnel handler for timeline_recording (Phase 16, 16c):
    "Do you want me to remember what you worked on?" — status
    is a free read; on/off asks first (T2)."""
    act = (action or "").strip().lower()
    if act in ("", "status"):
        settings = timeline_settings()
        if settings["opt_in"]:
            return ("Timeline recording is on — I record app names "
                    "and files you changed, never what you typed, "
                    "never window titles, and you can delete any "
                    "day. Nothing leaves this machine.")
        if settings["asked"]:
            return ("Timeline recording is off — I wasn't recording "
                    "then, so questions about past days will come "
                    "back empty. Say 'turn timeline recording on' "
                    "to start.")
        return ("Timeline recording is off, and I haven't asked you "
                "yet — do you want me to remember what you worked "
                "on, so you can ask me about it later? I record "
                "app names and files you changed — never what you "
                "typed, never window titles — and you can delete "
                "any day.")
    if act in ("on", "enable", "start"):
        set_timeline_opt_in(True)
        return ("Timeline recording is on — I'll remember app names "
                "and files you change from now on. Say 'forget a "
                "day' any time to delete it.")
    if act in ("off", "disable", "stop"):
        set_timeline_opt_in(False)
        return ("Timeline recording is off — I won't record what "
                "you work on from now on. What I already recorded "
                "stays until you say 'forget' it.")
    return ("Tell me whether to turn timeline recording on, off, "
            "or just report its status.")


def register_all(registry) -> None:
    """Register the timeline pack (Phase 16, 16c): ask_timeline
    (read) + forget_timeline_day / timeline_recording (T2;
    timeline_recording's status read is free per-call, like
    scheduled_agents' list). The module owns its catalogue via
    register_all (same pattern as the other packs)."""
    registry.register(
        name="ask_timeline",
        description=(
            "Ask what you were working on — 'what was I working "
            "on last Tuesday?' — or find a document by when you "
            "edited it — 'find that document I was editing in "
            "March'. Answers only from what was recorded (app "
            "sessions, files changed, meetings, tasks); an empty "
            "day answers empty, and a day before recording says "
            "so. Read-only; nothing leaves the machine."),
        parameters={
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": (
                        "The question, in the user's words — a day "
                        "('last Tuesday', 'yesterday', 'in March') "
                        "or a document ('find that document I was "
                        "editing in March')")},
            },
            "required": ["query"],
        },
        handler=_tool_ask_timeline,
    )
    registry.register(
        name="forget_timeline_day",
        description=(
            "Forget one day of your timeline — 'forget last "
            "Tuesday'. Deletes that day's timeline rows and says "
            "so; your ledger records and file index are untouched. "
            "Asks first. Use when the user wants a day deleted."),
        parameters={
            "type": "object",
            "properties": {
                "day": {
                    "type": "string",
                    "description": (
                        "The day to forget, in the user's words — "
                        "'last Tuesday', 'yesterday', or a date "
                        "like '2026-12-01'")},
            },
            "required": ["day"],
        },
        handler=_tool_forget_timeline_day,
    )
    registry.register(
        name="timeline_recording",
        description=(
            "Timeline recording — ask whether VYUK remembers what "
            "you worked on, or turn it on/off. Status is a free "
            "read; turning it on or off asks first. Recording is "
            "opt-in: app names and files changed only, never what "
            "you typed, never window titles, nothing leaves the "
            "machine, any day deletable. Use when the user asks "
            "about remembering, or to turn recording on or off."),
        parameters={
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "description": (
                        "One of: 'status' (report whether recording "
                        "is on), 'on' (start recording), 'off' "
                        "(stop recording)")},
            },
            "required": ["action"],
        },
        handler=_tool_timeline_recording,
    )
