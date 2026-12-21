from pathlib import Path
import os
import re
import time
# INTENTIONAL: cross-part names imported from the helpers module
# (bare-name rule, §2 P3) — these resolve in the defining
# module's globals, not the facade's.
from .skills_system2_helpers import (
    _NOT_WINDOWS,
    _clamp_int,
    _human_size,
    _is_windows,
    _ps_structured,
    _tail,
)
# Mac Phase 6 Group D: the darwin branch routes through the shared
# Mac seam (core/skills_mac.py) — the unified log (``log show``).
# top_processes and search_file_contents are portable (psutil /
# os.walk) and already work on macOS.
from .skills_mac import _is_macos, log_show


# ---------------------------------------------------------------------------
# PROCESSES — what is eating the machine right now (read-only)
# ---------------------------------------------------------------------------


def top_processes(by: str = "memory", count: int = 8) -> str:
    """The heaviest processes right now, by memory (rss) or CPU."""
    mode = (by or "memory").strip().lower()
    if mode not in ("cpu", "memory"):
        return f"Unknown ranking: '{by}'. Use by='cpu' or by='memory'."
    n = _clamp_int(count, 1, 20, 8)
    try:
        import psutil
    except Exception:  # noqa: BLE001
        return ("Couldn't list processes — the psutil package isn't "
                "available in this VYUK install.")
    skipped = 0
    procs = []
    for proc in psutil.process_iter():
        try:
            name = proc.name()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            skipped += 1
            continue
        except Exception:  # noqa: BLE001
            skipped += 1
            continue
        procs.append((proc, name))
    if mode == "cpu":
        # cpu_percent() measures against the PREVIOUS call's baseline:
        # the first call on any process returns a meaningless 0.0 (it is
        # measured from process start / boot). So prime every process,
        # wait a beat, then read — the second reading is a real rate.
        for proc, _name in procs:
            try:
                proc.cpu_percent(None)
            except Exception:  # noqa: BLE001 — vanished already; counted below
                pass
        time.sleep(0.15)
    rows: list[tuple[float, str]] = []
    for proc, name in procs:
        try:
            if mode == "cpu":
                value = float(proc.cpu_percent(None))
                label = (f"{name} (PID {proc.pid}) — "
                         f"{_format_percent(value)} CPU")
            else:
                value = float(proc.memory_info().rss)
                label = (f"{name} (PID {proc.pid}) — "
                         f"{_human_size(int(value))}")
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            skipped += 1
            continue
        except Exception:  # noqa: BLE001
            skipped += 1
            continue
        rows.append((value, label))
    if not rows:
        return ("Couldn't read any process information — every process "
                "was gone or off-limits by the time VYUK looked.")
    rows.sort(key=lambda r: r[0], reverse=True)
    shown = rows[:n]
    if mode == "cpu":
        heading = (f"Top processes by CPU ({len(shown)} of "
                   f"{len(rows)} readable, over a short sampling "
                   "look — a snapshot, not a trend):")
    else:
        total = _human_size(int(sum(v for v, _l in rows)))
        heading = (f"Top processes by memory ({len(shown)} of "
                   f"{len(rows)} readable, using {total} between "
                   "them):")
    lines = [heading]
    lines += [f"• {label}" for _v, label in shown]
    if skipped:
        lines.append(f"…and {skipped} processes couldn't be inspected "
                     "(ended mid-read or access denied).")
    return "\n".join(lines)


def _format_percent(value: float) -> str:
    text = f"{value:.1f}"
    if text.endswith(".0"):
        text = text[:-2]
    return f"{text}%"


# ---------------------------------------------------------------------------
# FILE SEARCH — grep the user's own documents (read-only)
# ---------------------------------------------------------------------------

_SEARCH_DEFAULT_EXTS = {".txt", ".md", ".py", ".log", ".json", ".csv", ".ini"}
_SEARCH_FILE_CAP = 600
_SEARCH_MATCH_CAP = 40
_SEARCH_SIZE_CAP = 2 * 1024 * 1024  # skip files larger than 2 MB


def _clean_search_echo(value, cap=300):
    text = "".join(
        ch for ch in str(value)
        if ch not in "\u200b\u200c\u200d\u200e\u200f\ufeff"
        and not "\u202a" <= ch <= "\u202e"
        and not "\u2066" <= ch <= "\u2069"
        and (ch >= " " or ch in "\t\n\r")
        and not "\x7f" <= ch <= "\x9f")
    text = " ".join(text.split())
    if len(text) > cap:
        text = text[:cap - 3] + "..."
    return text


