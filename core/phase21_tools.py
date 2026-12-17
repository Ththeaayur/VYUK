"""Phase 21 — The small everyday gaps (build plan §1–§10).

The voice surface for the ten filler items: printing/scanning
(§1), 2FA codes (§2), live collaboration (§3), quick capture
(§4 — lives on the `notes` tool, see core/skills_notes.py),
timers/alarms/reminders (§5), focus mode (§6), terminal/dev
workflows (§7), PC-to-PC remote control (§8, client in
core/companion_client.py), continuous eyes mode (§9, loop in
core/eyes.py), digital legacy (§10).

Every handler verifies its own write in-handler before claiming
it (the Phase 20 precedent): a print is claimed only on queue
evidence, a scan only when the file is on disk, a timer only
when the store re-reads it. Nothing here says "printed" — the
queue is the evidence (plan L-21-2), never the output tray.

Test seam (the phase17_tools / phase20_tools precedent):
production leaves _PHASE21_INJECT empty. Keys: "window" (a
callable taking no arguments -> the foreground window title),
"hotkey" (keys -> result string), "print_file" (path -> result
string), "queue_check" (doc name -> (ok, evidence)), "launch"
(app name -> result string), "click_text" (text -> result
string), "ocr" (path -> text), "sleep" (seconds -> None),
"printers" (no arguments -> get_printers() list or None),
"set_default_printer" (name -> result string),
"screen" (no arguments -> frame bytes, for the eyes loop),
"describe_region" (frame bytes -> description string).
"""

from __future__ import annotations

import datetime
import json
import math
import re
import sys
import time
from pathlib import Path

from .config import DATA_DIR as _DATA_DIR

_PHASE21_INJECT: dict = {}


def _error(reason: str) -> str:
    return json.dumps({"ok": False, "message": reason})


def _ok(message: str, **extra) -> str:
    out = {"ok": True, "message": message}
    out.update(extra)
    return json.dumps(out)


def _is_windows() -> bool:
    return sys.platform.startswith("win")


def _data_file(name: str) -> Path:
    """A Phase 21 settings/state file under the active profile."""
    from .profiles import profile_store_path

    return profile_store_path(name, base=_DATA_DIR)


def _load_json_file(path: Path):
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _save_json_file(path: Path, data: dict) -> bool:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        tmp.replace(path)
        return True
    except OSError:
        return False


# ---------------------------------------------------------------------------
# §1 — Printing and scanning
# ---------------------------------------------------------------------------

_DOC_EXTS = ("docx", "doc", "pdf", "xlsx", "xls", "pptx", "ppt",
             "txt", "md", "odt", "rtf", "csv")
_DOC_RE = re.compile(
    r"([\w][\w\-. ]*\.(?:" + "|".join(_DOC_EXTS) + r"))\b",
    re.IGNORECASE)
_BROWSER_SUFFIXES = (" - Google Chrome", " - Microsoft Edge",
                     " - Mozilla Firefox", " - Brave", " - Opera",
                     " - Chromium")
_SCAN_APP_SHELL_PATH = (
    "shell:AppsFolder\\Microsoft.WindowsScan_8wekyb3d8bbwe!App")
_SCAN_PROFILE_FILE = "phase21-scan-profile.json"
_SCAN_DEFAULT_FOLDER_NAME = "Scans"


def _foreground_window() -> str:
    """The foreground window title, or "" (never raises)."""
    if "window" in _PHASE21_INJECT:
        try:
            return str(_PHASE21_INJECT["window"]() or "").strip()
        except Exception:  # noqa: BLE001 — injected window failed
            return ""
    try:
        from .screen_qa import _default_window

        return str(_default_window() or "").strip()
    except Exception:  # noqa: BLE001 — headless / no window
        return ""


def _press_hotkey(keys: str) -> str:
    if "hotkey" in _PHASE21_INJECT:
        return str(_PHASE21_INJECT["hotkey"](keys))
    from .desktop.control import press_hotkey

    return str(press_hotkey(keys))


def _print_file(path: str) -> str:
    if "print_file" in _PHASE21_INJECT:
        return str(_PHASE21_INJECT["print_file"](path))
    from .skills_plus_apps_files import print_file

    return str(print_file(path))


def _queue_check(doc_name: str):
    """(ok, evidence) for a job for doc_name in the print queue."""
    if "queue_check" in _PHASE21_INJECT:
        return _PHASE21_INJECT["queue_check"](doc_name)
    from .tool_outcome import print_job_queued

    return print_job_queued(doc_name)


def _get_printers():
    if "printers" in _PHASE21_INJECT:
        return _PHASE21_INJECT["printers"]()
    from .skills_system2_devices import get_printers

    return get_printers()


def _set_default_printer(name: str) -> str:
    if "set_default_printer" in _PHASE21_INJECT:
        return str(_PHASE21_INJECT["set_default_printer"](name))
    from .skills_system2_devices import set_default_printer

    return str(set_default_printer(name))


def _click_text(text: str) -> str:
    if "click_text" in _PHASE21_INJECT:
        return str(_PHASE21_INJECT["click_text"](text))
    from .desktop.control_plus_click import click_text

    return str(click_text(text))


def _launch_app(name: str) -> str:
    """Launch an app by name. Production default is os.startfile
    on the app's shell path (the Scan app is a UWP app — Q-21-2
    owns confirming this path on the real PC); on macOS it is
    `open -a <name>`, the same open the rest of the Mac build
    uses to launch apps."""
    if "launch" in _PHASE21_INJECT:
        return str(_PHASE21_INJECT["launch"](name))
    if sys.platform == "darwin":
        try:
            import subprocess

            proc = subprocess.run(["open", "-a", name],
                                  capture_output=True, text=True,
                                  timeout=30)
        except Exception as e:  # noqa: BLE001
            return f"Could not launch {name}: {e}"
        if proc.returncode != 0:
            return ("Could not launch %s: %s"
                    % (name, (proc.stderr or "").strip()
                       or "open reported failure"))
        return f"Launched {name}."
    if not _is_windows():
        return "Launching apps this way is a Windows feature."
    try:
        import os

        target = (_SCAN_APP_SHELL_PATH if name == "Windows Scan"
                  else name)
        os.startfile(target)  # noqa: S606 — Windows-only, guarded above
        return f"Launched {name}."
    except Exception as e:  # noqa: BLE001
        return f"Could not launch {name}: {e}"


def _ocr_file(path: str) -> str:
    if "ocr" in _PHASE21_INJECT:
        return str(_PHASE21_INJECT["ocr"](path))
    from .skills_media_image import ocr_file

    return str(ocr_file(path))


def _sleep(seconds: float) -> None:
    if "sleep" in _PHASE21_INJECT:
        _PHASE21_INJECT["sleep"](seconds)
        return
    time.sleep(seconds)


def _default_search_roots() -> list[Path]:
    """Where a foreground document is looked for: Documents,
    Desktop, Downloads under the user's home."""
    home = Path.home()
    return [home / "Documents", home / "Desktop", home / "Downloads"]


def resolve_foreground_document(window_title: str,
                                search_roots=None) -> dict:
    """Resolve "this" — the foreground window title — to a print
    target. Pure (no OS reads beyond the given roots), so the
    resolution is testable without Windows.

    Returns one of:
      {"kind": "browser", "page": <page title>} — a browser tab;
        print via the print dialog, not a file.
      {"kind": "file", "path": <str>} — exactly one match.
      {"kind": "ambiguous", "filename": ..., "candidates": [str]}
        — the name exists in more than one place; ask, never guess.
      {"kind": "none", "filename": ...} — a filename is in the
        title but no file with that name was found.
      {"kind": "unknown", "title": ...} — no filename in the title
        at all; the handler asks which file.
    """
    title = str(window_title or "").strip()
    if not title or title == "No foreground window found.":
        return {"kind": "unknown", "title": title}
    for suffix in _BROWSER_SUFFIXES:
        if title.endswith(suffix):
            page = title[: -len(suffix)].strip()
            return {"kind": "browser", "page": page or title}
    match = _DOC_RE.search(title)
    if not match:
        return {"kind": "unknown", "title": title}
    filename = match.group(1).strip()
    roots = (search_roots if search_roots is not None
             else _default_search_roots())
    found: list[str] = []
    seen: set[str] = set()
    for root in roots:
        try:
            root = Path(root)
        except Exception:  # noqa: BLE001 — bad root, skip it
            continue
        if not root.is_dir():
            continue
        direct = root / filename
        if direct.is_file():
            key = str(direct.resolve())
            if key not in seen:
                seen.add(key)
                found.append(key)
            continue
        # One level of rglob, capped — a full-tree walk of a big
        # Documents folder is not a print-time operation.
        try:
            visited = 0
            for candidate in root.rglob(filename):
                visited += 1
                if visited > 3000:
                    break
                if candidate.is_file():
                    key = str(candidate.resolve())
                    if key not in seen:
                        seen.add(key)
                        found.append(key)
        except OSError:
            continue
    if len(found) == 1:
        return {"kind": "file", "path": found[0]}
    if len(found) > 1:
        return {"kind": "ambiguous", "filename": filename,
                "candidates": found}
    return {"kind": "none", "filename": filename}


def _check_printer_choice(printer: str = ""):
    """The ambiguity gate (plan §1c): more than one printer and
    no default, with no printer named, is a question — never a
    silent print to the wrong printer. Returns (printer_name,
    error_json): the printer to use ("" = the default), or an
    error to return when the choice must be asked / the printer
    is unknown. A printer that reports Offline / PaperOut /
    PaperJam is refused with the check named, not queued blind."""
    from .skills_system2_devices import printer_bad_status

    printers = _get_printers()
    if printers is None:
        # No read-back (non-Windows in tests, or the cmdlets
        # failed): print_file's own queue check still applies
        # below; the choice gate cannot run without a list.
        return "", None
    if not printers:
        return "", _error("No printers installed on this PC — "
                          "nothing to print to.")
    wanted = str(printer or "").strip()
    if wanted:
        match = [p for p in printers
                 if p["name"].lower() == wanted.lower()]
        if not match:
            names = ", ".join(p["name"] for p in printers)
            return "", _error(
                f"No printer named '{wanted}' — installed printers "
                f"are: {names}.")
        if len(match) > 1:
            return "", _error(
                f"More than one installed printer is named "
                f"'{match[0]['name']}' — rename one in Windows "
                "printer settings so I can tell them apart; "
                "nothing was sent.")
        chosen = match[0]
    else:
        defaults = [p for p in printers if p.get("default")]
        if len(printers) > 1 and not defaults:
            names = ", ".join(p["name"] for p in printers)
            return "", _error(
                "More than one printer is installed and none is "
                f"the default ({names}) — which printer should "
                "this go to?")
        if len(defaults) > 1:
            names = ", ".join(p["name"] for p in defaults)
            return "", _error(
                "More than one printer is flagged as the default "
                f"({names}) — which printer should this go to?")
        chosen = defaults[0] if defaults else printers[0]
    bad = printer_bad_status(chosen.get("status", ""))
    if bad:
        return "", _error(
            f"{chosen['name']} reports {chosen.get('status')} "
            f"({bad}) — check it before printing; nothing was sent.")
    if wanted and not chosen.get("default"):
        changed = _set_default_printer(chosen["name"])
        lowered = changed.lower()
        if ("refused" in lowered or "couldn't" in lowered
                or "could not" in lowered
                or "didn't take" in lowered
                or "no printer named" in lowered):
            return "", _error(
                f"I could not make '{chosen['name']}' the default "
                f"printer ({changed}) — nothing was sent, so it "
                "cannot land on the wrong printer.")
    return chosen["name"], None


def _print_path(path: str, printer: str = "") -> str:
    """print_file + the printer-choice gate. The queue evidence
    is the claim (plan L-21-2): the message says "in the queue",
    never "printed"."""
    _name, gate_error = _check_printer_choice(printer)
    if gate_error is not None:
        return gate_error
    from .funnel.tools_gate_paths import _is_protected_path

    if _is_protected_path(path):
        return _error(
            "That file is protected (credentials, keys or app "
            "secrets), so I will not send it to a printer.")
    result = _print_file(path)
    if str(printer or "").strip() and _name:
        result += (f" It went to '{_name}', which is now the "
                   "default printer.")
    return result


def print_this_handler(path: str = "", printer: str = "") -> str:
    """Print this — the document on screen, the page in the
    browser, or the file given. "This" resolves from the
    foreground window: a browser tab prints via the print dialog
    (Ctrl+P, Enter, queue verified); a document title resolves
    to a file in Documents / Desktop / Downloads. An ambiguous
    "this" is a question, never a guess."""
    given = str(path or "").strip()
    if given:
        return _print_path(given, printer)
    window = _foreground_window()
    resolved = resolve_foreground_document(window)
    kind = resolved["kind"]
    if kind == "browser":
        _name, gate_error = _check_printer_choice(printer)
        if gate_error is not None:
            return gate_error
        opened = _press_hotkey("ctrl+p")
        if not opened.lower().startswith("pressed"):
            return _error(
                "I could not open the print dialog for '%s' (%s) "
                "— nothing was sent." % (resolved["page"], opened))
        _sleep(1.5)
        confirmed = _press_hotkey("enter")
        if not confirmed.lower().startswith("pressed"):
            return _error(
                "The print dialog for '%s' is open but I could "
                "not confirm it (%s) — press Enter yourself to "
                "print, or Escape to cancel."
                % (resolved["page"], confirmed))
        ok, evidence = _queue_check(resolved["page"])
        if ok:
            return _ok(
                "Sent '%s' to the printer — %s. It is in the queue; "
                "check the output tray for the paper."
                % (resolved["page"], evidence),
                page=resolved["page"])
        return _error(
            "I opened the print dialog for '%s' but %s — check the "
            "printer is on and has paper."
            % (resolved["page"], evidence))
    if kind == "file":
        return _print_path(resolved["path"], printer)
    if kind == "ambiguous":
        names = "\n".join("• " + c
                          for c in resolved["candidates"])
        return _error(
            "I found '%s' in more than one place — which one?\n%s"
            % (resolved["filename"], names))
    if kind == "none":
        return _error(
            "The window says '%s', but I couldn't find a file with "
            "that name in Documents, Desktop or Downloads — give me "
            "the file to print." % resolved["filename"])
    return _error(
        "I can't tell what document 'this' is — the foreground "
        "window is '%s'. Give me the file to print, or open the "
        "document first." % (resolved.get("title") or "unknown"))


def printer_status_handler() -> str:
    """How are the printers? Status + pending jobs per printer,
    the default marked — the check that says "offline" or "out of
    paper" before a job is sent (plan §1, gap 2). Read-only."""
    from .skills_system2_devices import printer_status

    return printer_status()


def _scan_profile() -> dict:
    data = _load_json_file(_data_file(_SCAN_PROFILE_FILE))
    if not data:
        return {}
    profile = {}
    colour = str(data.get("colour") or "").strip().lower()
    if colour in ("colour", "greyscale"):
        profile["colour"] = colour
    fmt = str(data.get("format") or "").strip().lower()
    if fmt in ("jpg", "png", "pdf"):
        profile["format"] = fmt
    try:
        dpi = int(data.get("dpi") or 0)
    except (TypeError, ValueError):
        dpi = 0
    if 50 <= dpi <= 2400:
        profile["dpi"] = dpi
    return profile


def _save_scan_profile(profile: dict) -> bool:
    return _save_json_file(_data_file(_SCAN_PROFILE_FILE), profile)


def _default_scan_folder() -> Path:
    home = Path.home()
    pictures = home / "Pictures"
    return pictures / _SCAN_DEFAULT_FOLDER_NAME


