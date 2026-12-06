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
from pathlib import Path

#: The acknowledgement file: {"last_seen_generated_at": <iso str>}.
SEEN_FILE_NAME = "crash_dialog_seen.json"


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


def crash_dialog_text(signature: dict | None) -> str:
    """What the dialog says for one (pending) crash record — or the
    clean-shutdown line when there is none. Plain words, no jargon,
    and the offer is part of the text so the voice read carries it
    too."""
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
    body += (" You can send the crash report to help fix it, or "
             "just continue — the crash stays recorded locally "
             "either way.")
    return body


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