def search_file_contents(query: str, folder: str = "",
                         extensions: str = "", max_matches: int = 40) -> str:
    """Ranked keyword search across the user's text files: every
    content word of the query must appear in a file (stopwords
    dropped, morphological variants matched, word order free),
    best files first by matching lines; partial matches fill
    the rest and are disclosed. max_matches (default 40, max
    200) raises the per-search match cap; the scan cap stays
    at _SEARCH_FILE_CAP either way."""
    needle_raw = query.strip() if isinstance(query, str) else ""
    if not needle_raw:
        return ("Tell me what text to look for, e.g. search_file_contents "
                "with query='invoice total'.")
    from .memory.knowledge import _query_terms, _term_forms

    terms = _query_terms(needle_raw)
    if not terms:
        return ("That query has no searchable words in it — give me a "
                "word or two from the file you're looking for.")
    term_patterns = []
    for term in terms:
        forms = sorted(_term_forms(term), key=len, reverse=True)
        term_patterns.append(re.compile(
            r"\b(?:" + "|".join(re.escape(f) for f in forms) + r")\b"))
    if folder is not None and not isinstance(folder, str):
        return "The folder to search must be given as text."
    if (folder or "").strip():
        root = Path(folder).expanduser()
    else:
        docs = Path.home() / "Documents"
        root = docs if docs.is_dir() else Path.home()
    # W-31 (15.5 separation): a folder under another profile's
    # data root — or, for a second person, outside what the
    # owner allowed them — is refused here, in the path that
    # reads it, not just defined in core/profiles.py. The
    # refusal names the boundary, never what is inside.
    from . import profiles as _profiles
    from .config import DATA_DIR as _DATA_DIR

    _check = _profiles.check_cross_boundary(_DATA_DIR, str(root))
    if not _check["allowed"]:
        return _check["reason"]
    if not root.is_dir():
        return ("Couldn't search — that folder doesn't exist: "
                + _clean_search_echo(root))
    if extensions is not None and not isinstance(extensions, str):
        return "The file extensions must be given as text."
    ignored_exts = []
    if (extensions or "").strip():
        exts = set()
        for part in extensions.split(","):
            cleaned = part.strip().lower().lstrip(".")
            if cleaned and cleaned.replace("_", "").isalnum():
                exts.add(f".{cleaned}")
            elif part.strip():
                ignored_exts.append(
                    _clean_search_echo(part, 40))
        if not exts:
            return ("Those file extensions could not be read - "
                    "give them like 'txt,md'.")
    else:
        exts = set(_SEARCH_DEFAULT_EXTS)

    match_cap = _clamp_int(max_matches, 1, 200, _SEARCH_MATCH_CAP)
    strict_hits: list[tuple] = []
    partial_hits: list[tuple] = []
    scanned = 0
    examined = 0
    skipped_large = 0
    skipped_binary = 0
    skipped_error = 0
    skipped_protected = 0
    skipped_link = 0
    hit_scan_cap = False
    hit_match_cap = False
    from .funnel.tools_gate_paths import _is_protected_path

    for dirpath, dirnames, filenames in os.walk(root):
        kept_dirs = []
        for dirname in sorted(dirnames):
            if _is_protected_path(str(Path(dirpath) / dirname)):
                skipped_protected += 1
            else:
                kept_dirs.append(dirname)
        dirnames[:] = sorted(kept_dirs)
        for fname in sorted(filenames):
            fpath = Path(dirpath) / fname
            if fpath.suffix.lower() not in exts:
                continue
            if _is_protected_path(str(fpath)):
                skipped_protected += 1
                continue
            if fpath.is_symlink() or not fpath.is_file():
                skipped_link += 1
                continue
            if examined >= _SEARCH_FILE_CAP:
                hit_scan_cap = True
                break
            examined += 1
            try:
                if fpath.stat().st_size > _SEARCH_SIZE_CAP:
                    skipped_large += 1
                    continue
            except OSError:
                skipped_error += 1
                continue
            try:
                with open(fpath, "rb") as fh:
                    head = fh.read(4096)
                    if b"\x00" in head:
                        skipped_binary += 1
                        continue
                    fh.seek(0)
                    # B-30: read with a cap — the stat check above
                    # is not a guarantee: a file that grows between
                    # the stat and the read used to load unboundedly
                    # into memory. One byte past the cap proves it
                    # grew, and it is skipped as large.
                    raw = fh.read(_SEARCH_SIZE_CAP + 1)
                    if len(raw) > _SEARCH_SIZE_CAP:
                        skipped_large += 1
                        continue
            except OSError:
                skipped_error += 1
                continue
            scanned += 1
            text = raw.decode("utf-8", errors="replace")
            try:
                rel = fpath.relative_to(root)
            except ValueError:
                rel = fpath
            lowered = text.lower()
            matched_terms = sum(
                1 for pattern in term_patterns
                if pattern.search(lowered))
            if not matched_terms:
                continue
            best = None
            match_lines = 0
            for lineno, line in enumerate(text.splitlines(), start=1):
                low_line = line.lower()
                line_terms = sum(
                    1 for pattern in term_patterns
                    if pattern.search(low_line))
                if line_terms:
                    match_lines += 1
                    if best is None or line_terms > best[0]:
                        best = (line_terms, lineno,
                                _clean_search_echo(line, 120))
            if best is None:
                continue
            shown_rel = _clean_search_echo(rel)
            hit = (-matched_terms, -match_lines, str(rel).lower(),
                   f"{shown_rel}:{best[1]} — {best[2]}")
            if matched_terms == len(terms):
                strict_hits.append(hit)
            else:
                partial_hits.append(hit)
        if hit_scan_cap:
            break
    strict_hits.sort()
    partial_hits.sort()
    ranked = strict_hits + partial_hits
    partial_shown = 0
    if len(ranked) > match_cap:
        hit_match_cap = True
        ranked = ranked[:match_cap]
    partial_shown = sum(
        1 for hit in ranked if -hit[0] < len(terms))
    matches = [hit[3] for hit in ranked]

    shown_root = _clean_search_echo(root)
    notes = [f"scanned {scanned} file(s) under {shown_root}"]
    if ignored_exts:
        notes.append(
            "ignored unreadable extension(s): "
            + ", ".join(ignored_exts[:5]))
    if hit_scan_cap:
        notes.append(f"stopped at the {_SEARCH_FILE_CAP}-file scan cap — "
                     "not everything was searched")
    if hit_match_cap:
        notes.append(f"showing the best {match_cap} — "
                     "there may be more matches")
    if partial_shown:
        notes.append(f"{partial_shown} match(es) contain only "
                     "some of the words")
    if skipped_large:
        notes.append(f"skipped {skipped_large} file(s) larger than 2 MB")
    if skipped_binary:
        notes.append(f"skipped {skipped_binary} binary-looking file(s)")
    if skipped_error:
        notes.append(f"couldn't open {skipped_error} file(s)")
    if skipped_protected:
        notes.append(
            f"skipped {skipped_protected} protected file(s)/folder(s)")
    if skipped_link:
        notes.append(
            f"skipped {skipped_link} linked file(s), never "
            "followed outside the searched folder")
    summary = "; ".join(notes) + "."
    shown_query = _clean_search_echo(needle_raw, 120)
    if not matches:
        return f"No matches for '{shown_query}' — {summary}"
    head = (f"Found {len(matches)} match(es) for '{shown_query}' "
            f"({summary}):")
    return head + "\n" + "\n".join(f"• {m}" for m in matches)