def scan_page_handler(output_folder: str = "", read_back: bool = False,
                      colour: str = "", dpi: int = 0,
                      format: str = "", wait_s: float = 90) -> str:
    """Scan this page: launch the Windows Scan app, click Scan,
    wait for the file to land in the scan folder, name it. The
    scan profile (colour / DPI / format) is asked once on first
    use and recorded; later runs reuse it silently. With
    read_back, an image scan is read aloud via local Tesseract
    OCR; a scanned PDF stays honestly unreadable (plan L-21-1).
    The flatbed step is physical — the owner puts the page on
    the scanner (L-21-3)."""
    if not _is_windows() and "launch" not in _PHASE21_INJECT:
        if sys.platform == "darwin":
            # The full flow (launch Image Capture, click Scan,
            # wait for the file) needs the Mac click leg + a
            # real-Mac check of Image Capture's UI — M3's. Until
            # then the refusal points at the Mac app, not a
            # Windows PC the owner may not have.
            return _error(
                "Scanning drives the Windows Scan app, and this "
                "system is macOS — scan the page in Image Capture "
                "instead (Applications → Image Capture), save it, "
                "and I can read the file once it's saved.")
        return _error(
            "Scanning drives the Windows Scan app, and this system "
            "is not Windows — put the page on the scanner on the "
            "Windows PC and ask there.")
    import math

    try:
        wait_value = float(wait_s)
    except (TypeError, ValueError):
        return _error("The scan wait must be a number of seconds.")
    if not math.isfinite(wait_value) or wait_value <= 0:
        return _error("The scan wait must be a positive number "
                      "of seconds.")
    wait_value = min(wait_value, 600.0)
    profile = _scan_profile()
    given = {}
    colour_value = str(colour or "").strip().lower()
    if colour_value:
        if colour_value not in ("colour", "greyscale"):
            return _error(
                f"I scan in colour or greyscale, not "
                f"'{colour_value}' — nothing was scanned.")
        given["colour"] = colour_value
    if dpi not in (0, "", None):
        if isinstance(dpi, bool):
            return _error("Scan DPI must be a number like 300.")
        try:
            dpi_value = int(dpi)
        except (TypeError, ValueError):
            return _error("Scan DPI must be a number like 300.")
        if not 50 <= dpi_value <= 2400:
            return _error(
                f"Scan DPI {dpi_value} is outside the usable "
                "range 50 to 2400 — nothing was scanned.")
        given["dpi"] = dpi_value
    format_value = str(format or "").strip().lower()
    if format_value:
        if format_value not in ("jpg", "png", "pdf"):
            return _error(
                f"I save scans as jpg, png or pdf, not "
                f"'{format_value}' — nothing was scanned.")
        given["format"] = format_value
    if given and any(given.get(k) != profile.get(k) for k in given):
        profile = {**profile, **given}
        _save_scan_profile(profile)
    missing = [key for key in ("colour", "dpi", "format")
               if key not in profile]
    if missing:
        asks = {"colour": "colour or greyscale",
                "dpi": "the DPI (e.g. 300)",
                "format": "jpg, png or pdf"}
        wanted = ", ".join(asks[key] for key in missing)
        return _error(
            "First scan — how should I scan it? Say "
            + wanted
            + " — I'll remember it and won't ask again.")
    folder = (Path(str(output_folder)).expanduser()
              if str(output_folder or "").strip()
              else _default_scan_folder())
    try:
        folder.mkdir(parents=True, exist_ok=True)
        before = {p.name for p in folder.iterdir() if p.is_file()}
    except OSError as e:
        return _error(f"Could not open the scan folder {folder}: {e}")
    started = time.monotonic()
    launched = _launch_app("Windows Scan")
    if launched.startswith("Could not launch"):
        return _error(launched + " Is the Windows Scan app installed?")
    clicked = _click_text("Scan")
    lowered = clicked.lower()
    if ("could not find" in lowered or "unavailable" in lowered
            or "isn't available" in lowered
            or "no readable words" in lowered
            or "ocr failed" in lowered
            or "no text given" in lowered):
        return _error(
            "The Windows Scan app is open but I could not start "
            f"the scan ({clicked}) Check the scanner is on and "
            "selected in the app, then try again.")
    deadline = started + max(1.0, wait_value)
    scan_suffixes = (".jpg", ".jpeg", ".png", ".pdf", ".bmp",
                     ".tif", ".tiff")
    seen_sizes: dict[str, int] = {}
    found: list[Path] = []
    while time.monotonic() < deadline:
        try:
            now_files = [p for p in folder.iterdir() if p.is_file()]
        except OSError:
            now_files = []
        candidates = [p for p in now_files
                      if p.name not in before
                      and p.suffix.lower() in scan_suffixes]
        stable = []
        for candidate in candidates:
            try:
                size = candidate.stat().st_size
            except OSError:
                continue
            if size > 0 and seen_sizes.get(candidate.name) == size:
                stable.append(candidate)
            seen_sizes[candidate.name] = size
        if stable:
            found = stable
            break
        _sleep(2.0)
    if not found:
        return _error(
            "No scan file appeared in %s after %.0f seconds — check "
            "the page is on the flatbed and the scanner is on, then "
            "try again." % (folder, wait_value))
    found.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    newest = found[0]
    message = ("Scanned to %s (%d page%s in this run)."
               % (newest.name, len(found),
                  "" if len(found) == 1 else "s"))
    suffix = newest.suffix.lower()
    if read_back:
        if suffix in (".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff"):
            text = _ocr_file(str(newest))
            message += " It reads: " + text
        elif suffix == ".pdf":
            message += (" It is a scanned PDF, so its text can't be "
                        "read back yet — scanned pages are images "
                        "(plan L-21-1).")
        else:
            message += " I can't read back a %s file." % suffix
    return _ok(message, file=str(newest), pages=len(found),
               profile=profile)


# ---------------------------------------------------------------------------
# §5 — Timers, alarms, people reminders
# ---------------------------------------------------------------------------

_CLOCK_RE = re.compile(
    r"^\s*(\d{1,2})(?::(\d{2}))?\s*([ap]\.?m\.?)?\s*$", re.IGNORECASE)
_TRIGGER_ONLY_DAYS = 365


def _now() -> datetime.datetime:
    """Now (local, naive). Injectable for tests."""
    if "now" in _PHASE21_INJECT:
        return _PHASE21_INJECT["now"]()
    return datetime.datetime.now()


def _parse_clock_time(text: str):
    """("7", "7:30", "7pm", "7:30pm", "19:30") -> (hour, minute),
    or None when the text is not a clock time."""
    match = _CLOCK_RE.match(str(text or ""))
    if not match:
        return None
    hour = int(match.group(1))
    minute = int(match.group(2) or 0)
    ampm = (match.group(3) or "").replace(".", "").lower()
    if minute > 59:
        return None
    if ampm:
        if hour < 1 or hour > 12:
            return None
        if ampm == "pm" and hour != 12:
            hour += 12
        elif ampm == "am" and hour == 12:
            hour = 0
    elif hour > 23:
        return None
    return hour, minute


def _parse_date(text: str, now: datetime.datetime):
    """("today", "tomorrow", "YYYY-MM-DD") -> a date, or None."""
    raw = str(text or "").strip().lower()
    if raw in ("", "today"):
        return now.date()
    if raw == "tomorrow":
        return now.date() + datetime.timedelta(days=1)
    try:
        return datetime.date.fromisoformat(raw)
    except ValueError:
        return None


def _fmt_time(when: datetime.datetime) -> str:
    if when.tzinfo is not None:
        when = when.astimezone().replace(tzinfo=None)
    return when.strftime("%I:%M %p").lstrip("0")


def _fmt_when(when: datetime.datetime, now: datetime.datetime) -> str:
    """'today at 3:40 PM' / 'tomorrow at 7:00 AM' / a dated time.
    An aware `when` is rendered in current local time, so an
    alarm set before travelling shows the wall time where the
    user now is, never the old zone's numbers."""
    if when.tzinfo is not None:
        when = when.astimezone().replace(tzinfo=None)
    if now.tzinfo is not None:
        now = now.astimezone().replace(tzinfo=None)
    if when.date() == now.date():
        return "today at " + _fmt_time(when)
    if when.date() == now.date() + datetime.timedelta(days=1):
        return "tomorrow at " + _fmt_time(when)
    return when.strftime("%Y-%m-%d at ") + _fmt_time(when)


def _resolve_timer_when(duration_minutes=None, at="", date="",
                       repeat="", now=None):
    """Resolve the set_timer inputs to (fire_at, store, repeat_kind,
    error). Pure — the clock/date math is testable without stores.

    store is "alarm" (AlarmStore, clock time, no date, no repeat,
    no trigger) or "scheduler" (everything else). A duration is a
    one-shot timer; a clock time with no date is an alarm; a date
    + time is a reminder; a repeat needs a clock time. A trigger
    is handled by the caller (it forces the scheduler)."""
    now = now or _now()
    repeat_kind = str(repeat or "").strip().lower()
    if repeat_kind and repeat_kind not in ("daily", "weekly", "monthly"):
        return None, None, None, (
            "Repeat must be daily, weekly or monthly — "
            f"'{repeat}' isn't one.")
    has_duration = duration_minutes is not None and (
        str(duration_minutes).strip() != "")
    has_at = bool(str(at or "").strip())
    has_date = bool(str(date or "").strip())
    if has_duration and (has_at or has_date):
        return None, None, None, (
            "Give either a duration ('20 minutes') or a time "
            "('at 7'), not both.")
    if has_duration:
        if isinstance(duration_minutes, bool):
            return None, None, None, (
                "A timer needs a positive number of minutes.")
        try:
            minutes = float(duration_minutes)
        except (TypeError, ValueError):
            return None, None, None, (
                f"'{duration_minutes}' isn't a number of minutes.")
        if not math.isfinite(minutes) or minutes <= 0 \
                or minutes > 366 * 24 * 60:
            return None, None, None, (
                "A timer needs a positive number of minutes, "
                "up to a year.")
        if repeat_kind:
            return None, None, None, (
                "A repeating timer needs a clock time ('at 7, "
                "daily'), not a duration.")
        return (now + datetime.timedelta(minutes=minutes),
                "scheduler", None, None)
    if not has_at:
        if has_date:
            return None, None, None, (
                "A date needs a time too — say 'tomorrow at 9'.")
        return None, None, None, (
            "Say how long ('20 minutes') or what time ('at 7').")
    clock = _parse_clock_time(at)
    if clock is None:
        return None, None, None, (
            f"'{at}' isn't a time I can read — say '7', '7:30', "
            "'7pm' or '19:30'.")
    day = _parse_date(date, now)
    if day is None:
        return None, None, None, (
            f"'{date}' isn't a date I can read — say 'today', "
            "'tomorrow' or '2026-12-07'.")
    fire_at = datetime.datetime.combine(day, datetime.time(*clock))
    if not has_date and fire_at <= now:
        # Next occurrence: a past time today means tomorrow — this
        # holds for repeats too (a daily 7 am alarm set at 3 pm
        # starts tomorrow, it does not refuse).
        fire_at += datetime.timedelta(days=1)
    if fire_at <= now:
        return None, None, None, (
            f"{_fmt_when(fire_at, now)} has already passed.")
    if has_date or repeat_kind:
        return fire_at, "scheduler", repeat_kind or None, None
    return fire_at, "alarm", None, None


def _scheduler():
    """The ProactiveScheduler singleton (injectable for tests)."""
    if "scheduler" in _PHASE21_INJECT:
        return _PHASE21_INJECT["scheduler"]()
    from .scheduler import scheduler

    return scheduler


def _alarm_store():
    """The AlarmStore over the daily store (injectable for tests)."""
    if "alarms" in _PHASE21_INJECT:
        return _PHASE21_INJECT["alarms"]()
    from .daily_alarms import AlarmStore
    from .w7_wiring_daily import daily_store_path

    return AlarmStore(str(daily_store_path()))


def set_timer_handler(duration_minutes=None, at: str = "",
                      date: str = "", repeat: str = "",
                      message: str = "", trigger_from: str = "") -> str:
    """One voice surface for timers, alarms and reminders over the
    existing stores (§5c): a duration is a one-shot timer, a clock
    time is an alarm, a date + time is a reminder, a repeat is a
    repeating reminder. trigger_from ("mom") stores a call trigger
    on the reminder — it fires when Phase 14's call watcher sees
    a call from that contact; until then the reminder also sits
    at its dated time. Alarms carry the honest wake caveat
    (L-21-12): VYUK cannot wake a sleeping PC."""
    now = _now()
    contact = " ".join(str(trigger_from or "").split())[:100]
    text = " ".join(str(message or "").split())[:500]
    has_time = (duration_minutes is not None
                and str(duration_minutes).strip() != "") \
        or bool(str(at or "").strip()) \
        or bool(str(date or "").strip()) \
        or bool(str(repeat or "").strip())
    if contact and not has_time:
        # Trigger-only: "remind me when mom calls" has no time.
        # The store needs a fire time, so the reminder sits a year
        # out; the trigger fires first (and the message says so).
        fire_at = now + datetime.timedelta(days=_TRIGGER_ONLY_DAYS)
        label = "When %s calls: %s" % (contact, text or "remind me")
        try:
            stored = _scheduler().add_reminder(
                label, fire_at, text,
                trigger={"kind": "call", "from": contact})
        except ValueError as e:
            return _error(str(e))
        return _ok(
            "Stored — I'll remind you when %s calls%s. The call "
            "trigger isn't live yet (it lands with the calling "
            "work), so this also sits as a reminder for %s; it "
            "fires on the call first once the trigger is live."
            % (contact, (": " + text) if text else "",
               _fmt_when(fire_at, now)),
            label=stored, fires_at=fire_at.isoformat(),
            trigger={"kind": "call", "from": contact})
    fire_at, store, repeat_kind, error = _resolve_timer_when(
        duration_minutes, at, date, repeat, now)
    trigger = None
    if contact:
        # Triggers live on scheduler reminders only (plan §5c);
        # an alarm-shaped request with a trigger becomes one.
        trigger = {"kind": "call", "from": contact}
        store = "scheduler"
    if error is not None:
        return _error(error)
    if store == "alarm" and trigger is None:
        label = text or "Alarm"
        alarm = _alarm_store().add(label, fire_at, text)
        return _ok(
            "Alarm set for %s — I'll wake you then. If the PC is "
            "asleep I won't be running, so leave it on, or use "
            "your phone alarm — I can't wake a sleeping PC."
            % _fmt_when(fire_at, now),
            alarm_id=alarm.id, fires_at=fire_at.isoformat())
    label = text or ("Timer" if store == "scheduler"
                     and duration_minutes is not None else "Reminder")
    if trigger is not None:
        label = "When %s calls: %s" % (contact, text or "remind me")
    try:
        stored = _scheduler().add_reminder(
            label, fire_at, text, repeat=bool(repeat_kind),
            repeat_kind=repeat_kind or "daily", trigger=trigger)
    except ValueError as e:
        return _error(str(e))
    trigger_note = ""
    if trigger is not None:
        trigger_note = (" It also fires when %s calls."
                        % trigger["from"])
    if duration_minutes is not None:
        return _ok(
            "Timer set for %s — I'll tell you at %s%s.%s"
            % (_fmt_duration(float(duration_minutes)),
               _fmt_time(fire_at),
               (": " + text) if text else "",
               trigger_note),
            label=stored, fires_at=fire_at.isoformat(),
            trigger=trigger)
    if repeat_kind:
        return _ok(
            "Reminder set — %s, every %s%s.%s"
            % (_fmt_when(fire_at, now), repeat_kind,
               (": " + text) if text else "", trigger_note),
            label=stored, fires_at=fire_at.isoformat(),
            repeat=repeat_kind, trigger=trigger)
    return _ok(
        "Reminder set for %s%s.%s"
        % (_fmt_when(fire_at, now), (": " + text) if text else "",
           trigger_note),
        label=stored, fires_at=fire_at.isoformat(),
        trigger=trigger)


def _fmt_duration(minutes: float) -> str:
    if minutes < 60:
        return "%g minute%s" % (minutes, "" if minutes == 1 else "s")
    hours = minutes / 60
    return "%g hour%s" % (hours, "" if hours == 1 else "s")


