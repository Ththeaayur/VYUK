"""The crash dialog (Wave 4e, W-22, owner decision D-22).

What it says, what it offers. The crash RECORDING already exists
(``core/feedback_report.py``: the excepthook records the crash
signature — exception type + first app-tree frame only, never the
message — in ``data/crash_signatures.jsonl``); what was missing is
the dialog itself: telling the owner on the next launch that VYUK
crashed last time, what happened, and what they can do about it.

The dialog says, in plain words:

* what happened — the error type, where in VYUK's own code, and
  when (the newest crash since the owner was last told);
* what was NOT recorded — nothing said or done, no message, no
  content: only the error type and the code location;
* the offer — "Send the crash report" (the existing frozen-bundle
  export, previewed first, sent only with consent) or "Continue"
  (just carry on; the crash stays recorded locally).

Installer Phase 4 (I1) — the FIRST-RUN crash dialog. The
signature path above cannot fire on a true first run: recording
is gated on the Settings opt-in (``feedback_reporting_enabled``,
default off), which a first-run user never had a chance to turn
on. So a first run that vanishes leaves no signature and no
dialog — the crash is never told. The close that does NOT
reverse the opt-in is the unclean-exit marker: a file written
at boot and removed ONLY when the event loop returns normally
(main.py). It says nothing about what happened — only that the
last run did not shut down cleanly. A kill, a segfault, a power
loss, or an exception out of app.exec() leaves it; a clean quit
removes it. The marker carries no exception, no location, no
content, so writing it does not record a crash in the opt-in's
sense — and the signature path (what was recorded, when, and
the Send offer) still needs the opt-in. The first-run dialog
therefore has three offers: Send (only when a signature exists
— there is nothing to send from a marker alone), "Start fresh"
(forget the crash and restart setup from the beginning), and
Continue (resume setup where it left off). What the marker
cannot see is a crash that happens before it is written (a
failure in the first instants of main()) or a marker file
deleted by hand — both stay uncovered, and the text says
"didn't shut down cleanly", never "crashed", because a
force-quit looks identical.

This module is stdlib-only and Qt-free: it decides what is pending
and what the dialog says. The GUI dialog lives in
``gui/crash_dialog.py``; the startup check that shows it lives next
to the recovery check (``gui/window_memory_activity.py``). The
voice read is the ``report_last_crash`` funnel tool, which returns
exactly this text. Acknowledgement is stored as the ``generated_at``
of the last signature the owner was told about, so the 50-line
rotation of the signatures file can never resurrect an old crash.
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

#: The acknowledgement file: {"last_seen_generated_at": <iso str>}.
SEEN_FILE_NAME = "crash_dialog_seen.json"

#: The unclean-exit marker: {"started_at": <iso>, "pid": <int>}.
#: Written at boot, removed only on a clean exit. Its presence
#: at the next boot says the last run did not shut down cleanly
#: — nothing more.
MARKER_FILE_NAME = "unclean_exit.marker"

#: Whether the PREVIOUS run left its marker behind — set by
#: mark_run_started() at boot, consumed by the first-run crash
#: check. The file itself is the current run's marker by the
#: time the GUI runs, so the check reads this flag, never the
#: file.
_PREVIOUS_RUN_UNCLEAN = False


def _signatures_path() -> Path:
    from .config import DATA_DIR

    return DATA_DIR / "crash_signatures.jsonl"


def _seen_path() -> Path:
    from .config import DATA_DIR

    return DATA_DIR / SEEN_FILE_NAME


def _read_seen(*, seen_path=None) -> str | None:
    """The generated_at the owner was last told about, or None."""
    target = Path(seen_path) if seen_path is not None else _seen_path()
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — unreadable reads as never told
        return None
    if not isinstance(data, dict):
        return None
    seen = data.get("last_seen_generated_at")
    return str(seen) if seen else None


def pending_crash(*, path=None, seen_path=None) -> dict | None:
    """The newest crash the owner has not yet been told about, or
    None when there is none (no crash recorded, or every recorded
    crash already acknowledged). The returned dict is the signature
    record plus ``unseen_count`` — how many crashes sit behind it
    since the owner was last told. Never raises."""
    try:
        from .feedback_report import crash_signatures
    except Exception:  # noqa: BLE001 — no signatures, no dialog
        return None
    try:
        signatures = crash_signatures(path=path)
    except Exception:  # noqa: BLE001 — unreadable store is empty
        return None
    if not signatures:
        return None
    seen = _read_seen(seen_path=seen_path)
    unseen = [s for s in signatures
              if not seen or str(s.get("generated_at") or "") > seen]
    if not unseen:
        return None
    newest = dict(unseen[-1])
    newest["unseen_count"] = len(unseen)
    return newest


def _split_signature(signature: str) -> tuple[str, str]:
    """("TypeError", "module:func:123") from "TypeError at
    module:func:123" — or ("", "") when the shape is unknown."""
    text = str(signature or "").strip()
    if " at " not in text:
        return "", ""
    exc_type, location = text.split(" at ", 1)
    return exc_type.strip(), location.strip()