# ---------------------------------------------------------------------------
# EVENT LOG — what Windows itself has been complaining about (read-only)
# ---------------------------------------------------------------------------

_EVENT_LEVELS = {"errors": "Critical and error", "warnings": "Warning",
                 "all": "All"}


def _system_event_log_mac(chan: str, lvl: str, n: int, h: int) -> str:
    """The macOS side of system_event_log (see its docstring)."""
    lines = log_show(lvl, h, n)
    if lines is None:
        return ("Couldn't read the macOS unified log — the `log` "
                "command didn't answer.")
    window_note = (f" in the last {h} hour{'s' if h != 1 else ''}"
                   if h else " in the last 24 hours")
    if not lines:
        return (f"No {_EVENT_LEVELS[lvl].lower()} events in the "
                f"unified log{window_note} matched.")
    head = (f"{len(lines)} {_EVENT_LEVELS[lvl].lower()} event(s) "
            f"from the macOS unified log{window_note} (the {chan} "
            "channel is the same stream on macOS — there is only "
            "one log):")
    if lvl == "warnings":
        head += ("\n(The unified log has no distinct warning level — "
                 "this is the error/fault/default stream, the "
                 "closest answer.)")
    body = "\n".join(f"• {line[:200]}" for line in lines)
    return head + "\n" + body