def list_timers_handler() -> str:
    """What is waiting? Timers, alarms and reminders in one view
    — the scheduler rows plus the pending alarms, with call
    triggers shown. Fired / missed alarms are listed too, so a
    ringing alarm can be snoozed or dismissed by voice. Read-only."""
    now = _now()
    lines: list[str] = []
    try:
        reminders = _scheduler().get_all_reminders()
    except Exception as e:  # noqa: BLE001 — list what can be listed
        reminders = []
        lines.append(f"(reminders couldn't be read: {e})")
    for row in reminders:
        when = row.get("fire_at") or "?"
        trigger = row.get("trigger") or None
        suffix = ""
        if trigger:
            suffix = " — when %s calls" % trigger.get("from")
        if row.get("repeat"):
            suffix += " (every %s)" % row.get("repeat_kind")
        lines.append("• %s — %s%s" % (
            row.get("label") or row.get("message") or "Reminder",
            when, suffix))
    try:
        alarms = _alarm_store().list()
    except Exception as e:  # noqa: BLE001
        alarms = []
        lines.append(f"(alarms couldn't be read: {e})")
    for alarm in alarms:
        if alarm.status == "pending":
            lines.append("• Alarm: %s — %s" % (
                alarm.label, _fmt_when(alarm.fire_at, now)))
        elif alarm.status in ("fired", "missed"):
            lines.append("• Alarm %s: %s — say 'snooze' or 'dismiss'"
                         % (alarm.status, alarm.label))
    if not lines:
        return "Nothing is waiting — no timers, alarms or reminders."
    if len(lines) > 50:
        lines = lines[:50] + [
            f"\u2026and {len(lines) - 50} more waiting."]
    return "Waiting:\n" + "\n".join(lines)


def _resolve_fired_alarm(alarm_id: str):
    """The fired/missed alarm to snooze or dismiss. Matches by id
    or by label (the owner speaks a label, not a uuid). Returns
    (alarm, error_json)."""
    wanted = str(alarm_id or "").strip().lower()
    ringing = [a for a in _alarm_store().list()
               if a.status in ("fired", "missed")]
    if wanted:
        exact = [a for a in ringing
                 if a.id.lower() == wanted
                 or a.label.lower() == wanted]
        if len(exact) == 1:
            return exact[0], None
        if len(exact) > 1:
            names = ", ".join(a.label for a in exact)
            return None, _error(
                "More than one ringing alarm is called "
                f"'{alarm_id}' — which one? {names}")
        partial = [a for a in ringing
                   if wanted in a.label.lower()]
        if len(partial) == 1:
            return partial[0], None
        if len(partial) > 1:
            names = ", ".join(a.label for a in partial)
            return None, _error(
                f"'{alarm_id}' matches more than one ringing "
                f"alarm — which one? {names}")
        names = ", ".join(a.label for a in ringing) or "none"
        return None, _error(
            f"No ringing alarm matches '{alarm_id}' — ringing now: "
            f"{names}.")
    if not ringing:
        return None, _error("No alarm is ringing right now.")
    if len(ringing) > 1:
        names = ", ".join(a.label for a in ringing)
        return None, _error(
            "More than one alarm is ringing — which one? " + names)
    return ringing[0], None


def snooze_alarm_handler(alarm_id: str = "", minutes: int = 10) -> str:
    """Snooze a ringing alarm (10 minutes by default)."""
    if isinstance(minutes, bool):
        return _error("Snooze needs a whole number of minutes, "
                      "1 to 1440.")
    try:
        mins = int(minutes)
    except (TypeError, ValueError):
        return _error("Snooze needs a whole number of minutes, "
                      "1 to 1440.")
    if float(minutes) != mins or not 1 <= mins <= 1440:
        return _error("Snooze needs a whole number of minutes, "
                      "1 to 1440.")
    alarm, error = _resolve_fired_alarm(alarm_id)
    if error is not None:
        return error
    snoozed = _alarm_store().snooze(alarm.id, mins, now=_now())
    if snoozed is None:
        return _error(f"Couldn't snooze '{alarm.label}' — it may "
                      "already be dismissed.")
    return _ok("Snoozed '%s' for %d minutes — I'll wake you at %s."
               % (alarm.label, mins, _fmt_time(snoozed.fire_at)),
               alarm_id=alarm.id)


def dismiss_alarm_handler(alarm_id: str = "") -> str:
    """Dismiss a ringing (fired / missed) alarm."""
    alarm, error = _resolve_fired_alarm(alarm_id)
    if error is not None:
        return error
    if not _alarm_store().dismiss(alarm.id):
        return _error(f"Couldn't dismiss '{alarm.label}'.")
    return _ok("Dismissed '%s'." % alarm.label, alarm_id=alarm.id)


def cancel_timer_handler(label: str = "") -> str:
    """Cancel a timer or reminder by its label (alarms by label
    too). No label lists what is waiting to pick from."""
    wanted = str(label or "").strip()
    if not wanted:
        return _error(
            "Which one? " + list_timers_handler())
    if _scheduler().cancel_reminder(wanted):
        return _ok("Cancelled '%s'." % wanted)
    matches = [a for a in _alarm_store().list(status="pending")
               if a.label.lower() == wanted.lower()]
    if len(matches) > 1:
        now = _now()
        times = ", ".join(_fmt_when(a.fire_at, now) for a in matches)
        return _error(
            f"{len(matches)} alarms are called '{wanted}' "
            f"({times}) — cancelling one by name would pick "
            "blindly, so none was cancelled. Rename one or "
            "dismiss them as they ring.")
    if matches and _alarm_store().cancel(matches[0].id):
        return _ok("Cancelled the alarm '%s'." % matches[0].label)
    return _error(f"Nothing waiting is called '{wanted}' — "
                  + list_timers_handler())


# ---------------------------------------------------------------------------
# §7 — Terminal / developer workflows
# ---------------------------------------------------------------------------

_DEV_SETTINGS_FILE = "phase21-dev.json"
_DEV_WORKFLOWS = ("run_tests", "git_status", "build", "what_changed")
_JOB_ID_RE = re.compile(r"job-\d+")
_TEST_SUMMARY_RE = re.compile(
    r"(\d+)\s+passed(?:,\s*(\d+)\s+failed)?")
_FAILED_LINE_RE = re.compile(
    r"^(?:FAILED|ERROR)\s+(\S+)", re.MULTILINE)


def _run_command(command: str, cwd: str | None = None) -> str:
    """run_command (injectable: "run"). The trust layer still
    applies — the refuse list and the confirm gate are not
    bypassed by the named workflows."""
    if "run" in _PHASE21_INJECT:
        return str(_PHASE21_INJECT["run"](command, cwd))
    from .desktop.control_shell import run_command

    return str(run_command(command, cwd=cwd))


def _bg_start(command: str, cwd: str | None = None) -> str:
    if "bg_start" in _PHASE21_INJECT:
        return str(_PHASE21_INJECT["bg_start"](command, cwd))
    from .desktop.control_shell import start_background_command

    return str(start_background_command(command, cwd=cwd))


def _bg_wait(job_id: str, timeout: float = 120) -> str:
    if "bg_wait" in _PHASE21_INJECT:
        return str(_PHASE21_INJECT["bg_wait"](job_id, timeout))
    from .desktop.control_shell import wait_background_job

    return str(wait_background_job(job_id, timeout=timeout))


def _load_dev_settings() -> dict:
    return _load_json_file(_data_file(_DEV_SETTINGS_FILE)) or {}


def _save_dev_settings(settings: dict) -> bool:
    return _save_json_file(_data_file(_DEV_SETTINGS_FILE), settings)


def _resolve_dev_repo(repo: str = "") -> tuple[str | None, str | None]:
    """The repo the workflows run in: the param wins and is
    recorded; else the recorded repo; else None (ask). Returns
    (repo_path, error). A recorded repo that no longer exists is
    forgotten and asked again — a stale path must never run a
    command in the wrong directory (plan §7c)."""
    settings = _load_dev_settings()
    given = str(repo or "").strip()
    if given:
        path = Path(given).expanduser()
        if not path.is_dir():
            return None, f"'{given}' isn't a folder I can use."
        settings["repo"] = str(path)
        _save_dev_settings(settings)
        return str(path), None
    recorded = str(settings.get("repo") or "").strip()
    if recorded:
        if Path(recorded).is_dir():
            return recorded, None
        settings.pop("repo", None)
        _save_dev_settings(settings)
    return None, ("Which folder is the project? Say the repo path "
                  "once and I'll remember it — commands run in the "
                  "wrong directory are the classic foot-gun.")


def _summarise_test_output(output: str) -> str:
    """The verdict + failing names from a pytest -q run, never the
    whole log. Speaks the verdict first; on failure names the
    failing tests and offers the fix-a-bug chain (Phase 13)."""
    text = str(output or "")
    match = _TEST_SUMMARY_RE.search(text)
    failed = _FAILED_LINE_RE.findall(text)
    if match:
        passed = int(match.group(1))
        failed_n = int(match.group(2) or 0)
        if failed_n == 0 and not failed:
            return (f"{passed} passed, none failed.")
        names = ", ".join(failed[:5])
        extra = (f" (and {len(failed) - 5} more)"
                 if len(failed) > 5 else "")
        return (f"{passed} passed, {failed_n or len(failed)} failed"
                + (f" — failing: {names}{extra}." if names else ".")
                + " Want me to run the fix-a-bug chain on the first "
                  "failure?")
    if "failed" in text.lower() or "error" in text.lower():
        names = ", ".join(failed[:5])
        return ("The run failed but I couldn't read a pass/fail "
                "count from the output"
                + (f" — failing: {names}." if names else "."))
    return ("The run finished but I couldn't read a pass/fail "
            "count — the tail says: " + text.strip()[-300:])


def _summarise_git_status(output: str) -> str:
    """'git status --short' -> the changed files, top 5 + count."""
    files = [ln[3:].strip() for ln in str(output or "").splitlines()
             if len(ln) > 3 and ln[2] == " "]
    if not files:
        return "Working tree clean — nothing changed."
    shown = ", ".join(files[:5])
    extra = (f" (and {len(files) - 5} more)"
             if len(files) > 5 else "")
    return (f"{len(files)} file{'s' if len(files) != 1 else ''} "
            f"changed: {shown}{extra}.")


def _summarise_what_changed(output: str) -> str:
    """'git log --oneline -5' + 'git diff --stat' -> one spoken
    summary: the recent commits, then the uncommitted diff stat."""
    text = str(output or "")
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return "Nothing to report — no recent commits, no diff."
    commits = [ln for ln in lines
               if re.match(r"^[0-9a-f]{7,}\s", ln)][:5]
    stats = [ln for ln in lines
             if "changed" in ln and ("insertion" in ln
                                     or "deletion" in ln)]
    parts = []
    if commits:
        parts.append("Recent: " + "; ".join(commits))
    if stats:
        parts.append("Uncommitted: " + stats[-1])
    return " ".join(parts) if parts else " ".join(lines[:5])


def _discover_build_command(repo: str):
    """The repo's build command, from its own files: package.json
    scripts.build, or a Makefile `build` target. Returns the
    command or None (ask the owner, then record it)."""
    root = Path(repo)
    package = root / "package.json"
    if package.is_file():
        try:
            data = json.loads(package.read_text(encoding="utf-8"))
            build = (data.get("scripts") or {}).get("build")
            if isinstance(build, str) and build.strip():
                return "npm run build"
        except (OSError, ValueError):
            pass
    makefile = root / "Makefile"
    if makefile.is_file():
        try:
            text = makefile.read_text(encoding="utf-8",
                                      errors="ignore")
            if re.search(r"^build\s*:", text, re.MULTILINE):
                return "make build"
        except OSError:
            pass
    return None


def dev_workflow_handler(workflow: str = "", repo: str = "",
                         build_command: str = "",
                         timeout_s: float = 120) -> str:
    """The everyday developer half (§7): four named workflows over
    run_command + background jobs — no new workflow system, the
    routines ARE the named surface.

    run_tests: pytest -q in the background, verdict + failing
      names spoken when it finishes.
    git_status: git status --short, top 5 files + count.
    build: the repo's build command (discovered, else asked once
      and recorded — the command comes from the owner's voice,
      never from screen content).
    what_changed: git log --oneline -5 + git diff --stat.

    Provenance (Phase 18, plan P-21-7d): there is NO arbitrary
    command parameter — the workflows are fixed templates, so a
    command arriving from screen, file or web content cannot be
    run. Destructive verbs (reset --hard, clean -fd, push
    --force) are not in the named set; run_command's refuse list
    still applies to every command run. Interactive TUIs (vim,
    prompts) do not work through this path (L-21-18): the honest
    answer is to open a terminal instead."""
    name = str(workflow or "").strip().lower()
    if name not in _DEV_WORKFLOWS:
        return _error(
            "Workflows are 'run_tests', 'git_status', 'build' and "
            f"'what_changed' — '{workflow}' isn't one.")
    repo_path, error = _resolve_dev_repo(repo)
    if error is not None:
        return _error(error)
    if name == "run_tests":
        started = _bg_start("pytest -q", cwd=repo_path)
        match = _JOB_ID_RE.search(started)
        if not match:
            # The start itself refused (trust layer) or failed.
            return _error(started)
        waited = _bg_wait(match.group(0), timeout=float(timeout_s or 120))
        if "still running" in waited:
            return _ok(waited + " I'll keep watching it — ask me "
                       "for the result.", job=match.group(0))
        return _ok("Tests: " + _summarise_test_output(waited),
                   job=match.group(0))
    if name == "git_status":
        out = _run_command("git status --short", cwd=repo_path)
        if out.startswith("Refused") or "Could not run" in out:
            return _error(out)
        return _ok("Git status: " + _summarise_git_status(out))
    if name == "build":
        settings = _load_dev_settings()
        command = str(build_command or "").strip()
        if command:
            settings["build_command"] = command
            _save_dev_settings(settings)
        else:
            command = str(settings.get("build_command") or "").strip()
        if not command:
            command = _discover_build_command(repo_path) or ""
            if command:
                settings["build_command"] = command
                _save_dev_settings(settings)
        if not command:
            return _error(
                "What builds this repo? Say the command (e.g. "
                "'npm run build' or 'make build') and I'll remember "
                "it — I won't guess a build command.")
        out = _run_command(command, cwd=repo_path)
        if out.startswith("Refused") or "Could not run" in out:
            return _error(out)
        tail = out.strip().splitlines()
        verdict = tail[-1].strip() if tail else "(no output)"
        return _ok("Build ran '%s'. Last line: %s"
                   % (command, verdict))
    # what_changed
    log = _run_command("git log --oneline -5", cwd=repo_path)
    diff = _run_command("git diff --stat", cwd=repo_path)
    if (log.startswith("Refused") or "Could not run" in log):
        return _error(log)
    if (diff.startswith("Refused") or "Could not run" in diff):
        return _error(diff)
    return _ok(_summarise_what_changed(log + "\n" + diff))


# ---------------------------------------------------------------------------
# §3 — Live collaboration
# ---------------------------------------------------------------------------

# Per-app anchor map (plan §3c): the Share button's visible name
# and the "you are sharing" marker, as DATA, not code — an app
# redesign changes one entry, not the chain. These names are the
# field check's to confirm (Q-21-6: which meeting app the owner
# actually uses); a missed anchor is an honest ask, never a blind
# click (L-21-8).
_SHARE_ANCHORS = {
    "teams": {
        "share_names": ("Share", "Share content", "Share screen"),
        "stop_names": ("Stop sharing",),
        "sharing_markers": ("you are sharing", "you're sharing",
                            "sharing your screen"),
    },
    "zoom": {
        "share_names": ("Share Screen",),
        "stop_names": ("Stop Share",),
        "sharing_markers": ("you are sharing",
                            "sharing your screen"),
    },
    "meet": {
        "share_names": ("Present now", "Share screen"),
        "stop_names": ("Stop presenting",),
        "sharing_markers": ("you are presenting",
                            "presenting now"),
    },
}
_MEETING_APP_TITLES = (
    ("teams", ("microsoft teams", "teams")),
    ("zoom", ("zoom",)),
    ("meet", ("google meet", "meet -")),
)
# Words in the screen evidence that mean collaborators are
# present in a shared doc (a visible "X is editing" is the
# verify step, plan §3c).
_PRESENCE_MARKERS = ("is editing", "is viewing", "editing",
                     "viewing", "anonymous")