def crash_dialog_text(signature: dict | None, *,
                      first_run: bool = False) -> str:
    """What the dialog says for one (pending) crash record — or the
    clean-shutdown line when there is none. Plain words, no jargon,
    and the offer is part of the text so the voice read carries it
    too. ``first_run`` names the Start fresh offer (the dialog
    offers it when the crash happened during setup); the default
    text is byte-identical to the Wave 4e wording."""
    if not signature:
        return ("No crash recorded — VYUK shut down cleanly last "
                "time.")
    exc_type, location = _split_signature(
        signature.get("signature") or "")
    when = str(signature.get("generated_at") or "").replace("T", " ")
    count = int(signature.get("unseen_count") or 1)
    if count > 1:
        head = (f"VYUK crashed {count} times since you last looked — "
                "the latest was ")
    else:
        head = "VYUK crashed last time — "
    if exc_type and location:
        what = f"a {exc_type} in {location}"
    elif exc_type:
        what = f"a {exc_type}"
    else:
        what = "an error"
    body = f"{head}{what}"
    if when:
        body += f", at {when}"
    body += (". Nothing you said or did was recorded — only the "
             "error type and where in VYUK's own code it happened.")
    if first_run:
        body += (" You can send the crash report to help fix it, "
                 "start fresh and set up from the beginning, or "
                 "just continue where you left off — the crash "
                 "stays recorded locally either way.")
    else:
        body += (" You can send the crash report to help fix it, or "
                 "just continue — the crash stays recorded locally "
                 "either way.")
    return body


def unclean_exit_text() -> str:
    """What the first-run dialog says when the last run left no
    signature — only the marker: VYUK did not shut down cleanly.
    It says "didn't shut down cleanly", never "crashed": a
    force-quit looks identical, and the sentence must not claim
    a crash it cannot prove. The Start fresh / Continue offer is
    part of the text so the voice read carries it too. There is
    no Send offer here — a marker alone is nothing to send."""
    return ("VYUK didn't shut down cleanly last time — it may "
            "have crashed, or it may have been closed while it "
            "was still running. Nothing you said or did was "
            "recorded. You can start fresh and set up from the "
            "beginning, or just continue where you left off.")


def _marker_path() -> Path:
    from .config import DATA_DIR

    return DATA_DIR / MARKER_FILE_NAME


def mark_run_started(*, path: str | Path | None = None) -> bool:
    """Write this run's unclean-exit marker (main.py calls this
    at boot, next to install_crash_hook). Returns True when a
    PREVIOUS run's marker was still there — the last run did
    not shut down cleanly — and records that fact in the module
    flag for the first-run crash check. The marker carries only
    a start time and a pid: no exception, no location, no
    content. Never raises."""
    global _PREVIOUS_RUN_UNCLEAN
    target = Path(path) if path is not None else _marker_path()
    previous = False
    try:
        previous = target.exists()
    except Exception:  # noqa: BLE001 — unreadable reads as clean
        previous = False
    _PREVIOUS_RUN_UNCLEAN = bool(previous)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(
            {"started_at": datetime.now().isoformat(
                timespec="seconds"),
             "pid": os.getpid()},
            sort_keys=True) + "\n", encoding="utf-8")
    except Exception:  # noqa: BLE001 — a failed mark reads as clean
        pass
    return bool(previous)


def previous_run_was_unclean() -> bool:
    """Whether the previous run left its marker behind (set by
    mark_run_started() at boot). Never raises."""
    try:
        return bool(_PREVIOUS_RUN_UNCLEAN)
    except Exception:  # noqa: BLE001 — unreadable reads as clean
        return False


def mark_clean_exit(*, path: str | Path | None = None) -> None:
    """Remove this run's marker: the event loop returned normally,
    so the run shut down cleanly (main.py calls this after
    app.exec() returns). A kill, a segfault, or an exception out
    of app.exec() never reaches this line, so the marker survives
    those. Never raises."""
    target = Path(path) if path is not None else _marker_path()
    try:
        target.unlink(missing_ok=True)
    except Exception:  # noqa: BLE001 — a stuck marker is told once
        pass


def clear_unclean_marker(*, path: str | Path | None = None) -> None:
    """Consume the unclean-exit state: remove the marker file and
    reset the flag, so the next launch does not show the same
    unclean exit again. The first-run crash check calls this
    after showing the dialog, whatever the user chose. Never
    raises."""
    global _PREVIOUS_RUN_UNCLEAN
    _PREVIOUS_RUN_UNCLEAN = False
    mark_clean_exit(path=path)


def first_run_crash_state(*, path=None,
                          seen_path=None) -> dict:
    """What the first-run crash check needs in one read: the
    pending signature (or None) and whether the previous run
    left its marker. Never raises — an unreadable store reads
    as nothing to tell."""
    try:
        signature = pending_crash(path=path, seen_path=seen_path)
    except Exception:  # noqa: BLE001 — no signature, no dialog
        signature = None
    return {"signature": signature,
            "unclean": previous_run_was_unclean()}


def acknowledge_pending(*, path=None, seen_path=None) -> bool:
    """Mark the pending crash as told-about, so the next launch
    does not show it again. Stores the newest signature's
    ``generated_at``. Returns True when something was marked (or
    when there was nothing pending); False only when the mark
    itself failed to persist. Never raises."""
    try:
        from .feedback_report import crash_signatures
    except Exception:  # noqa: BLE001 — nothing to mark
        return True
    try:
        signatures = crash_signatures(path=path)
    except Exception:  # noqa: BLE001 — unreadable store is empty
        return True
    if not signatures:
        return True
    newest = signatures[-1]
    target = Path(seen_path) if seen_path is not None else _seen_path()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(
            {"last_seen_generated_at":
             str(newest.get("generated_at") or "")},
            sort_keys=True) + "\n", encoding="utf-8")
        return True
    except Exception:  # noqa: BLE001 — a failed mark is reported
        return False