def _event_log_command(chan: str, level_filter, n: int, hours: int = 0) -> str:
    """Build the Get-WinEvent command for system_event_log. Pure string
    construction — no PowerShell runs here — so the exact query is
    checkable on any platform. hours <= 0 leaves the command
    byte-identical to the unbounded (no time window) query."""
    hashtable = f"@{{LogName='{chan}'"
    if level_filter:
        hashtable += f"; Level={level_filter}"
    if hours:
        hashtable += f"; StartTime=(Get-Date).AddHours(-{hours})"
    hashtable += "}"
    return (
        f"Get-WinEvent -FilterHashtable {hashtable} -MaxEvents {n} | "
        "ForEach-Object { $m = if ($_.Message) { $_.Message } else { '' }; "
        "$m = $m -replace '[\\r\\n]+', ' '; "
        "$_.TimeCreated.ToString('MMM d HH:mm') + [char]0x1f + $_.Level "
        "+ [char]0x1f + $_.ProviderName "
        "+ [char]0x1f + $m }"
    )


def system_event_log(channel: str = "System", level: str = "errors",
                     count: int = 10, hours: int = 0) -> str:
    """Recent entries from the Windows System or Application event log.
    hours (default 0 = no time limit) restricts the query to entries
    from the last N hours via the FilterHashtable's StartTime.

    Mac: the same question over the unified log (``log show``).
    macOS has ONE log stream, so System and Application are the
    same stream here (the result says so), and the unified log has
    no distinct warning level — 'warnings' reads the error/fault/
    default stream, the closest answer, and says so. hours 0
    means the last 24 hours."""
    chan = (channel or "System").strip().capitalize()
    if chan not in ("System", "Application"):
        return (f"Unknown log channel: '{channel}'. "
                "Use 'System' or 'Application'.")
    lvl = (level or "errors").strip().lower()
    if lvl not in _EVENT_LEVELS:
        return (f"Unknown level filter: '{level}'. "
                "Use 'errors', 'warnings' or 'all'.")
    n = _clamp_int(count, 1, 25, 10)
    h = _clamp_int(hours, 0, 720, 0)
    if _is_macos():
        return _system_event_log_mac(chan, lvl, n, h)
    if not _is_windows():
        return f"The Windows event log only exists on Windows — {_NOT_WINDOWS}"
    level_filter = {"errors": "@(1,2)", "warnings": "@(3)", "all": None}[lvl]
    command = _event_log_command(chan, level_filter, n, h)
    window_note = (f" in the last {h} hour{'s' if h != 1 else ''}"
                   if h else "")
    rc, rows, err = _ps_structured(command, timeout=60)
    if not rows:
        if rc != 0 and "no events were found" in (err or "").lower():
            return (f"No {_EVENT_LEVELS[lvl].lower()} events in the {chan} "
                    f"log{window_note} matched — Windows reported none.")
        if rc != 0:
            return (f"Couldn't read the {chan} event log: "
                    f"{_tail(err) or 'Get-WinEvent failed.'}")
        return (f"No {_EVENT_LEVELS[lvl].lower()} events in the {chan} "
                f"log{window_note} matched.")
    # Severity-first (#44): critical before error before
    # warning, time order kept inside each severity (the
    # rows arrive newest-first and the sort is stable). The
    # header states the time window the rows span.
    level_words = {1: "Critical", 2: "Error", 3: "Warning",
                   4: "Information", 5: "Verbose"}
    rank = {1: 0, 2: 1, 3: 2, 4: 3, 5: 4}

    def _lvl(row):
        try:
            return int(row[1])
        except (IndexError, TypeError, ValueError):
            return 0

    times = [r[0] for r in rows if r]
    window = (f"{times[-1]} – {times[0]}" if times else "")
    ordered = sorted(rows, key=lambda r: rank.get(_lvl(r), 5))
    lines = [f"{len(rows)} {_EVENT_LEVELS[lvl].lower()} event(s) "
             f"from the {chan} log{window_note}"
             + (f" ({window})" if window else "")
             + ", worst first:"]
    for row in ordered:
        when = row[0] if len(row) > 0 else "??:??"
        word = level_words.get(_lvl(row), "Event")
        provider = row[2] if len(row) > 2 else "unknown source"
        message = " ".join(row[3:]) if len(row) > 3 else ""
        lines.append(f"• {when} [{word}] {provider}: {message[:200]}")
    return "\n".join(lines)