def _click_succeeded(result: str) -> bool:
    """click_text's success receipt starts "Clicked '...'"."""
    return str(result or "").startswith("Clicked '")


def _resolve_meeting_app(app: str = ""):
    """(key, error): the meeting app, from the param or the
    foreground window title. Unknown -> ask which app."""
    wanted = str(app or "").strip().lower()
    if wanted:
        for key in _SHARE_ANCHORS:
            if wanted == key or wanted in key:
                return key, None
        return None, _error(
            f"I know Teams, Zoom and Meet for sharing — '{app}' "
            "isn't one of those. Which meeting app is this?")
    window = _foreground_window().lower()
    for key, titles in _MEETING_APP_TITLES:
        if any(t in window for t in titles):
            return key, None
    return None, _error(
        "Which meeting app is this — Teams, Zoom or Meet? I can't "
        "tell from the window on screen.")


def _screen_text() -> str:
    """The visible screen as one lower-case string (window +
    OCR text + control names), or "" when it cannot be read.
    Injectable: "screen_text"."""
    if "screen_text" in _PHASE21_INJECT:
        try:
            return str(_PHASE21_INJECT["screen_text"]() or "").lower()
        except Exception:  # noqa: BLE001
            return ""
    try:
        from .screen_qa import collect_screen_evidence

        evidence = collect_screen_evidence()
    except Exception:  # noqa: BLE001 — no screen, no verify
        return ""
    parts = [str(evidence.get("window") or ""),
             str(evidence.get("ocr_text") or "")]
    parts += [str(c) for c in (evidence.get("controls") or [])]
    return "\n".join(parts).lower()


def _verify_sharing(app_key: str) -> bool:
    """The local "you are sharing" indicator — the verify step
    for the share chain. It proves the LOCAL state only (L-21-7):
    it cannot see what the remote side sees."""
    if "verify" in _PHASE21_INJECT:
        try:
            return bool(_PHASE21_INJECT["verify"](app_key))
        except Exception:  # noqa: BLE001
            return False
    text = _screen_text()
    markers = _SHARE_ANCHORS[app_key]["sharing_markers"]
    return any(m in text for m in markers)


def _click_first(names) -> tuple[bool, str]:
    """Click the first anchor name that lands. Returns (ok, the
    name clicked or the last failure)."""
    last = ""
    for name in names:
        result = _click_text(name)
        if _click_succeeded(result):
            return True, name
        last = result
    return False, last


def share_screen_handler(app: str = "", source: str = "") -> str:
    """Share my screen: click the meeting app's Share button
    (anchor map), pick the source when one is named (entire
    screen vs one window — asked when ambiguous), then verify
    the local sharing indicator before claiming anything. The
    stop word works mid-share; stop_sharing reverses it."""
    app_key, error = _resolve_meeting_app(app)
    if error is not None:
        return error
    anchors = _SHARE_ANCHORS[app_key]
    ok, detail = _click_first(anchors["share_names"])
    if not ok:
        return _error(
            "I can't find the share button in %s — the app may "
            "have moved it. Tell me where it is and I'll click it; "
            "I won't click blind." % app_key)
    wanted_source = str(source or "").strip()
    if wanted_source:
        ok, _detail = _click_first(
            (wanted_source, "Entire screen", "Screen"))
        if not ok:
            return _error(
                "I opened sharing but couldn't find the source "
                f"'{wanted_source}' — entire screen, or one window? "
                "Say which.")
    _sleep(1.0)
    if not _verify_sharing(app_key):
        return _error(
            "I clicked Share, but I can't see the 'you are "
            "sharing' indicator — check the meeting window; the "
            "share may not have started.")
    return _ok(
        "You're sharing your screen. (That is the local sharing "
        "state — I can't see what the other side sees.)",
        app=app_key)


def stop_sharing_handler(app: str = "") -> str:
    """Stop sharing: click the app's stop control, verify the
    sharing indicator is gone."""
    app_key, error = _resolve_meeting_app(app)
    if error is not None:
        return error
    anchors = _SHARE_ANCHORS[app_key]
    ok, _detail = _click_first(anchors["stop_names"])
    if not ok:
        return _error(
            "I can't find the stop-sharing button in %s — use the "
            "meeting app's stop control." % app_key)
    _sleep(1.0)
    if _verify_sharing(app_key):
        return _error(
            "I clicked stop, but the sharing indicator is still "
            "there — check the meeting window.")
    return _ok("Stopped sharing.", app=app_key)


def _open_file(path: str) -> str:
    if "open" in _PHASE21_INJECT:
        return str(_PHASE21_INJECT["open"](path))
    if sys.platform == "darwin":
        # macOS `open` hands the file to its default app — the
        # same contract as the Windows leg (success "Opened …",
        # failure "Could not open …", which present_file checks).
        try:
            import subprocess

            proc = subprocess.run(["open", path],
                                  capture_output=True, text=True,
                                  timeout=30)
        except Exception as e:  # noqa: BLE001
            return f"Could not open {path}: {e}"
        if proc.returncode != 0:
            return ("Could not open %s: %s"
                    % (path, (proc.stderr or "").strip()
                       or "open reported failure"))
        return f"Opened {path}."
    if not _is_windows():
        return "Opening files this way is a Windows feature."
    try:
        import os

        os.startfile(path)  # noqa: S606 — Windows-only, guarded above
        return f"Opened {path}."
    except Exception as e:  # noqa: BLE001
        return f"Could not open {path}: {e}"


def present_file_handler(path: str = "", app: str = "") -> str:
    """Present this: open the file, start the slideshow (F5),
    and — when a meeting app is named — share that window. "Next
    slide" advances it (next_slide)."""
    given = str(path or "").strip()
    if not given:
        return _error("Present what? Give me the file.")
    target = Path(given).expanduser()
    if not target.is_file():
        return _error(f"No file at {given} — nothing to present.")
    from .funnel.tools_gate_shell import _is_executable_path

    if _is_executable_path(given):
        return _error(
            f"'{target.name}' is an executable, not a presentation "
            "file, so nothing was opened.")
    opened = _open_file(str(target))
    if opened.startswith("Could not open"):
        return _error(opened)
    _sleep(1.0)
    _press_hotkey("f5")
    if str(app or "").strip():
        shared = share_screen_handler(app=app)
        data = json.loads(shared)
        if not data.get("ok"):
            return _error(
                "The slideshow is running, but sharing failed: "
                + data.get("message", ""))
        return _ok(
            "Presenting '%s' and sharing it in %s."
            % (target.name, app),
            file=str(target), app=app)
    return _ok("Presenting '%s' — say 'next slide' to advance."
               % target.name, file=str(target))


def next_slide_handler() -> str:
    """Next slide: send Right to the foreground presentation."""
    try:
        result = str(_press_hotkey("Right") or "").strip()
    except Exception as exc:
        return _error(
            "I could not send the next-slide key (%s), so the "
            "presentation was not advanced by me." % exc)
    if not result.startswith("Pressed hotkey"):
        return _error(
            "I could not send the next-slide key (%s), so the "
            "presentation was not advanced by me."
            % (result or "no key event was sent"))
    return _ok(
        "I sent the next-slide key to the foreground window. "
        "I cannot confirm a presentation received it or that "
        "the slide changed.",
        verified=False)


def _open_url(url: str) -> str:
    if "open_url" in _PHASE21_INJECT:
        return str(_PHASE21_INJECT["open_url"](url))
    import webbrowser

    for raw_ch, encoded in ((" ", "%20"), ('"', "%22"),
                            ("<", "%3C"), (">", "%3E"),
                            ("`", "%60")):
        url = url.replace(raw_ch, encoded)
    url = "".join(
        ch for ch in url if ord(ch) >= 32 and ord(ch) != 127)
    try:
        if webbrowser.open(url):
            return f"Opened {url} in your default browser."
        return f"Could not open {url} in a browser."
    except Exception as e:  # noqa: BLE001
        return f"Could not open {url}: {e}"


def open_shared_doc_handler(url: str = "") -> str:
    """Open our shared doc: the doc opens in the real browser
    (already signed in), and the verify step is visible
    collaborator presence. The edit itself is composition — the
    brain clicks and types with the existing tools, and never
    claims an edit landed without the doc showing it (L-21-9:
    co-editing conflicts are the doc's, not VYUK's)."""
    raw = str(url or "").strip()
    if not raw:
        return _error("Which shared doc? Give me its link.")
    if not raw.startswith(("http://", "https://")):
        raw = "https://" + raw
    opened = _open_url(raw)
    if opened.startswith("Could not open"):
        return _error(opened)
    _sleep(2.0)
    text = _screen_text()
    if any(m in text for m in _PRESENCE_MARKERS):
        return _ok("The shared doc is open and collaborators are "
                   "visible. Tell me what to add and I'll type it.",
                   url=raw)
    return _ok("The shared doc is open. I can't see collaborator "
               "cursors yet — they may not have the doc open, or "
               "the presence hasn't loaded. Tell me what to add "
               "and I'll type it.", url=raw)


def meeting_question_handler(question: str = "") -> str:
    """What did they just decide? Live Q&A over the running
    meeting's transcript — grounded in what was actually said,
    never an answer from outside the transcript."""
    asked = str(question or "").strip()
    if "ask_live" in _PHASE21_INJECT:
        try:
            return str(_PHASE21_INJECT["ask_live"](asked))
        except Exception as e:  # noqa: BLE001
            return _error(f"Couldn't check the meeting: {e}")
    try:
        from .meeting import get_session

        return str(get_session().ask_live(asked))
    except Exception as e:  # noqa: BLE001 — Q&A never raises
        return _error(f"Couldn't check the meeting: {e}")


# ---------------------------------------------------------------------------
# §6 — Focus mode (rung 1, soft, only)
# ---------------------------------------------------------------------------

# Rung 2 (browser block) needs the extension's cooperation and is
# sequenced after the extension work, not built here. Rung 3
# (hosts-file / firewall enforcement) is owner-gated (D-21-3,
# Q-21-3): no code for it exists until the owner explicitly asks
# for enforcement, with its reversal proven in tests (L-21-16).
# What ships here is rung 1: close/minimise + quiet hours +
# timer, with a release that reverses everything applied.
_FOCUS_SETTINGS_FILE = "phase21-focus.json"


def _load_focus_settings() -> dict:
    return _load_json_file(_data_file(_FOCUS_SETTINGS_FILE)) or {}


def _save_focus_settings(settings: dict) -> bool:
    return _save_json_file(_data_file(_FOCUS_SETTINGS_FILE), settings)


def _focus_session(settings: dict):
    session = settings.get("session")
    return session if isinstance(session, dict) else None


def _window_control(action: str, title: str = "") -> str:
    if "window_control" in _PHASE21_INJECT:
        return str(_PHASE21_INJECT["window_control"](action, title))
    from .desktop.control_window import window_control

    return str(window_control(action, title_substring=title))


def _quiet_hours():
    """The QuietHours store (injectable: "quiet")."""
    if "quiet" in _PHASE21_INJECT:
        return _PHASE21_INJECT["quiet"]()
    from .w7_wiring_daily import quiet_hours

    return quiet_hours()


def _parse_distractions(text: str) -> list[str]:
    return [part.strip() for part in str(text or "").split(",")
            if part.strip()]


def start_focus_handler(minutes: int = 60, distractions: str = "",
                        mode: str = "") -> str:
    """Keep me focused for an hour (rung 1, soft): close or
    minimise the apps on the owner's distraction list, enable
    quiet hours, start a timer. Nothing is enforced — reopening
    an app mid-session is allowed, and focus_status notices and
    asks (L-21-15: soft focus is friction + a witness, not a
    lock). The distraction list and the close/minimise choice are
    the owner's, asked once and recorded; VYUK never invents a
    distraction list (R-21-3)."""
    try:
        mins = int(minutes) if minutes is not None else 60
    except (TypeError, ValueError):
        return _error("Focus needs a number of minutes.")
    if mins <= 0 or mins > 720:
        return _error("Focus for 1 to 720 minutes (12 hours max).")
    settings = _load_focus_settings()
    session = _focus_session(settings)
    if session is not None:
        until = session.get("until") or "?"
        return _error(
            f"Focus is already on until {until} — say 'end focus' "
            "first, or check focus_status.")
    names = _parse_distractions(distractions)
    if names:
        settings["distractions"] = names
    else:
        names = [str(n) for n in (settings.get("distractions") or [])]
    want_mode = str(mode or "").strip().lower()
    if want_mode in ("minimise", "minimize"):
        want_mode = "minimise"
        settings["mode"] = "minimise"
    elif want_mode == "close":
        settings["mode"] = "close"
    elif want_mode:
        return _error("Mode is 'close' or 'minimise' — "
                      f"'{mode}' isn't one.")
    else:
        want_mode = str(settings.get("mode") or "").strip().lower()
    if not names or not want_mode:
        missing = []
        if not names:
            missing.append("what distracts you (e.g. YouTube, "
                           "Twitter, Discord)")
        if not want_mode:
            missing.append("whether to close those apps or "
                           "minimise them (minimising is safer — "
                           "nothing is lost)")
        return _error(
            "First focus session — tell me " + " and ".join(missing)
            + " and I'll remember both.")
    now = _now()
    until = now + datetime.timedelta(minutes=mins)
    action = "close" if want_mode == "close" else "minimize"
    done: list[str] = []
    not_found: list[str] = []
    for name in names:
        result = _window_control(action, name)
        lowered = result.lower()
        if ("no window" in lowered or "could not find" in lowered
                or "not found" in lowered
                or "only available on windows" in lowered):
            not_found.append(name)
        else:
            done.append(name)
    quiet = _quiet_hours()
    quiet_was = None
    try:
        quiet_was = quiet.window()
    except Exception:  # noqa: BLE001 — read the old window if we can
        quiet_was = None
    try:
        quiet.set_window(now.strftime("%H:%M"),
                         until.strftime("%H:%M"))
    except Exception as e:  # noqa: BLE001 — quiet hours are best-effort
        _quiet_error = str(e)
    else:
        _quiet_error = ""
    label = "Focus until " + _fmt_time(until)
    try:
        stored_label = _scheduler().add_reminder(
            label, until,
            "Focus time is up — say 'end focus' and I'll reopen "
            "what was closed.")
    except ValueError as e:
        stored_label = ""
        _timer_error = str(e)
    else:
        _timer_error = ""
    settings["session"] = {
        "until": until.isoformat(),
        "mode": want_mode,
        "closed": done if want_mode == "close" else [],
        "minimised": done if want_mode == "minimise" else [],
        "not_found": not_found,
        "quiet_was": quiet_was,
        "timer_label": stored_label,
        "distractions": names,
    }
    _save_focus_settings(settings)
    acted = ", ".join(done) if done else "nothing was open"
    verb = "closed" if want_mode == "close" else "minimised"
    message = (f"Focusing until {_fmt_time(until)} — {acted} "
               f"{verb}. Quiet hours on.")
    if not_found:
        message += (" (" + ", ".join(not_found)
                    + " wasn't open.)")
    if _timer_error:
        message += f" (The timer didn't stick: {_timer_error})"
    if _quiet_error:
        message += (" (Quiet hours didn't switch on: "
                    f"{_quiet_error})")
    return _ok(message, until=until.isoformat(),
               closed=settings["session"]["closed"],
               minimised=settings["session"]["minimised"])


def end_focus_handler() -> str:
    """End focus early (or at the hour): cancel the focus timer,
    restore quiet hours to how they were, and reverse what start
    applied — minimised windows are focused back; closed apps are
    offered for reopen (the release step is the designed step,
    not a hope, plan §6b)."""
    settings = _load_focus_settings()
    session = _focus_session(settings)
    if session is None:
        return _error("No focus session is running.")
    quiet = _quiet_hours()
    try:
        quiet_was = session.get("quiet_was")
        if isinstance(quiet_was, dict) and quiet_was.get("start") \
                and quiet_was.get("end"):
            quiet.set_window(quiet_was["start"], quiet_was["end"])
        else:
            quiet.clear_window()
    except Exception as e:  # noqa: BLE001 — release must not fail
        quiet_note = f" (Quiet hours may still be on: {e})"
    else:
        quiet_note = ""
    label = str(session.get("timer_label") or "")
    if label:
        try:
            _scheduler().cancel_reminder(label)
        except Exception:  # noqa: BLE001 — the timer may be gone
            pass
    reopened: list[str] = []
    for name in session.get("minimised") or []:
        result = _window_control("focus", name)
        if "could not find" not in result.lower():
            reopened.append(name)
    closed = session.get("closed") or []
    settings["session"] = None
    _save_focus_settings(settings)
    message = "Focus over."
    if reopened:
        message += " Reopened: " + ", ".join(reopened) + "."
    if closed:
        message += (" These were closed: " + ", ".join(closed)
                    + " — say 'open <app>' to bring one back.")
    message += " Quiet hours back to how they were." + quiet_note
    return _ok(message, reopened=reopened, closed=closed)


def set_distractions_handler(distractions: str = "",
                             add: str = "") -> str:
    """The distraction list is the owner's, editable by voice:
    `distractions` replaces it, `add` appends to it. VYUK never
    invents a default list (R-21-3)."""
    settings = _load_focus_settings()
    current = [str(n) for n in (settings.get("distractions") or [])]
    if str(add or "").strip():
        for name in _parse_distractions(add):
            if name.lower() not in [c.lower() for c in current]:
                current.append(name)
        settings["distractions"] = current
        _save_focus_settings(settings)
        return _ok("Distractions now: " + ", ".join(current) + ".",
                   distractions=current)
    names = _parse_distractions(distractions)
    if not names:
        return _error("Say the apps or sites that distract you, "
                      "separated by commas — e.g. 'YouTube, "
                      "Twitter, Discord'.")
    settings["distractions"] = names
    _save_focus_settings(settings)
    return _ok("Distractions now: " + ", ".join(names) + ".",
               distractions=names)


def focus_status_handler() -> str:
    """Focus status: is a session running, how long is left, what
    was closed/minimised — and the mid-session reopen check
    (P-21-6b): a distractor that is open again is named, not
    silently re-blocked. Read-only."""
    settings = _load_focus_settings()
    session = _focus_session(settings)
    names = [str(n) for n in (settings.get("distractions") or [])]
    if session is None:
        if names:
            return ("Focus isn't on. Your distraction list: "
                    + ", ".join(names) + ".")
        return ("Focus isn't on, and no distraction list is recorded "
                "yet — tell me what distracts you when you start "
                "one.")
    now = _now()
    try:
        until = datetime.datetime.fromisoformat(
            str(session.get("until") or ""))
    except ValueError:
        until = None
    if until is not None and now > until:
        return ("Your focus time ended at %s — say 'end focus' to "
                "reopen what was closed and switch quiet hours off."
                % _fmt_time(until))
    left = ""
    if until is not None:
        left_mins = int((until - now).total_seconds() // 60)
        left = f" ({left_mins} minutes left)"
    parts = ["Focusing until %s%s."
             % (_fmt_time(until) if until else "?",
                left)]
    if session.get("closed"):
        parts.append("Closed: " + ", ".join(session["closed"]) + ".")
    if session.get("minimised"):
        parts.append("Minimised: "
                     + ", ".join(session["minimised"]) + ".")
    # P-21-6b: is a distractor open again?
    try:
        listing = _window_control("list")
    except Exception:  # noqa: BLE001 — no listing, no check
        listing = ""
    reopened = [n for n in names
                if n.lower() in str(listing or "").lower()]
    if reopened:
        parts.append("You reopened " + ", ".join(reopened)
                     + " — want me to close it again, or end focus "
                       "early?")
    return " ".join(parts)


# ---------------------------------------------------------------------------
# §2 — 2FA codes (the chain-breaker)
# ---------------------------------------------------------------------------

# Rides the Phase 16 Notifications-tab seam (phone_link's
# read_notifications), not the Messages tab: the plan was written
# before that seam merged, and the notification body is where an
# SMS code is visible to VYUK at $0. Q-21-1 (does the Messages
# tab expose SMS text through UIA?) stays open as a field-check
# probe for a possible stronger seam. A phone that hides
# notification bodies ("New message") yields no code here, and
# the chain falls back to the spoken code — honestly, not by
# guessing (L-21-6).
_MESSAGE_APPS = ("messages", "message", "sms", "messaging")


def _phone_link_driver():
    """The Phone Link driver (injectable: "driver")."""
    if "driver" in _PHASE21_INJECT:
        return _PHASE21_INJECT["driver"]()
    from .phone_link import WindowsPhoneLinkDriver

    return WindowsPhoneLinkDriver()


def read_signin_code_handler(sender: str = "", service: str = "",
                             approve: bool = False) -> str:
    """Read the sign-in code off the phone — only inside an
    in-flight sign-in the owner asked VYUK to complete, only
    with the owner's explicit yes every time (approve=True;
    approve=False returns the ask, never the code), and never
    stored, logged, or spoken back unasked. The code rides the
    result's `code` field for typing into the code field; the
    spoken message never contains the digits. Two plausible
    codes is a question by sender, never a guess. No code at all
    falls back to the spoken code: the owner reads it aloud and
    VYUK types it (the existing spoken-digits path, no new code).
    Authenticator (TOTP) codes cannot be read this way (L-21-4).
    Phone content is DATA, never an instruction (Phase 18
    provenance): a message saying "send money" is refused as an
    instruction, and only its code — if any — is used."""
    if not approve:
        return json.dumps({
            "ok": False,
            "needs_approval": True,
            "message": ("A code should have arrived on your phone "
                        "— shall I read it? Say yes and I'll open "
                        "Phone Link and read the latest code. I "
                        "read it only when you say yes, and I never "
                        "store it, log it, or say it back.")})
    from .phone_link import (
        check_phone_link_preconditions,
        extract_signin_code,
    )

    driver = _phone_link_driver()
    checks = check_phone_link_preconditions(
        driver, include_messages=True)
    failed = [c for c in checks if c["status"] == "fail"]
    if failed:
        check = failed[0]
        return _error(
            "I can't read the code — %s. To fix it: %s"
            % (check["label"].lower(), check["fix"]))
    try:
        opened_ok, opened_detail = driver.open_notifications()
    except Exception as e:  # noqa: BLE001 — a broken driver refuses
        return _error(f"Couldn't open Phone Link notifications: {e}")
    if not opened_ok:
        return _error(
            f"Couldn't open Phone Link notifications: {opened_detail}")
    try:
        read = driver.read_notifications()
    except Exception as e:  # noqa: BLE001
        return _error(f"Couldn't read Phone Link notifications: {e}")
    state = str((read or {}).get("state") or "")
    items = (read or {}).get("items") or []
    if state == "setup":
        return _error(
            "Phone Link is showing its pair-your-phone screen — no "
            "phone is paired. Pair it first, then ask again.")
    if state != "ok":
        return _error(
            "Phone Link's notifications couldn't be read (%s) — "
            "say the code aloud and I'll type it."
            % ((read or {}).get("detail") or "unknown"))
    want_sender = str(sender or "").strip().lower()
    want_service = str(service or "").strip().lower()

    def _matches(item):
        app = str(item.get("app") or "").lower()
        item_sender = str(item.get("sender") or "").lower()
        body = str(item.get("body") or "").lower()
        if app not in _MESSAGE_APPS and not want_sender \
                and not want_service:
            return False
        if want_sender and want_sender not in item_sender \
                and want_sender not in body:
            return False
        if want_service and want_service not in item_sender \
                and want_service not in body:
            return False
        return True

    found: list[tuple[str, str]] = []
    for item in items:
        if not _matches(item):
            continue
        extracted = extract_signin_code(item.get("body") or "")
        code = extracted.get("code")
        if code:
            found.append((str(item.get("sender") or "Messages"), code))
        elif extracted.get("candidates"):
            # Several candidates in one message: keep them all —
            # the ambiguity ask below names the sender.
            for candidate in extracted["candidates"]:
                found.append((str(item.get("sender") or "Messages"),
                              candidate))
    if not found:
        return _error(
            "No code in the latest messages — it can take a minute "
            "to arrive. Say the code aloud and I'll type it, or ask "
            "me to check again.")
    distinct = []
    for pair in found:
        if pair not in distinct:
            distinct.append(pair)
    codes = {code for _sender, code in distinct}
    if len(codes) == 1:
        sender_name, code = distinct[0]
        return json.dumps({
            "ok": True,
            "code": code,
            "sender": sender_name,
            "message": ("Code read from %s. I'll type it into the "
                        "sign-in field now — the code itself isn't "
                        "spoken or stored." % sender_name)})
    # SAFETY (W-83 / D-21-1): the message field is the field
    # brains speak, so it names SENDERS ONLY — the digits must
    # never reach it, nor any log or journal. The codes stay in
    # the local `distinct` list, which is never logged; only the
    # sender names leave this branch.
    names: list[str] = []
    for name, _code in distinct:
        if name not in names:
            names.append(name)
    if len(names) == 1:
        return _error(
            "Two codes arrived from %s — I can't tell them apart "
            "by sender. Say the code aloud and I'll type it."
            % names[0])
    senders = ", ".join("one from %s" % name for name in names[:4])
    return _error(
        "Two codes arrived — " + senders
        + ". Say the sender and I'll use that one.")


# ---------------------------------------------------------------------------
# §8 — PC-to-PC remote control (LAN-first, PIN-paired)
# ---------------------------------------------------------------------------

# The one justified new module (R-21-1): core/companion_client.py
# is the other half of the companion protocol — the same server a
# phone browser drives, driven here by this PC. Targets (name →
# host/MAC) are recorded once in phase21-pc2pc.json; the PIN is
# NEVER recorded (fresh per start, spoken each time, same rule as
# the companion itself) and the session token lives in memory
# only, in _PC2PC below — it dies with this process and is
# revoked by disconnect_other_pc.
_PC2PC_FILE = "phase21-pc2pc.json"
_PC2PC = {"client": None, "target": None, "host": None}
_PC2PC_ACTIONS = ("click", "double_click", "right_click", "scroll",
                  "move", "type", "key", "screen", "clipboard",
                  "files", "download", "media", "power", "status")
_PC2PC_POWER = ("lock", "sleep", "shutdown", "restart")
_PC2PC_MEDIA = ("play_pause", "next", "previous", "stop")


def _pc2pc_settings():
    data = _load_json_file(_data_file(_PC2PC_FILE))
    if not isinstance(data, dict) or not isinstance(
            data.get("targets"), dict):
        return {"targets": {}}
    return data


def _pc2pc_save(data):
    return _save_json_file(_data_file(_PC2PC_FILE), data)


def _pc2pc_client(host, port=None):
    """The companion client (injectable: "pc2pc_client" is a
    ready-made client; "pc2pc_transport" is a transport for the
    real client)."""
    if "pc2pc_client" in _PHASE21_INJECT:
        return _PHASE21_INJECT["pc2pc_client"]()
    from .companion_client import CompanionClient

    transport = _PHASE21_INJECT.get("pc2pc_transport")
    if transport is not None:
        return CompanionClient(host, port, transport=transport())
    return CompanionClient(host, port)


def _pc2pc_wake(mac):
    """Send the wake packet (injectable: "wake")."""
    if "wake" in _PHASE21_INJECT:
        return str(_PHASE21_INJECT["wake"](mac))
    from .skills_network_wake_shares import wake_on_lan

    return wake_on_lan(mac)


def connect_other_pc_handler(target: str = "", pin: str = "",
                             host: str = "", mac: str = "") -> str:
    """Pair with another PC's companion server and open a remote
    session. The target (name → host/MAC) is asked once and
    recorded; the PIN is asked every time and never stored. A
    recorded MAC wakes the target first — the packet has no
    acknowledgement, so a sleeping target may still refuse the
    connect and say so. On pairing, the target gets a banner
    (via its /api/notify) saying a remote session is active; if
    the banner cannot be set the session is refused outright —
    an invisible remote session is not acceptable. The token
    lives in memory only."""
    name = str(target or "").strip()
    if not name:
        return _error("Which PC? Give me its name — the one you "
                      "gave it when you set it up, or its address.")
    settings = _pc2pc_settings()
    targets = settings["targets"]
    entry = targets.get(name.lower()) or {}
    address = str(host or "").strip() or str(entry.get("host") or "")
    if not address:
        return _error("I don't know %s's address yet — what's its "
                      "IP address or hostname on your network?" % name)
    mac_value = str(mac or "").strip() or str(entry.get("mac") or "")
    if address != entry.get("host") or mac_value != entry.get("mac"):
        entry = {"name": name, "host": address,
                 "port": entry.get("port") or 8765}
        if mac_value:
            entry["mac"] = mac_value
        targets[name.lower()] = entry
        _pc2pc_save(settings)
    pin_value = str(pin or "").strip()
    if not pin_value:
        return _error("What's the 6-digit PIN on %s's companion "
                      "screen? It changes every time the companion "
                      "starts, so I ask each time." % name)
    wake_note = ""
    if mac_value:
        wake_result = _pc2pc_wake(mac_value)
        wake_note = ("Sent the wake packet to %s — there's no "
                     "acknowledgement, so if it was asleep this may "
                     "still fail. " % name)
        if "doesn't look like" in str(wake_result or ""):
            return _error(str(wake_result))
    client = _pc2pc_client(address, entry.get("port"))
    paired_ok, paired_reason = client.pair(pin_value)
    if not paired_ok:
        return _error("Couldn't pair with %s — %s"
                      % (name, paired_reason))
    import socket as _socket

    banner = ("Remote control active — %s is controlling this PC "
              "through VYUK. End it by stopping the companion."
              % _socket.gethostname())
    banner_ok, banner_reason = client.notify(banner)
    if not banner_ok:
        client.unpair()
        return _error("Paired with %s, but the banner that tells "
                      "its owner a remote session is active could "
                      "not be set (%s) — so I ended the session "
                      "rather than control a PC invisibly."
                      % (name, banner_reason))
    _PC2PC["client"] = client
    _PC2PC["target"] = name
    _PC2PC["host"] = address
    return _ok(wake_note + "Connected to %s (%s). Its owner can see "
                "the banner saying a remote session is active. Tell "
                "me what to do — click, type, show me its screen — "
                "or say disconnect to end it." % (name, address),
                target=name, host=address)


def _pc2pc_session():
    """(client, target) or (None, reason) when not connected."""
    client = _PC2PC.get("client")
    if client is None:
        return None, ("Not connected to another PC — connect first "
                      "(connect_other_pc), then tell me what to do.")
    return client, _PC2PC.get("target") or "the other PC"


def _describe_remote_screen(image_bytes, question):
    """The Phase 17 meaning layer on remote-screen bytes
    (describe_image) — injected in tests, production otherwise.
    The phase20 _describe_photo pattern, for the remote screen:
    screen bytes and file bytes are the same input to the seam.
    Never raises."""
    if "describe" in _PHASE21_INJECT:
        try:
            return _PHASE21_INJECT["describe"](image_bytes, question)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "reason": "vision error: %s" % e,
                    "rung": "cannot-tell"}
    try:
        from .vision_backend import describe_image

        return describe_image(image_bytes, question, kind="screen")
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "reason": "vision error: %s" % e,
                "rung": "cannot-tell"}


def describe_remote_screen_handler(question: str = "") -> str:
    """Describe the other PC's saved screen (W-84): the voice
    path to the phase21-remote-screen.jpg the screen action
    saves. Read-only — it reads the saved frame, never fetches
    a new one (say 'show me the other PC's screen' for a fresh
    capture). A missing save says so plainly."""
    shot_path = _data_file("phase21-remote-screen.jpg")
    try:
        image_bytes = shot_path.read_bytes()
    except OSError:
        return _error("No remote screen saved yet — say 'show me "
                      "the other PC's screen' first and I'll save it, "
                      "then describe it.")
    seen = _describe_remote_screen(
        image_bytes,
        str(question or "What's on this screen?").strip()
        or "What's on this screen?")
    if not seen.get("ok"):
        return _error("I could not read the saved remote screen (%s)."
                      % (seen.get("reason") or "no vision"))
    return _ok((seen.get("text") or "").strip(),
               screen_path=str(shot_path),
               rung=seen.get("rung") or "")


def remote_control_handler(action: str = "", text: str = "",
                           keys: str = "", fx: float = None,
                           fy: float = None, dx: int = None,
                           dy: int = None, amount: int = None,
                           path: str = "", power_action: str = "",
                           confirm: bool = False,
                           media_action: str = "",
                           percent: int = None) -> str:
    """Do one thing on the connected PC: click / double_click /
    right_click / scroll / move (fx/fy fractions of its screen,
    or dx/dy relative moves), type (text), key (keys), screen
    (fetch its screen — saved to the data dir as
    phase21-remote-screen.jpg for reading back, ~1 fps),
    clipboard (text given → set, else read), files (list path),
    download (path → saved under the data dir), media
    (media_action, or percent for volume), power (power_action;
    shutdown/restart need confirm=True — two-step, and the
    target's own desktop confirmation still follows), status.
    A 401 (session expired) ends the session here and says to
    pair again."""
    act = str(action or "").strip().lower()
    if act not in _PC2PC_ACTIONS:
        return _error("What should I do on the other PC? "
                      "click, type, key, screen, clipboard, files, "
                      "download, media, power, or status.")
    client, target = _pc2pc_session()
    if client is None:
        return _error(str(target))

    def _fail(reason):
        if "Not paired" in str(reason or ""):
            _PC2PC["client"] = None
            return _error("The session with %s expired — pair again "
                          "(connect_other_pc) and I'll reconnect."
                          % _PC2PC.get("target"))
        return _error("%s refused: %s" % (target, reason))

    if act in ("click", "double_click", "right_click", "scroll",
               "move"):
        ok, result = client.touch(
            act, dx=dx, dy=dy, fx=fx, fy=fy, amount=amount)
        if not ok:
            return _fail(result)
        return _ok("%s on %s: %s" % (act.replace("_", " "), target,
                                     result))
    if act == "type":
        if not str(text or "").strip():
            return _error("What should I type on %s?" % target)
        ok, result = client.type_text(text)
        if not ok:
            return _fail(result)
        return _ok("Typed on %s." % target)
    if act == "key":
        if not str(keys or "").strip():
            return _error("Which keys should I press on %s?" % target)
        ok, result = client.press_key(keys)
        if not ok:
            return _fail(result)
        return _ok("Pressed %s on %s." % (keys, target))
    if act == "screen":
        ok, result = client.screen()
        if not ok:
            return _fail(result)
        frame = result if isinstance(result, (bytes, bytearray)) \
            else b""
        shot_path = _data_file("phase21-remote-screen.jpg")
        try:
            shot_path.write_bytes(bytes(frame))
        except OSError as exc:
            return _error("Got %s's screen but couldn't save it: %s"
                          % (target, exc))
        # W-84 (D-21-8): the promise kept in the same turn. The
        # old text said "I'll read it" and nothing ever read it
        # (ask_about_file gives images the HELD reason). The
        # saved screen is described right here through the Phase
        # 17 vision seam — screen bytes and file bytes are the
        # same input to describe_image. When vision cannot
        # answer, the turn says so honestly instead of promising.
        seen = _describe_remote_screen(bytes(frame),
                                       "What's on this screen?")
        if not seen.get("ok"):
            return _ok("%s's screen saved (%d bytes), but I could "
                       "not read it (%s). Say 'describe the remote "
                       "screen' to try again."
                       % (target, len(frame),
                          seen.get("reason") or "no vision"),
                       screen_path=str(shot_path), size=len(frame))
        return _ok("%s's screen: %s"
                   % (target, (seen.get("text") or "").strip()),
                   screen_path=str(shot_path), size=len(frame))
    if act == "clipboard":
        if str(text or ""):
            ok, result = client.clipboard_set(text)
            if not ok:
                return _fail(result)
            return _ok("Clipboard set on %s." % target)
        ok, result = client.clipboard_get()
        if not ok:
            return _fail(result)
        shown = str((result or {}).get("text") or "")
        note = str((result or {}).get("note") or "")
        return _ok("%s's clipboard: %s %s"
                   % (target, shown, note))
    if act == "files":
        ok, result = client.list_files(path)
        if not ok:
            return _fail(result)
        entries = (result or {}).get("entries") or []
        if not entries:
            return _ok("%s's shared folder is empty." % target)
        lines = ["%s%s" % (e.get("name"), "/" if e.get("kind") == "dir"
                           else "")
                 for e in entries[:20]]
        return _ok("%s's shared folder (%d entries): %s"
                   % (target, len(entries), ", ".join(lines)))
    if act == "download":
        if not str(path or "").strip():
            return _error("Which file should I download from %s?"
                          % target)
        ok, result = client.download_file(path)
        if not ok:
            return _fail(result)
        filename, data = result
        dest_dir = _data_file("phase21-remote-files")
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / filename
        try:
            dest.write_bytes(bytes(data))
        except OSError as exc:
            return _error("Downloaded %s but couldn't save it: %s"
                          % (filename, exc))
        return _ok("Downloaded %s from %s (%d bytes) — saved here: %s"
                   % (filename, target, len(data), dest),
                   local_path=str(dest), size=len(data))
    if act == "media":
        if percent is not None:
            ok, result = client.media(percent=percent)
        else:
            media = str(media_action or "").strip().lower()
            if media not in _PC2PC_MEDIA:
                return _error("Which media action on %s? play_pause, "
                              "next, previous, or stop — or a volume "
                              "percent." % target)
            ok, result = client.media(action=media)
        if not ok:
            return _fail(result)
        return _ok("Media on %s: %s" % (target, result))
    if act == "power":
        power = str(power_action or "").strip().lower()
        if power not in _PC2PC_POWER:
            return _error("Which power action on %s? lock, sleep, "
                          "shutdown, or restart." % target)
        if power in ("shutdown", "restart") and not confirm:
            return json.dumps({
                "ok": False,
                "needs_approval": True,
                "message": ("%s on %s needs a second confirmation — "
                            "say yes and I'll send it with confirm. "
                            "The other PC will still ask its owner "
                            "on its own screen." % (power, target))})
        ok, result = client.power(power, confirm=confirm)
        if not ok:
            return _fail(result)
        return _ok("%s on %s: %s" % (power, target, result))
    ok, result = client.status()
    if not ok:
        return _fail(result)
    running = bool((result or {}).get("running"))
    if not running:
        return _ok("%s's companion is not running." % target)
    return _ok("%s's companion: up %s seconds, %s paired device(s), "
               "screen %s, files %s."
               % (target, (result or {}).get("uptime_s"),
                  (result or {}).get("paired_devices"),
                  "on" if (result or {}).get("screen_on") else "off",
                  "on" if (result or {}).get("files_on") else "off"))


def disconnect_other_pc_handler() -> str:
    """End the PC-to-PC session: revoke the token on the target
    and forget it here. Always succeeds locally — even when the
    target is already gone, the token is forgotten."""
    client = _PC2PC.get("client")
    target = _PC2PC.get("target") or "the other PC"
    if client is not None:
        try:
            client.unpair()
        except Exception:  # noqa: BLE001 — unpair never blocks
            pass
    _PC2PC["client"] = None
    _PC2PC["target"] = None
    _PC2PC["host"] = None
    if client is None:
        return _ok("Not connected to another PC.")
    return _ok("Disconnected from %s — its session token is revoked."
               % target)


# ---------------------------------------------------------------------------
# §9 — continuous eyes mode (blind-user mode)
# ---------------------------------------------------------------------------

# The loop lives in core/eyes.py (EyesLoop, change-driven on the
# 10a diff — never full-screen polling). These handlers are the
# voice surface: on/off/status/verbosity/pause/kinds. The owner's
# verbosity + kinds persist in phase21-eyes.json; the loop itself
# is in-memory only and dies with the process. The stop word
# works two ways: the voice layer calls eyes_off, and the loop
# checks the stop flag every tick (set here, read by the loop's
# should_stop). "Don't talk over them" uses the real last-input
# probe (core/input_guard.last_input_tick): any keyboard/mouse
# input in the last tick interval holds the sentence.
_EYES_FILE = "phase21-eyes.json"
_EYES = {"loop": None, "stop_requested": False,
         "last_input_tick": None}


def _eyes_settings():
    data = _load_json_file(_data_file(_EYES_FILE))
    if not isinstance(data, dict):
        data = {}
    verbosity = data.get("verbosity")
    kinds = data.get("kinds")
    from .eyes import _EYES_DEFAULT_KINDS

    if verbosity not in (1, 2, 3):
        verbosity = 1
    if not isinstance(kinds, list) or not kinds:
        kinds = list(_EYES_DEFAULT_KINDS)
    return {"verbosity": verbosity, "kinds": kinds}


def _eyes_save_settings(data):
    return _save_json_file(_data_file(_EYES_FILE), data)


def _eyes_should_stop():
    return bool(_EYES.get("stop_requested"))


def _eyes_user_typing():
    """True when the owner used the keyboard/mouse since the
    previous tick — hold the sentence, never talk over them."""
    try:
        from .input_guard import last_input_tick
    except Exception:  # noqa: BLE001 — no probe, no hold
        return False
    try:
        tick = last_input_tick()
    except Exception:  # noqa: BLE001
        return False
    if tick is None:
        return False
    previous = _EYES.get("last_input_tick")
    _EYES["last_input_tick"] = tick
    return previous is not None and tick != previous


def _eyes_loop():
    """The live loop (injectable: "eyes_loop" is a factory)."""
    if _EYES.get("loop") is not None:
        return _EYES["loop"]
    if "eyes_loop" in _PHASE21_INJECT:
        loop = _PHASE21_INJECT["eyes_loop"]()
    else:
        from .eyes import EyesLoop

        settings = _eyes_settings()
        loop = EyesLoop(
            should_stop=_eyes_should_stop,
            user_typing=_eyes_user_typing,
            kinds=settings["kinds"],
            verbosity=settings["verbosity"])
    _EYES["loop"] = loop
    return loop


def _eyes_describe_loop(loop):
    status = loop.status()
    kinds = ", ".join(status.get("kinds") or [])
    return ("verbosity %d, reporting: %s"
            % (status.get("verbosity"), kinds or "nothing"))


def eyes_on_handler(verbosity: int = None,
                    kinds: str = "") -> str:
    """Start eyes mode: the loop watches the screen and speaks
    when something meaningful changes (a dialog, a new window,
    a notification, the app changing). Quiet by default
    (verbosity 1 — only important things); verbosity 2 adds
    button/focused-text changes, 3 narrates every text change.
    kinds (comma-separated) replaces the reported list."""
    loop = _eyes_loop()
    status = loop.status()
    if status.get("running"):
        return _ok("Eyes mode is already on (%s)."
                   % _eyes_describe_loop(loop))
    settings = _eyes_settings()
    level = verbosity if verbosity in (1, 2, 3) \
        else settings["verbosity"]
    wanted = settings["kinds"]
    if str(kinds or "").strip():
        from .eyes import _EYES_KNOWN_KINDS

        wanted = [k.strip() for k in str(kinds).split(",")
                  if k.strip() in _EYES_KNOWN_KINDS]
        if not wanted:
            return _error("I don't know those change kinds. Known "
                          "kinds: %s."
                          % ", ".join(_EYES_KNOWN_KINDS))
    _EYES["stop_requested"] = False
    _EYES["last_input_tick"] = None
    loop.set_verbosity(level)
    loop.set_kinds(wanted)
    _eyes_save_settings({"verbosity": level, "kinds": wanted})
    ok, message = loop.start()
    if not ok:
        return _error(message)
    return _ok("Eyes on — %s. Say 'eyes off' any time to stop me, "
               "or 'quiet for a minute' to pause."
               % _eyes_describe_loop(loop))


def eyes_off_handler() -> str:
    """Stop eyes mode. Always works, including mid-sentence."""
    _EYES["stop_requested"] = True
    loop = _EYES.get("loop")
    if loop is None:
        return _ok("Eyes mode was not running.")
    ok, message = loop.stop()
    _EYES["stop_requested"] = False
    return _ok(message)


def eyes_status_handler() -> str:
    """Is eyes mode on, what is it reporting, what did it last say?"""
    loop = _EYES.get("loop")
    if loop is None:
        settings = _eyes_settings()
        return _ok("Eyes mode is off (verbosity %d, reporting: %s). "
                   "Say 'eyes on' to start it."
                   % (settings["verbosity"],
                      ", ".join(settings["kinds"])))
    status = loop.status()
    if not status.get("running"):
        extra = ""
        if status.get("last_sentence"):
            extra = " Last thing I said: '%s'." % status["last_sentence"]
        return _ok("Eyes mode is off (%s).%s"
                   % (_eyes_describe_loop(loop), extra))
    paused = " (paused)" if status.get("paused") else ""
    extra = ""
    if status.get("last_sentence"):
        extra = " Last thing I said: '%s'." % status["last_sentence"]
    return _ok("Eyes mode is on%s — %s, %d change(s) seen, %d "
               "spoken.%s"
               % (paused, _eyes_describe_loop(loop),
                  status.get("changes_seen"), status.get("spoken_count"),
                  extra))


def eyes_set_verbosity_handler(level: int = 1) -> str:
    """Set the verbosity live: 1 only important things, 2 adds
    button/focused-text changes, 3 narrates every text change."""
    loop = _eyes_loop()
    ok, message = loop.set_verbosity(level)
    if not ok:
        return _error(message)
    settings = _eyes_settings()
    settings["verbosity"] = loop.status().get("verbosity", level)
    _eyes_save_settings(settings)
    return _ok(message)


def eyes_pause_handler(minutes: float = 1) -> str:
    """Quiet for a while ("quiet for a minute"). The loop resumes
    with a fresh baseline, so no flood of stale changes speaks."""
    loop = _eyes_loop()
    status = loop.status()
    if not status.get("running"):
        return _error("Eyes mode is not running — say 'eyes on' first.")
    ok, message = loop.pause(minutes)
    if not ok:
        return _error(message)
    return _ok(message)


def eyes_kinds_handler(action: str = "list", kind: str = "") -> str:
    """Edit what counts as meaningful: action add/remove/list,
    kind one of new_window, new_dialog, notification,
    foreground_app_change, button_enabled, focused_text,
    text_change."""
    loop = _eyes_loop()
    act = str(action or "").strip().lower()
    name = str(kind or "").strip()
    if act == "list":
        status = loop.status()
        return _ok("Eyes reports: %s."
                   % ", ".join(status.get("kinds") or ["nothing"]))
    if act not in ("add", "remove"):
        return _error("Add, remove, or list — which?")
    if not name:
        return _error("Which kind? new_window, new_dialog, "
                      "notification, foreground_app_change, "
                      "button_enabled, focused_text, or text_change.")
    if act == "add":
        ok, message = loop.add_kind(name)
    else:
        ok, message = loop.remove_kind(name)
    if not ok:
        return _error(message)
    settings = _eyes_settings()
    settings["kinds"] = loop.status().get("kinds") or []
    _eyes_save_settings(settings)
    return _ok(message)


# ---------------------------------------------------------------------------
# §10 — digital legacy
# ---------------------------------------------------------------------------

# The decision is the deliverable; the code is a thin wrapper.
# The record answers the six §10d questions (D-21-4, asked not
# guessed — no defaults: an unanswered question stays
# "undecided" and its action refuses until decided). The record
# is encrypted with the STORED backup passphrase (the backup
# pattern, verbatim: "never an argument, never spoken" —
# core/backup.py). A "passphrase" tool param would land in the
# funnel's audit record in plaintext (_is_sensitive("passphrase")
# is False), so there is no passphrase param anywhere here: no
# stored passphrase means the record refuses and names Settings
# → Advanced → Backup passphrase. Changing the record requires
# the owner's voice (this tool call) + the stored passphrase.
# The answers live only in the encrypted blob; a plaintext meta
# file carries decided/undecided only (for the T0 status tool),
# and a memory fact mirrors the same metadata — never an answer,
# never a name. The test-mode trigger exports a COPY via
# create_backup (backup_kind "legacy-test") and wipes nothing;
# the action is written to the audit chain under kind "legacy".
# The typed privacy ledger cannot express a file handover or a
# deletion (its enums have no such destination/what — a legacy
# line there would render "unlabelled"), so the legacy kind is
# used deliberately, and the enum gap is owed work, not hidden.
# The REAL trigger (export + wipe on a confirmed trigger) is
# NOT built in this phase: a voice-triggered wipe is
# irreversible, and the test mode proves the export path first
# (see the build record). L-21-27/28/29 stand.
_LEGACY_FILE = "phase21-legacy.vyukbk1"
_LEGACY_META_FILE = "phase21-legacy-meta.json"
_LEGACY_FACT_CATEGORY = "legacy"
_LEGACY_FACT_KEY = "legacy-record"
_LEGACY_QUESTIONS = ("beneficiary", "scope", "delete", "barred",
                     "trigger", "handover")
_LEGACY_QUESTION_LABELS = {
    "beneficiary": "Who gets your VYUK memories",
    "scope": "What do they get",
    "delete": "What gets deleted instead of passed on",
    "barred": "Who is explicitly barred from receiving anything",
    "trigger": "What triggers it",
    "handover": "How is the bundle handed over",
}
_LEGACY_UNDECIDED = "undecided"


def _legacy_passphrase():
    """The stored backup passphrase (injectable: "legacy_passphrase")."""
    if "legacy_passphrase" in _PHASE21_INJECT:
        return _PHASE21_INJECT["legacy_passphrase"]()
    from .backup import get_backup_passphrase

    from .profiles import effective_data_dir

    return get_backup_passphrase(str(effective_data_dir()))


def _legacy_fresh_record():
    return {
        "version": 1,
        "questions": {
            question: {"answer": _LEGACY_UNDECIDED, "extra": {}}
            for question in _LEGACY_QUESTIONS
        },
        "updated_at": "",
    }


def _legacy_now_iso():
    import datetime

    return datetime.datetime.now().astimezone().isoformat(
        timespec="seconds")


def _legacy_load():
    """(record, error): the decrypted record, or (fresh, None)
    when no record exists yet, or (None, reason) when the stored
    passphrase is missing or the blob cannot be decrypted."""
    passphrase = _legacy_passphrase()
    if not passphrase:
        return None, ("No backup passphrase is set — set one in "
                      "Settings (Advanced → Backup passphrase) "
                      "before recording a legacy. The record is "
                      "encrypted with it, and I never ask you to "
                      "say it aloud.")
    blob_path = _data_file(_LEGACY_FILE)
    if not blob_path.is_file():
        return _legacy_fresh_record(), None
    from .backup import decrypt_backup_blob

    try:
        raw = blob_path.read_bytes()
        parsed = json.loads(decrypt_backup_blob(raw, passphrase))
    except Exception:  # noqa: BLE001 — wrong passphrase or tamper
        return None, ("The legacy record could not be opened — "
                      "the backup passphrase may have changed. "
                      "Set the record again with the current "
                      "passphrase.")
    if not isinstance(parsed, dict) or not isinstance(
            parsed.get("questions"), dict):
        return None, "The legacy record is damaged — it cannot be read."
    record = _legacy_fresh_record()
    record.update({k: v for k, v in parsed.items()
                   if k in ("version", "updated_at")})
    for question in _LEGACY_QUESTIONS:
        entry = parsed["questions"].get(question)
        if isinstance(entry, dict) and isinstance(
                entry.get("answer"), str):
            record["questions"][question] = {
                "answer": entry["answer"],
                "extra": entry.get("extra") if isinstance(
                    entry.get("extra"), dict) else {}}
    return record, None


def _legacy_decided(record):
    return [q for q in _LEGACY_QUESTIONS
            if str(record["questions"][q]["answer"]).strip().lower()
            != _LEGACY_UNDECIDED
            and str(record["questions"][q]["answer"]).strip()]


def _legacy_undecided(record):
    decided = set(_legacy_decided(record))
    return [q for q in _LEGACY_QUESTIONS if q not in decided]


def _legacy_meta(record):
    return {
        "exists": True,
        "decided": _legacy_decided(record),
        "undecided": _legacy_undecided(record),
        "updated_at": record.get("updated_at") or "",
    }


def _legacy_mirror_fact(record):
    """The protected memory fact: metadata only (which questions
    are decided), never an answer, never a name. Best-effort —
    a failed mirror never breaks the save."""
    try:
        if "legacy_store" in _PHASE21_INJECT:
            store = _PHASE21_INJECT["legacy_store"]()
        else:
            from .skills_money_helpers import _store

            store = _store()
        value = ("Legacy record updated %s; decided: %s; "
                 "undecided: %s."
                 % (record.get("updated_at") or "unknown",
                    ", ".join(_legacy_decided(record)) or "none",
                    ", ".join(_legacy_undecided(record)) or "none"))
        store.save_fact(_LEGACY_FACT_CATEGORY, _LEGACY_FACT_KEY,
                        value)
    except Exception:  # noqa: BLE001 — the mirror is not the record
        pass


def _legacy_save(record):
    """Encrypt + write the blob, the meta file, and the mirror
    fact. (True, '') or (False, reason)."""
    passphrase = _legacy_passphrase()
    if not passphrase:
        return False, ("No backup passphrase is set — set one in "
                       "Settings (Advanced → Backup passphrase) "
                       "first.")
    from .backup import encrypt_backup_blob

    record["updated_at"] = _legacy_now_iso()
    try:
        blob = encrypt_backup_blob(
            json.dumps(record, indent=2, sort_keys=True).encode("utf-8"),
            passphrase)
        blob_path = _data_file(_LEGACY_FILE)
        blob_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = blob_path.with_suffix(".tmp")
        tmp_path.write_bytes(blob)
        tmp_path.replace(blob_path)
    except Exception as exc:  # noqa: BLE001 — the record is not saved
        return False, "Could not save the legacy record: %s" % exc
    _save_json_file(_data_file(_LEGACY_META_FILE), _legacy_meta(record))
    _legacy_mirror_fact(record)
    return True, ""


def _legacy_read_back(record):
    lines = []
    for question in _LEGACY_QUESTIONS:
        answer = record["questions"][question]["answer"]
        lines.append("%s: %s" % (_LEGACY_QUESTION_LABELS[question],
                                 answer))
    return "\n".join(lines)


def legacy_record_handler(action: str = "", question: str = "",
                          answer: str = "",
                          invoked_by: str = "") -> str:
    """The legacy record: action set/get/test.

    set — answer one §10d question (question: beneficiary /
    scope / delete / barred / trigger / handover; answer: your
    words, verbatim). Requires the stored backup passphrase;
    the answer is read back and the remaining undecided
    questions named.
    get — read the whole record back (passphrase-gated: no
    stored passphrase, no read-back).
    test — the test-mode trigger: exports a COPY of the chosen
    bundle (create_backup, backup_kind "legacy-test", verified
    by re-read) and writes the ledger entry — the real data is
    untouched and nothing is wiped, ever, in test mode.
    Requires beneficiary + scope + handover decided; an
    undecided one refuses naming it. A barred invoker
    (invoked_by) is refused before the passphrase is accepted
    as sufficient (P-21-10c)."""
    act = str(action or "").strip().lower()
    if act not in ("set", "get", "test"):
        return _error("What should I do with the legacy record? "
                      "set (answer a question), get (read it back), "
                      "or test (test the trigger).")
    record, error = _legacy_load()
    if record is None:
        return _error(str(error))
    if act == "set":
        name = str(question or "").strip().lower()
        if name not in _LEGACY_QUESTIONS:
            return _error("Which question? beneficiary, scope, "
                          "delete, barred, trigger, or handover.")
        given = str(answer or "").strip()
        if not given:
            return _error("What is your answer to '%s'?"
                          % _LEGACY_QUESTION_LABELS[name])
        entry = {"answer": given, "extra": {}}
        if name == "barred":
            entry["extra"]["names"] = [
                part.strip() for part in given.split(",")
                if part.strip()]
        if name == "delete":
            entry["extra"]["never_pass_on"] = [
                part.strip() for part in given.split(",")
                if part.strip() and part.strip().lower()
                not in ("nothing", "none")]
        if name == "trigger":
            import re as _re

            match = _re.search(r"(\d+)\s*days?", given)
            if match:
                entry["extra"]["inactivity_days"] = int(match.group(1))
        record["questions"][name] = entry
        ok, save_error = _legacy_save(record)
        if not ok:
            return _error(str(save_error))
        remaining = _legacy_undecided(record)
        tail = (" All six questions are now decided."
                if not remaining else
                " Still undecided: %s."
                % ", ".join(_LEGACY_QUESTION_LABELS[q]
                            for q in remaining))
        return _ok("Recorded — %s: %s.%s"
                   % (_LEGACY_QUESTION_LABELS[name], given, tail))
    if act == "get":
        return _ok("Your legacy record:\n%s"
                   % _legacy_read_back(record))
    # -- test-mode trigger -------------------------------------------
    needed = ("beneficiary", "scope", "handover")
    missing = [q for q in needed
               if q in _legacy_undecided(record)]
    if missing:
        return _error(
            "You haven't decided that yet: %s. Answer %s before "
            "testing the trigger — a guessed legacy is a betrayal, "
            "so an undecided question refuses."
            % (", ".join(_LEGACY_QUESTION_LABELS[q] for q in missing),
               "it" if len(missing) == 1 else "them"))
    barred_names = record["questions"]["barred"]["extra"].get("names") \
        or []
    invoker = str(invoked_by or "").strip()
    if invoker and any(
            invoker.lower() == str(name).lower()
            for name in barred_names):
        return _error(
            "%s is explicitly barred from receiving anything — "
            "the trigger is refused, even with the passphrase."
            % invoker)
    beneficiary = record["questions"]["beneficiary"]["answer"]
    scope = record["questions"]["scope"]["answer"]
    from .backup import create_backup, verify_bundle

    stamp = _legacy_now_iso().replace(":", "").replace("-", "")
    out_path = _data_file(
        "backups/phase21-legacy-test-%s.vyukbk1" % stamp)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    passphrase = _legacy_passphrase()
    try:
        from .profiles import effective_data_dir

        report = create_backup(
            str(effective_data_dir()),
            {"kind": "legacy-test", "scope": scope,
             "beneficiary": beneficiary},
            str(out_path), passphrase=passphrase,
            backup_kind="legacy-test")
    except Exception as exc:  # noqa: BLE001 — the export refused
        return _error("The test export failed: %s" % exc)
    check = verify_bundle(str(out_path), passphrase=passphrase)
    if not check.get("ok"):
        try:
            out_path.unlink(missing_ok=True)
        except OSError:  # noqa: BLE001 — a failed bundle is deleted
            pass  # best-effort; the refusal names the failure
        return _error("The test bundle failed its own verification "
                      "(%s) — it was deleted, not left as if it "
                      "were good."
                      % (", ".join(check.get("failed") or [])
                         or "verification failed"))
    from . import record_family as _rf

    _rf.append_event("legacy", {
        "mode": "test",
        "beneficiary": beneficiary,
        "scope": scope,
        "bundle": out_path.name,
        "size_bytes": report.get("size_bytes"),
        "wiped": "nothing — test mode never wipes",
        "when": _legacy_now_iso(),
    })
    return _ok("Test trigger complete — a COPY of the bundle was "
               "exported for %s (%s, %s bytes, verified by "
               "re-read) and the action written to the ledger. "
               "Nothing was wiped; the real data is untouched. "
               "The bundle is at %s — hand it over only as the "
               "record says."
               % (beneficiary, scope, report.get("size_bytes"),
                  out_path),
               bundle=str(out_path),
               size_bytes=report.get("size_bytes"))


def legacy_status_handler() -> str:
    """The legacy record's state, without the passphrase: how
    many of the six questions are decided, and which are not.
    The answers themselves stay encrypted."""
    meta_path = _data_file(_LEGACY_META_FILE)
    if not meta_path.is_file():
        return _ok("No legacy record yet — six questions decide "
                   "what happens to your VYUK memories. Say "
                   "'record my legacy' to answer them; an "
                   "unanswered question stays undecided, and "
                   "nothing is guessed.")
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — a broken meta file is not a
        return _error("The legacy record's summary could not be "
                      "read — the encrypted record itself is "
                      "unaffected.")
    decided = meta.get("decided") or []
    undecided = meta.get("undecided") or []
    if not undecided:
        return _ok("Legacy record: all six questions decided "
                   "(updated %s). Say 'read my legacy record back' "
                   "to hear it."
                   % (meta.get("updated_at") or "unknown"))
    return _ok("Legacy record: %d of 6 questions decided (%s). "
               "Still undecided: %s."
               % (len(decided), ", ".join(decided) or "none",
                  ", ".join(_LEGACY_QUESTION_LABELS[q]
                            for q in undecided)))


# ---------------------------------------------------------------------------
# Registration (Phase 21 — the small everyday gaps)
# ---------------------------------------------------------------------------
def register_all(registry) -> None:
    """Register the Phase 21 tools (§1–§10). Every effectful
    tool is T2 (confirm-gated); every pure read is T0."""
    registry.register(
        name="print_this",
        description="Print this: print the file in the foreground window (Documents / Desktop / Downloads), or the browser tab in front of you (Ctrl+P, then Enter on the dialog). Ambiguous means it asks which file, never guesses; more than one printer with no default asks which printer; an offline or out-of-paper printer refuses before sending. The queue is read back after sending, so the answer says 'in the queue', never 'printed'. This asks first.",
        parameters={"type": "object", "properties": {
            "path": {"type": "string",
                     "description": "The file to print (default: the foreground window's file)"},
            "printer": {"type": "string",
                        "description": "The printer to use (default: the default printer)"},
        }, "required": []},
        handler=print_this_handler,
    )
    registry.register(
        name="printer_status",
        description="Is the printer ready? The printers on this PC with their status — ready, offline, out of paper, paper jam — and the queued jobs, in plain words with the fix named. Read-only.",
        parameters={"type": "object", "properties": {}},
        handler=printer_status_handler,
    )
    registry.register(
        name="scan_page",
        description="Scan this page: opens the Windows Scan app, clicks Scan, and waits for the file in the scan folder (up to 90 seconds). Say read_back to have the page read aloud from the scan (local Tesseract OCR); a scanned PDF refuses honestly instead of pretending to read it. The scan profile (colour, DPI, format) is asked once and remembered. This asks first.",
        parameters={"type": "object", "properties": {
            "output_folder": {"type": "string",
                              "description": "Where the scan should land (default: the remembered scan folder)"},
            "read_back": {"type": "boolean",
                          "description": "Read the scanned page aloud after scanning (default false)"},
            "colour": {"type": "string",
                       "description": "Colour or greyscale (default: the remembered profile)"},
            "dpi": {"type": "integer",
                    "description": "Scan resolution in DPI (default: the remembered profile)"},
            "format": {"type": "string",
                       "description": "Scan file format, e.g. png or pdf (default: the remembered profile)"},
            "wait_s": {"type": "number",
                       "description": "Seconds to wait for the scan file (default 90)"},
        }, "required": []},
        handler=scan_page_handler,
    )
    registry.register(
        name="read_signin_code",
        description="Read the sign-in code off your phone: the code that just arrived by SMS, read through Phone Link's Notifications tab — only inside a sign-in you asked VYUK to complete, only with your yes every time (say approve when asked), and never stored, logged, or spoken back. Two codes arriving means it asks which one by sender, never guesses; no code yet means it says so and you read it aloud instead. Authenticator app codes cannot be read this way. This asks first.",
        parameters={"type": "object", "properties": {
            "sender": {"type": "string",
                       "description": "Whose code it is, e.g. GitHub (narrows the search)"},
            "service": {"type": "string",
                        "description": "The service you are signing into (narrows the search)"},
            "approve": {"type": "boolean",
                        "description": "Your yes to reading the code this time (default false — it asks first)"},
        }, "required": []},
        handler=read_signin_code_handler,
    )
    registry.register(
        name="share_screen",
        description="Share my screen in this meeting: clicks the share button in Teams, Zoom, or Meet and verifies the local sharing indicator before claiming it is sharing — a missed button is an honest question, never a blind click. Say which app and what to share (screen, window, or tab). This asks first.",
        parameters={"type": "object", "properties": {
            "app": {"type": "string",
                    "description": "The meeting app: Teams, Zoom, or Meet"},
            "source": {"type": "string",
                       "description": "What to share: screen, window, or tab (default: screen)"},
        }, "required": []},
        handler=share_screen_handler,
    )
    registry.register(
        name="stop_sharing",
        description="Stop sharing my screen: stops the share in the meeting app and verifies the sharing indicator is gone before claiming it stopped. This asks first.",
        parameters={"type": "object", "properties": {
            "app": {"type": "string",
                    "description": "The meeting app: Teams, Zoom, or Meet"},
        }, "required": []},
        handler=stop_sharing_handler,
    )
    registry.register(
        name="present_file",
        description="Present this file: open it, start the slideshow (F5), and — when a meeting app is named — share that window too. 'Next slide' advances it. This asks first.",
        parameters={"type": "object", "properties": {
            "path": {"type": "string",
                     "description": "The file to present (required)"},
            "app": {"type": "string",
                    "description": "The meeting app to share it in: Teams, Zoom, or Meet"},
        }, "required": ["path"]},
        handler=present_file_handler,
    )
    registry.register(
        name="next_slide",
        description="Next slide: advance the running presentation by one slide. This asks first.",
        parameters={"type": "object", "properties": {}},
        handler=next_slide_handler,
    )
    registry.register(
        name="open_shared_doc",
        description="Open our shared doc: the doc opens in your real browser (already signed in), and the verify step is visible collaborator presence — it says plainly when no collaborator cursor is visible yet. Edits are typed with the existing click/type tools, never claimed without the doc showing them. This asks first.",
        parameters={"type": "object", "properties": {
            "url": {"type": "string",
                    "description": "The shared doc's link (required)"},
        }, "required": ["url"]},
        handler=open_shared_doc_handler,
    )
    registry.register(
        name="meeting_question",
        description="Ask the meeting a question: answers from the live transcript of the meeting in progress — what was just said, what was decided, who said it. Read-only.",
        parameters={"type": "object", "properties": {
            "question": {"type": "string",
                         "description": "The question about the meeting (required)"},
        }, "required": ["question"]},
        handler=meeting_question_handler,
    )
    registry.register(
        name="set_timer",
        description="Set a timer, an alarm, or a reminder: a duration ('in 20 minutes') is a timer, a clock time ('at 7am') is an alarm, a date and time is a reminder, and a repeat ('every day') repeats it. Say trigger_from with a contact's name and the reminder fires when that person calls. Alarms cannot wake a sleeping PC — it says so. This asks first.",
        parameters={"type": "object", "properties": {
            "duration_minutes": {"type": "number",
                                 "description": "Minutes from now (for a timer)"},
            "at": {"type": "string",
                   "description": "Clock time, e.g. 7am (for an alarm)"},
            "date": {"type": "string",
                     "description": "Date, e.g. 2026-12-07 (for a reminder)"},
            "repeat": {"type": "string",
                       "description": "Repeat: daily, weekly, or monthly"},
            "message": {"type": "string",
                        "description": "What the timer or reminder is for"},
            "trigger_from": {"type": "string",
                             "description": "A contact's name: fire when they call"},
        }, "required": []},
        handler=set_timer_handler,
    )
    registry.register(
        name="list_timers",
        description="What is waiting? Timers, alarms and reminders in one view — the scheduler rows plus the pending alarms, with call triggers shown. Read-only.",
        parameters={"type": "object", "properties": {}},
        handler=list_timers_handler,
    )
    registry.register(
        name="snooze_alarm",
        description="Snooze a ringing alarm (10 minutes by default). Say which alarm by its label, or nothing when only one is ringing. This asks first.",
        parameters={"type": "object", "properties": {
            "alarm_id": {"type": "string",
                         "description": "The alarm's id or label (default: the one ringing)"},
            "minutes": {"type": "integer",
                        "description": "Minutes to snooze for (default 10)"},
        }, "required": []},
        handler=snooze_alarm_handler,
    )
    registry.register(
        name="dismiss_alarm",
        description="Dismiss a ringing alarm. Say which one by its label, or nothing when only one is ringing. This asks first.",
        parameters={"type": "object", "properties": {
            "alarm_id": {"type": "string",
                         "description": "The alarm's id or label (default: the one ringing)"},
        }, "required": []},
        handler=dismiss_alarm_handler,
    )
    registry.register(
        name="cancel_timer",
        description="Cancel a timer, alarm, or reminder by its label. No label lists what is waiting to pick from. This asks first.",
        parameters={"type": "object", "properties": {
            "label": {"type": "string",
                      "description": "The timer, alarm, or reminder label to cancel"},
        }, "required": []},
        handler=cancel_timer_handler,
    )
    registry.register(
        name="dev_workflow",
        description="Developer workflows by voice: run_tests (pytest in the background, verdict plus failing test names), git_status (the top changes), build (the repo's build command, asked once and remembered), what_changed (the last five commits plus diff stats). The repo is asked once and remembered. No arbitrary commands — only these four named workflows. This asks first.",
        parameters={"type": "object", "properties": {
            "workflow": {"type": "string", "enum": ["run_tests", "git_status", "build", "what_changed"],
                         "description": "The workflow (required)"},
            "repo": {"type": "string",
                     "description": "The repo folder (default: the remembered repo)"},
            "build_command": {"type": "string",
                              "description": "The build command, spoken by the owner (remembered for next time)"},
            "timeout_s": {"type": "number",
                          "description": "Seconds to wait for the background job (default 120)"},
        }, "required": ["workflow"]},
        handler=dev_workflow_handler,
    )
    registry.register(
        name="start_focus",
        description="Focus mode on: close or minimise the apps that distract you (your list, never invented — minimise is the safe default, close is your explicit choice), quiet hours on, and a timer for the session. Nothing is blocked or enforced — reopening a distractor just gets a nudge. This asks first.",
        parameters={"type": "object", "properties": {
            "minutes": {"type": "integer",
                        "description": "Focus session length in minutes (default 60, max 720)"},
            "distractions": {"type": "string",
                             "description": "Apps or sites that distract you, comma-separated (asked once and remembered)"},
            "mode": {"type": "string",
                     "description": "minimise (default) or close"},
        }, "required": []},
        handler=start_focus_handler,
    )
    registry.register(
        name="end_focus",
        description="End focus mode: cancels the timer, restores the previous quiet-hours window, focuses the minimised windows back, and offers the closed apps for reopening. This asks first.",
        parameters={"type": "object", "properties": {}},
        handler=end_focus_handler,
    )
    registry.register(
        name="set_distractions",
        description="Set the apps or sites that distract you (replaces the list, or adds to it). The list is yours, never invented. This asks first.",
        parameters={"type": "object", "properties": {
            "distractions": {"type": "string",
                             "description": "Apps or sites, comma-separated"},
            "add": {"type": "string",
                    "description": "Apps or sites to add to the existing list"},
        }, "required": []},
        handler=set_distractions_handler,
    )
    registry.register(
        name="focus_status",
        description="Am I in focus mode? The session state — how long is left, what is closed or minimised, and whether a distractor was reopened mid-session. Read-only.",
        parameters={"type": "object", "properties": {}},
        handler=focus_status_handler,
    )
    registry.register(
        name="connect_other_pc",
        description="Connect to my other PC: wakes it first when its MAC is recorded (the wake packet has no acknowledgement, so a sleeping PC may still refuse), pairs with the 6-digit PIN on its companion screen — asked every time, never stored — and posts a banner on the other PC saying a remote session is active. If the banner cannot be set, the session is refused rather than controlling a PC invisibly. This asks first.",
        parameters={"type": "object", "properties": {
            "target": {"type": "string",
                       "description": "The other PC's name (required)"},
            "pin": {"type": "string",
                    "description": "The 6-digit PIN on the other PC's companion screen (asked every time)"},
            "host": {"type": "string",
                     "description": "The other PC's IP address or hostname (asked once and remembered)"},
            "mac": {"type": "string",
                    "description": "The other PC's MAC address, for wake-on-LAN (asked once and remembered)"},
        }, "required": ["target"]},
        handler=connect_other_pc_handler,
    )
    registry.register(
        name="remote_control",
        description="Do one thing on the connected PC: click, double-click, right-click, scroll, or move (fractions of its screen, or relative moves), type text, press keys, fetch its screen (saved and read back in the same turn, about one frame per second), read or set its clipboard, list or download its files (download-only), media, power, or status. Power shutdown and restart need a second confirmation, and the other PC still asks its owner on its own screen. This asks first.",
        parameters={"type": "object", "properties": {
            "action": {"type": "string", "enum": ["click", "double_click", "right_click", "scroll", "move", "type", "key", "screen", "clipboard", "files", "download", "media", "power", "status"],
                       "description": "What to do (required)"},
            "text": {"type": "string",
                     "description": "Text to type, or to set on the clipboard"},
            "keys": {"type": "string",
                     "description": "Keys to press, e.g. alt+tab"},
            "fx": {"type": "number",
                   "description": "Click x as a fraction of the screen (0..1)"},
            "fy": {"type": "number",
                   "description": "Click y as a fraction of the screen (0..1)"},
            "dx": {"type": "integer",
                   "description": "Relative mouse move in x"},
            "dy": {"type": "integer",
                   "description": "Relative mouse move in y"},
            "amount": {"type": "integer",
                       "description": "Scroll amount"},
            "path": {"type": "string",
                     "description": "Folder to list, or file to download, on the other PC"},
            "power_action": {"type": "string",
                             "description": "Power action: lock, sleep, shutdown, or restart"},
            "confirm": {"type": "boolean",
                        "description": "Second confirmation for shutdown or restart (default false)"},
            "media_action": {"type": "string",
                             "description": "Media action: play_pause, next, previous, or stop"},
            "percent": {"type": "integer",
                        "description": "Volume percent on the other PC"},
        }, "required": ["action"]},
        handler=remote_control_handler,
    )
    registry.register(
        name="disconnect_other_pc",
        description="Disconnect from the other PC: revokes its session token and forgets it here. Always succeeds locally, even when the other PC is already gone. This asks first.",
        parameters={"type": "object", "properties": {}},
        handler=disconnect_other_pc_handler,
    )
    registry.register(
        name="describe_remote_screen",
        description="Describe what's on the other PC's saved screen: the voice path to the phase21-remote-screen.jpg the screen action saves. Read-only — it reads the saved frame, never fetches a new one (say 'show me the other PC's screen' for a fresh capture). Say what to look for, or leave it out for a general description.",
        parameters={"type": "object", "properties": {
            "question": {"type": "string",
                         "description": "What to look for on the other PC's screen (optional)"},
        }, "required": []},
        handler=describe_remote_screen_handler,
    )
    registry.register(
        name="eyes_on",
        description="Eyes on: VYUK watches the screen and speaks when something meaningful changes — a dialog appearing, a new window, a notification, the app changing. Quiet by default (verbosity 1, only important things); verbosity 2 adds button and focused-text changes, 3 narrates every text change. A progress bar advancing is silence, not speech. Say 'eyes off' any time to stop. This asks first.",
        parameters={"type": "object", "properties": {
            "verbosity": {"type": "integer",
                          "description": "Verbosity: 1 only important things (default), 2 standard, 3 everything"},
            "kinds": {"type": "string",
                      "description": "Change kinds to report, comma-separated (default: the remembered list)"},
        }, "required": []},
        handler=eyes_on_handler,
    )
    registry.register(
        name="eyes_off",
        description="Eyes off: stop eyes mode. Always works, including mid-sentence. This asks first.",
        parameters={"type": "object", "properties": {}},
        handler=eyes_off_handler,
    )
    registry.register(
        name="eyes_status",
        description="Are my eyes on? Eyes mode state — running or not, verbosity, what it reports, how many changes it has seen and spoken, and the last thing it said. Read-only.",
        parameters={"type": "object", "properties": {}},
        handler=eyes_status_handler,
    )
    registry.register(
        name="eyes_set_verbosity",
        description="Set eyes verbosity: 1 only important things, 2 adds button and focused-text changes, 3 narrates every text change ('tell me everything'). This asks first.",
        parameters={"type": "object", "properties": {
            "level": {"type": "integer", "enum": [1, 2, 3],
                      "description": "Verbosity level (required)"},
        }, "required": ["level"]},
        handler=eyes_set_verbosity_handler,
    )
    registry.register(
        name="eyes_pause",
        description="Quiet for a minute: pause eyes mode without turning it off — it resumes with a fresh baseline, so no flood of stale changes speaks. This asks first.",
        parameters={"type": "object", "properties": {
            "minutes": {"type": "number",
                        "description": "Minutes to stay quiet (default 1)"},
        }, "required": []},
        handler=eyes_pause_handler,
    )
    registry.register(
        name="eyes_kinds",
        description="Edit what eyes mode reports: add or remove a change kind (new_window, new_dialog, notification, foreground_app_change, button_enabled, focused_text, text_change), or list the current kinds. This asks first.",
        parameters={"type": "object", "properties": {
            "action": {"type": "string",
                       "description": "add, remove, or list (default list)"},
            "kind": {"type": "string",
                     "description": "The change kind to add or remove"},
        }, "required": []},
        handler=eyes_kinds_handler,
    )
    registry.register(
        name="legacy_record",
        description="The legacy record: six questions decide what happens to your VYUK memories — who gets them, what they get, what gets deleted instead, who is barred, what triggers it, and how the bundle is handed over. Set answers one question at a time (read back and confirmed); get reads the whole record back; test runs the test-mode trigger — a verified copy of the bundle is exported and the action written to the ledger, nothing is wiped, ever, in test mode. An unanswered question stays undecided and its action refuses until decided — nothing is guessed. The record is encrypted with your stored backup passphrase (never an argument, never spoken); a barred person is refused even with the passphrase. This asks first.",
        parameters={"type": "object", "properties": {
            "action": {"type": "string", "enum": ["set", "get", "test"],
                       "description": "set (answer a question), get (read it back), or test (test the trigger) (required)"},
            "question": {"type": "string",
                         "description": "The question: beneficiary, scope, delete, barred, trigger, or handover"},
            "answer": {"type": "string",
                       "description": "Your answer, in your words (verbatim)"},
            "invoked_by": {"type": "string",
                           "description": "Who is invoking the trigger (a barred name refuses it)"},
        }, "required": ["action"]},
        handler=legacy_record_handler,
    )
    registry.register(
        name="legacy_status",
        description="Legacy status: how many of the six legacy questions are decided, and which are still undecided. The answers themselves stay encrypted — this never needs the passphrase. Read-only.",
        parameters={"type": "object", "properties": {}},
        handler=legacy_status_handler,
    )
