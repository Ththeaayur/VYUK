"""Feedback and crash reports that carry no content (loophole batch 7,
#6).

The fork in the audit: a report that carries the answer, the chat
history or the memory leaks private facts off the machine; a report
that carries nothing is useless. The close is a fixed report shape:

* an answer-feedback report carries ONLY the feedback label plus the
  SHA-256 hash of the turn — never the words;
* a crash report carries ONLY the crash signature (the exception
  type + the app code location) — never the exception message, which
  can itself carry user text (a file path, a pasted value).

Everything in this module is Qt-free and pure except the crash
hook itself. The opt-in (ConfigSpec ``feedback_reporting_enabled``,
default False) is read live at crash time: with the opt-in off, the
hook records nothing at all. The opt-in lives in Settings, separate
from the first-run sign-in — no first-run or sign-in module
references it (pinned by a suite scan).

The send shape is the PF-10 frozen bundle (gui/window_trust.py):
build_report_bundle() takes a validated feedback/crash report and
merges it under "feedback"/"crash" after report_carries_no_content;
the dialog previews exactly what ships and exports only with
consent. There is no endpoint and no upload. A pending report is
sent only from the Settings feedback card, after the user previews
the exact text, approves it, and then either opens an email draft
addressed to SUPPORT_EMAIL with that text as the body or exports
that same text to a file. Filing a report never sends it.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

#: The labels an answer-feedback report may carry. Small on
#: purpose: a label is a vote, not a transcript.
FEEDBACK_LABELS = ("helpful", "not_helpful", "wrong")

SUPPORT_EMAIL = "vyuk.support@gmail.com"

FEEDBACK_TOGGLE_LABEL = "Record feedback and crash reports on this PC"

FEEDBACK_CARD_LOCATION = (
    "Settings, Privacy and permissions, the Feedback and crash "
    "reports card")

#: The ONLY keys a feedback/crash report may carry. No "content",
#: no "transcript", no "answer", no "history", no "memory" — a
#: report with any other key fails report_carries_no_content.
REPORT_KEYS = frozenset({
    "kind", "label", "signature", "turn_hash", "app", "version",
    "generated_at",
})

#: Crash signatures are kept locally, newest last, oldest-first
#: rotation (the batch-6 archive shape, at a smaller scale).
CRASH_SIGNATURES_LIMIT = 50

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_EXC_TYPE = re.compile(r"^[A-Za-z_][\w.]*$")
_LOCATION = re.compile(r"^[\w.]+:[\w.]+:\d+$")
_SIGNATURE = re.compile(
    r"^[A-Za-z_][\w.]* at [\w.]+:[\w.]+:\d+$")


def _version() -> str:
    """The app version for a report, or "unknown". Never raises."""
    try:
        from .version import VERSION

        return str(VERSION)
    except Exception:  # noqa: BLE001 — unknown is an honest version
        return "unknown"


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def turn_hash(turn_text: str) -> str:
    """The SHA-256 of one turn's canonical text (stripped). A hash
    is one-way: it lets the team count identical turns, never read
    one. Empty text hashes to the hash of "" — still a hash, never
    content."""
    return hashlib.sha256(
        str(turn_text or "").strip().encode("utf-8")).hexdigest()


def _redact_line(line: str) -> str:
    try:
        from .fleet_redaction import redact_log_text
        return redact_log_text(line)["redacted"]
    except Exception:
        return line


def _atomic_write(target: Path, text: str) -> None:
    from . import store_base
    target.parent.mkdir(parents=True, exist_ok=True)
    store_base.atomic_write(target, text)

def build_feedback_report(label: str, turn_text: str,
                          *, version: str | None = None) -> dict:
    """One answer-feedback report: the label + the turn hash.
    Raises ValueError on an unknown label — a report with a
    free-text label could smuggle content in the label itself."""
    if label not in FEEDBACK_LABELS:
        raise ValueError(f"unknown feedback label: {label!r}")
    return {
        "kind": "feedback",
        "label": label,
        "turn_hash": turn_hash(turn_text),
        "app": "VYUK",
        "version": version if version is not None else _version(),
        "generated_at": _now_iso(),
    }


def build_crash_report(exc_type: str, location: str,
                       *, version: str | None = None) -> dict:
    """One crash report: the signature (type + app code location).
    The exception message is NEVER an input here — it cannot leak
    because there is nowhere to put it. Raises ValueError on a
    malformed type or location."""
    exc_type = str(exc_type or "").strip()
    location = str(location or "").strip()
    if not _EXC_TYPE.match(exc_type):
        raise ValueError(f"malformed exception type: {exc_type!r}")
    if not _LOCATION.match(location):
        raise ValueError(f"malformed crash location: {location!r}")
    return {
        "kind": "crash",
        "signature": f"{exc_type} at {location}",
        "app": "VYUK",
        "version": version if version is not None else _version(),
        "generated_at": _now_iso(),
    }


#: The ONLY keys a diagnostics report may carry. Like REPORT_KEYS
#: it is a closed shape — but a diagnostics report is NOT a
#: feedback/crash report (its doctor + ledger values are LISTS
#: of single-line sentences), so it has its own validator
#: (diagnostics_report_is_safe) instead of
#: report_carries_no_content.
DIAGNOSTICS_REPORT_KEYS = frozenset({
    "kind", "app", "version", "generated_at", "doctor", "ledger",
})


def build_diagnostics_report(*, doctor_lines, ledger_sentences,
                             version: str | None = None) -> dict:
    """One diagnostics report (Phase 18 §6b, installer plan
    D-DIST-3): the app version, the Doctor summary as a list of
    single-line sentences, and the ledger excerpt as a list of
    ledger sentences — NOTHING else. No prompt, reply, memory,
    screen, file or log content: a caller that passes a
    multi-line line gets ValueError, because a multi-line value
    is where content hides. The report is a FILE the user sends
    by hand (there is no support endpoint); writing it is a
    separate step (write_diagnostics_report)."""
    doctor = [_redact_line(str(line).strip())
              for line in (doctor_lines or [])]
    ledger = [_redact_line(str(line).strip())
              for line in (ledger_sentences or [])]
    for line in doctor + ledger:
        if not line or "\n" in line or "\r" in line:
            raise ValueError(
                "diagnostics lines must be single-line sentences")
    return {
        "kind": "diagnostics",
        "app": "VYUK",
        "version": version if version is not None else _version(),
        "generated_at": _now_iso(),
        "doctor": doctor,
        "ledger": ledger,
    }


def diagnostics_report_is_safe(report: Any) -> bool:
    """The diagnostics content-freedom validator: True only for a
    dict with kind "diagnostics", keys all in
    DIAGNOSTICS_REPORT_KEYS, and doctor/ledger lists of
    single-line strings. Never raises; a non-dict is not a
    report."""
    try:
        if not isinstance(report, dict):
            return False
        if not set(report) <= DIAGNOSTICS_REPORT_KEYS:
            return False
        if report.get("kind") != "diagnostics":
            return False
        for key in ("doctor", "ledger"):
            value = report.get(key)
            if not isinstance(value, list):
                return False
            for line in value:
                if not isinstance(line, str) or not line.strip() \
                        or "\n" in line or "\r" in line:
                    return False
                if _redact_line(line) != line:
                    return False
        for key, value in report.items():
            if isinstance(value, str) and "\n" in value:
                return False
        return True
    except Exception:  # noqa: BLE001 — an uncheckable report fails
        return False


def diagnostics_report_path(*, stamp: str | None = None) -> Path:
    """The default diagnostics file path:
    data/diagnostics/vyuk-diagnostics-<stamp>.json. Resolved
    lazily so importing this module never touches data/."""
    from .config import DATA_DIR

    stamp = stamp or datetime.now().strftime("%Y%m%d-%H%M%S")
    return DATA_DIR / "diagnostics" / f"vyuk-diagnostics-{stamp}.json"


def write_diagnostics_report(report: dict, *,
                             path: str | Path | None = None) -> Path | None:
    """Write a diagnostics report to disk (the file is the
    transport — there is no support endpoint to upload to, the
    core/feedback_report.py no-upload precedent). Refuses an
    unsafe report (diagnostics_report_is_safe) — nothing is
    written. Returns the path written, or None on any failure.
    Never raises."""
    try:
        if not diagnostics_report_is_safe(report):
            return None
        target = Path(path) if path is not None \
            else diagnostics_report_path()
        _atomic_write(target, json.dumps(
            report, indent=2, sort_keys=True) + "\n")
        return target
    except Exception:  # noqa: BLE001 — a failed write is None
        return None


def report_carries_no_content(report: Any) -> bool:
    """The content-freedom validator: True only for a report whose
    keys are all in REPORT_KEYS, whose label (feedback) is in the
    allow-list, whose turn hash is a 64-hex digest, whose crash
    signature matches the type-at-location shape, and whose values
    are all single-line (content cannot hide in a multi-line
    value). Never raises; a non-dict is not a report.

    Bug reports and feature requests are NOT no-content reports —
    they carry the user's own redacted words by design (see
    ``bug_report_is_safe``). They must never pass this validator.
    """
    try:
        if not isinstance(report, dict):
            return False
        if not set(report) <= REPORT_KEYS:
            return False
        kind = report.get("kind")
        if kind == "feedback":
            if report.get("label") not in FEEDBACK_LABELS:
                return False
            if not _HEX64.match(str(report.get("turn_hash") or "")):
                return False
        elif kind == "crash":
            if not _SIGNATURE.match(str(report.get("signature") or "")):
                return False
        else:
            return False
        for value in report.values():
            if isinstance(value, str) and "\n" in value:
                return False
        return True
    except Exception:  # noqa: BLE001 — an uncheckable report fails
        return False


# ---------------------------------------------------------------------------
# Phase 19 item 7 — bug reports + feature requests (user-controlled)
#
# The tension, stated plainly: a useful bug report needs the user's
# words ("what happened"), and the no-content rule exists because
# words leak private facts. The resolution is redact-first + preview
# + approve: the user's words pass the same redaction engine as the
# diagnostics preview (fleet_redaction.redact_log_text), the REDACTED
# text is shown to the user for approval, and what they approve is
# exactly what ships — nothing more. The user can delete any part.
# Nothing is sent without the user saying so: no auto-send, no send
# on crash, no send on toggle-on. The opt-in gates RECORDING, not
# just sending: off means nothing is recorded at all.
# ---------------------------------------------------------------------------

BUG_REPORT_CATEGORIES = ("wrong answer", "did the wrong thing",
                         "did nothing", "crashed", "too slow")
FEATURE_REQUEST_CATEGORIES = ("new capability", "improvement",
                              "integration", "other")

#: The ONLY keys a bug/feature report may carry. "words_redacted" is
#: the redacted user text; there is no "words" key — raw words are
#: never stored, only shown once for approval and then dropped.
BUG_REPORT_KEYS = frozenset({
    "kind", "category", "words_redacted", "redactions", "turn_hash",
    "approved", "approved_at", "app", "version", "generated_at",
})


def feedback_enabled() -> bool:
    """The opt-in, read live (flipping it off mid-session stops
    recording at once — same rule as the crash hook)."""
    try:
        from .config import config

        return bool(getattr(config, "feedback_reporting_enabled", False))
    except Exception:  # noqa: BLE001 — unreadable config means off
        return False


def redact_user_words(text: str) -> dict:
    """Redact the user's words with the diagnostics engine. Returns
    {"redacted": str, "redactions": [{type, count}]} — types and
    counts only, never a redacted value."""
    from .fleet_redaction import redact_log_text

    out = redact_log_text(str(text or ""))
    return {"redacted": out["redacted"], "redactions": out["log"]}


def build_bug_report(category: str, words: str, *,
                     turn_hash: str | None = None,
                     version: str | None = None) -> dict:
    """One bug report: a structured category + the user's words,
    redacted first. Raises ValueError on an unknown category or on
    empty words, and RuntimeError when the opt-in is off — with the
    opt-in off, "report a problem" explains that feedback is off
    and offers to turn it on; it records nothing. The report is
    born UNAPPROVED: ``approved`` flips only via ``approve_report``,
    after the user has seen the redacted preview."""
    if not feedback_enabled():
        raise RuntimeError(
            "feedback reporting is off - turn on '" +
            FEEDBACK_TOGGLE_LABEL + "' in " +
            FEEDBACK_CARD_LOCATION + " to report a problem. "
            "Nothing was recorded.")
    if category not in BUG_REPORT_CATEGORIES:
        raise ValueError(f"unknown bug category: {category!r}")
    if not (words or "").strip():
        raise ValueError("a bug report needs the user's words")
    redacted = redact_user_words(words)
    return {
        "kind": "bug_report",
        "category": category,
        "words_redacted": redacted["redacted"],
        "redactions": redacted["redactions"],
        "turn_hash": turn_hash,
        "approved": False,
        "approved_at": None,
        "app": "VYUK",
        "version": version if version is not None else _version(),
        "generated_at": _now_iso(),
    }


def build_feature_request(category: str, words: str, *,
                          version: str | None = None) -> dict:
    """One feature request: a category + the user's words, redacted
    first. Same opt-in and approval rules as a bug report."""
    if not feedback_enabled():
        raise RuntimeError(
            "feedback reporting is off - turn on '" +
            FEEDBACK_TOGGLE_LABEL + "' in " +
            FEEDBACK_CARD_LOCATION + " to share an idea. "
            "Nothing was recorded.")
    if category not in FEATURE_REQUEST_CATEGORIES:
        raise ValueError(f"unknown feature category: {category!r}")
    if not (words or "").strip():
        raise ValueError("a feature request needs the user's words")
    redacted = redact_user_words(words)
    return {
        "kind": "feature_request",
        "category": category,
        "words_redacted": redacted["redacted"],
        "redactions": redacted["redactions"],
        "turn_hash": None,
        "approved": False,
        "approved_at": None,
        "app": "VYUK",
        "version": version if version is not None else _version(),
        "generated_at": _now_iso(),
    }


def approve_report(report: dict) -> dict:
    """The user saw the redacted preview and approved it — exactly
    what was previewed is what ships. Returns a new dict; the
    unapproved original is untouched."""
    if not isinstance(report, dict) or report.get("kind") not in (
            "bug_report", "feature_request"):
        raise ValueError("only a bug report or feature request can be "
                         "approved")
    if not bug_report_is_safe(report):
        raise ValueError("the report is not safe to approve — it fails "
                         "the redaction check")
    approved = dict(report)
    approved["approved"] = True
    approved["approved_at"] = _now_iso()
    return approved


def bug_report_is_safe(report: Any) -> bool:
    """The safety validator for bug/feature reports: only the
    allowed keys, a known category, and words that are already fully
    redacted (re-redacting them changes nothing — no email, path, or
    key shape survives). Never raises; a non-dict is not a report."""
    try:
        if not isinstance(report, dict):
            return False
        if not set(report) <= BUG_REPORT_KEYS:
            return False
        if report.get("kind") == "bug_report":
            if report.get("category") not in BUG_REPORT_CATEGORIES:
                return False
        elif report.get("kind") == "feature_request":
            if report.get("category") not in FEATURE_REQUEST_CATEGORIES:
                return False
        else:
            return False
        words = report.get("words_redacted", "")
        if not isinstance(words, str) or not words.strip():
            return False
        # Idempotence is the check: a fully-redacted text redacts to
        # itself. Anything the engine would still change is unsafe.
        if redact_user_words(words)["redacted"] != words:
            return False
        return True
    except Exception:  # noqa: BLE001 — an uncheckable report fails
        return False


def _read_jsonl_lines(target: Path) -> list:
    try:
        raw = target.read_bytes()
    except OSError:
        return []
    lines = []
    for line in raw.decode("utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            parsed = json.loads(line)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            lines.append(line)
    return lines


def _default_path() -> Path:
    """The local crash-signature file (data/crash_signatures.jsonl).
    Resolved lazily so importing this module never touches data/."""
    from .config import DATA_DIR

    return DATA_DIR / "crash_signatures.jsonl"


def record_crash_signature(exc_type: str, location: str, *,
                           path: str | Path | None = None,
                           limit: int = CRASH_SIGNATURES_LIMIT) -> bool:
    """Append one crash signature to the local file, keeping the
    last ``limit`` lines (oldest-first rotation). The file is
    LOCAL ONLY — nothing here sends anything anywhere. Returns
    True on success, False on any failure (including a malformed
    signature — a bad signature is dropped, never stored raw).
    Never raises."""
    try:
        record = build_crash_report(exc_type, location)
        target = Path(path) if path is not None else _default_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        lines = _read_jsonl_lines(target)
        lines.append(json.dumps(record, sort_keys=True))
        cap = limit if isinstance(limit, int) and not isinstance(
            limit, bool) and limit > 0 else CRASH_SIGNATURES_LIMIT
        lines = lines[-cap:]
        _atomic_write(target, "\n".join(lines) + "\n")
        return True
    except Exception:  # noqa: BLE001 — recording must never break
        return False


def crash_signatures(*, path: str | Path | None = None,
                     limit: int = CRASH_SIGNATURES_LIMIT) -> list[dict]:
    """The recorded crash signatures, newest last — validated ones
    only (a hand-edited line that fails the validator is skipped,
    never trusted). Never raises; [] on any failure."""
    try:
        target = Path(path) if path is not None else _default_path()
        if not target.exists():
            return []
        out = []
        for line in target.read_bytes().decode(
                "utf-8", errors="replace").splitlines():
            try:
                record = json.loads(line)
            except Exception:  # noqa: BLE001 — a bad line is skipped
                continue
            if report_carries_no_content(record):
                out.append(record)
        return out[-int(limit):] if limit and limit > 0 else out
    except Exception:  # noqa: BLE001 — a broken read is empty
        return []


def count_crash_signatures(*, path: str | Path | None = None) -> int:
    """How many crash signatures sit locally (the number the
    Settings feedback card's status line shows). Read-only —
    it never writes the file. Never raises; 0 on any failure."""
    try:
        return len(crash_signatures(path=path))
    except Exception:  # noqa: BLE001 — an unreadable store is empty
        return 0


#: Pending (filed, unapproved) feedback reports are kept locally,
#: newest last, oldest-first rotation (the same batch-6 archive
#: shape as the crash signatures, at the same scale). A report is
#: born unapproved and only ships after the owner previews and
#: approves it (``approve_report``) — filing is not sending.
PENDING_REPORTS_LIMIT = 50


def _pending_reports_path() -> Path:
    """The local pending-reports file (data/feedback_reports.jsonl).
    Resolved lazily so importing this module never touches data/."""
    from .config import DATA_DIR

    return DATA_DIR / "feedback_reports.jsonl"


def record_pending_report(report: dict, *,
                          path: str | Path | None = None,
                          limit: int = PENDING_REPORTS_LIMIT) -> bool:
    """Append one built bug/feature/feedback report to the local
    pending file, keeping the last ``limit`` lines. Only a report
    that passes its own validator is stored (``bug_report_is_safe``
    for bug/feature reports, ``report_carries_no_content`` for the
    hash-only feedback report) — a hand-built dict never lands.
    The file is LOCAL ONLY — nothing here sends anything anywhere.
    Returns True on success, False on any failure. Never raises."""
    try:
        if not isinstance(report, dict):
            return False
        if not (bug_report_is_safe(report)
                or report_carries_no_content(report)):
            return False
        target = Path(path) if path is not None \
            else _pending_reports_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        lines = _read_jsonl_lines(target)
        lines.append(json.dumps(report, sort_keys=True))
        cap = limit if isinstance(limit, int) and not isinstance(
            limit, bool) and limit > 0 else PENDING_REPORTS_LIMIT
        lines = lines[-cap:]
        _atomic_write(target, "\n".join(lines) + "\n")
        return True
    except Exception:  # noqa: BLE001 — recording must never break
        return False


def pending_reports(*, path: str | Path | None = None,
                    limit: int = PENDING_REPORTS_LIMIT) -> list[dict]:
    """The pending (filed, unapproved) reports, newest last —
    validated ones only (a hand-edited line that fails its
    validator is skipped, never trusted). Never raises; [] on
    any failure."""
    try:
        target = Path(path) if path is not None \
            else _pending_reports_path()
        if not target.exists():
            return []
        out = []
        for line in target.read_bytes().decode(
                "utf-8", errors="replace").splitlines():
            try:
                record = json.loads(line)
            except Exception:  # noqa: BLE001 — a bad line is skipped
                continue
            if bug_report_is_safe(record) \
                    or report_carries_no_content(record):
                out.append(record)
        return out[-int(limit):] if limit and limit > 0 else out
    except Exception:  # noqa: BLE001 — a broken read is empty
        return []


def count_pending_reports(*, path: str | Path | None = None) -> int:
    """How many pending reports sit locally. Read-only — it never
    writes the file. Never raises; 0 on any failure."""
    try:
        return len(pending_reports(path=path))
    except Exception:  # noqa: BLE001 — an unreadable store is empty
        return 0


_REPORT_TITLES = {
    "bug_report": "VYUK problem report",
    "feature_request": "VYUK feature request",
    "feedback": "VYUK answer feedback",
    "crash": "VYUK crash report",
}


def report_is_approved(report: Any) -> bool:
    """True only for a bug/feature report the user has approved.
    Answer-feedback and crash reports carry no approval field by
    design (REPORT_KEYS is closed), so their approval is the
    explicit send action in the Settings card, never a stored
    flag. Never raises."""
    try:
        return bool(isinstance(report, dict)
                    and report.get("kind") in (
                        "bug_report", "feature_request")
                    and report.get("approved") is True)
    except Exception:
        return False


def report_preview_text(report: dict) -> str:
    """The exact text that would be sent for one report: the body
    of the support email draft and the bytes of the exported file
    are this string, nothing added and nothing held back. The
    approval metadata is not part of it, so the preview before
    approving is byte-identical to what ships after. Raises
    ValueError on a report that fails its validator."""
    if not (bug_report_is_safe(report)
            or report_carries_no_content(report)):
        raise ValueError("the report is not safe to preview or send")
    kind = report.get("kind")
    lines = [_REPORT_TITLES[kind]]
    if kind in ("bug_report", "feature_request"):
        lines.append(f"Category: {report.get('category')}")
    if kind == "feedback":
        lines.append(f"Label: {report.get('label')}")
    if kind == "crash":
        lines.append(f"Signature: {report.get('signature')}")
    lines.append(f"App version: {report.get('version')}")
    lines.append(f"Filed: {report.get('generated_at')}")
    if kind in ("bug_report", "feature_request"):
        redactions = report.get("redactions") or []
        if redactions:
            summary = ", ".join(
                f"{item.get('type')} x{item.get('count')}"
                for item in redactions if isinstance(item, dict))
            if summary:
                lines.append(
                    "Redactions applied before filing: " + summary)
        heading = ("What happened (redacted):"
                   if kind == "bug_report"
                   else "The idea (redacted):")
        lines.append(heading)
        lines.append(str(report.get("words_redacted") or ""))
    if kind == "feedback":
        lines.append(
            "Turn hash (SHA-256; the words themselves are not "
            f"included): {report.get('turn_hash')}")
    return "\n".join(lines)


def pending_report_title(report: dict) -> str:
    """One list row for the Settings feedback card: what it is,
    its category or label, when it was filed, and whether it is
    still waiting for approval or ready to send. Never raises."""
    try:
        kind = report.get("kind")
        name = {
            "bug_report": "Problem report",
            "feature_request": "Feature request",
            "feedback": "Answer feedback",
            "crash": "Crash report",
        }.get(kind, "Report")
        detail = report.get("category") or report.get("label") or ""
        filed = str(report.get("generated_at") or "").replace("T", " ")
        state = ("approved, ready to send"
                 if report_is_approved(report) else "waiting")
        parts = [name]
        if detail:
            parts.append(str(detail))
        if filed:
            parts.append(filed)
        parts.append(state)
        return " - ".join(parts)
    except Exception:
        return "Report - waiting"


def _write_pending_reports(reports: list[dict],
                           path: str | Path | None) -> bool:
    try:
        target = Path(path) if path is not None \
            else _pending_reports_path()
        lines = [json.dumps(report, sort_keys=True)
                 for report in reports]
        _atomic_write(target, ("\n".join(lines) + "\n") if lines else "")
        return True
    except Exception:
        return False


def report_key(report: dict) -> str:
    return json.dumps(report, sort_keys=True)


def approve_pending_report(index: int, *,
                           path: str | Path | None = None,
                           expected_key: str | None = None) -> dict | None:
    """Approve the pending report at `index` (the pending_reports
    order the Settings card lists) after the user has previewed
    report_preview_text. A bug/feature report is rewritten in
    place with approved=True; an answer-feedback report has no
    approval field to store, so it is returned unchanged and the
    card holds the approval for the session. Approving sends
    nothing. Returns the approved report, or None on any failure.
    Never raises."""
    try:
        reports = pending_reports(path=path)
        if not isinstance(index, int) or not 0 <= index < len(reports):
            return None
        report = reports[index]
        if expected_key is not None \
                and report_key(report) != expected_key:
            return None
        if report.get("kind") in ("bug_report", "feature_request"):
            approved = approve_report(report)
            reports[index] = approved
            if not _write_pending_reports(reports, path):
                return None
            return approved
        return report
    except Exception:
        return None


def delete_pending_report(index: int, *,
                          path: str | Path | None = None,
                          expected_key: str | None = None) -> bool:
    """Remove the pending report at `index` from the local file,
    for example after the user has sent it or decided not to.
    Returns True only when the file was rewritten without it.
    Never raises."""
    try:
        reports = pending_reports(path=path)
        if not isinstance(index, int) or not 0 <= index < len(reports):
            return False
        if expected_key is not None \
                and report_key(reports[index]) != expected_key:
            return False
        del reports[index]
        return _write_pending_reports(reports, path)
    except Exception:
        return False


def export_report(report: dict, path: str | Path, *,
                  approved: bool = False) -> Path | None:
    """Write one approved report to `path` as exactly its preview
    text, for the user to attach or keep. An unapproved
    bug/feature report is refused: approval comes first, export
    second. Returns the path written, or None on refusal or
    failure. Never raises."""
    try:
        if report.get("kind") in ("bug_report", "feature_request"):
            if not report_is_approved(report):
                return None
        elif not approved:
            return None
        text = report_preview_text(report)
        target = Path(path)
        _atomic_write(target, text)
        return target
    except Exception:
        return None


def feedback_mailto(report: dict,
                    recipient: str | None = None, *,
                    approved: bool = False) -> dict | None:
    """The support email draft for one approved report:
    {"mailto", "subject", "body"} with the preview text as the
    body and SUPPORT_EMAIL as the recipient unless one is given.
    Building the draft sends nothing; the user still presses send
    in their mail app. An unapproved bug/feature report returns
    None. Never raises."""
    try:
        if report.get("kind") in ("bug_report", "feature_request"):
            if not report_is_approved(report):
                return None
        elif not approved:
            return None
        from urllib.parse import quote

        body = report_preview_text(report)
        title = _REPORT_TITLES[report.get("kind")]
        subject = f"{title} (v{report.get('version')})"
        to = str(recipient or SUPPORT_EMAIL).strip()
        mailto = (f"mailto:{to}?subject={quote(subject)}"
                  f"&body={quote(body)}")
        return {"mailto": mailto, "subject": subject, "body": body,
                "recipient": to}
    except Exception:
        return None


def _app_frame_location(tb: Any) -> str:
    """The first traceback frame inside the install tree, as
    "module:func:line" (the module dotted from the tree root) — or
    "" when no app frame exists (a crash raised entirely inside a
    library names the type only). The exception message is never
    read here. Never raises."""
    try:
        from .config import PROJECT_ROOT

        root = str(PROJECT_ROOT)
    except Exception:  # noqa: BLE001 — no root, no location
        return ""
    frame = tb
    while frame is not None:
        try:
            filename = str(frame.tb_frame.f_code.co_filename or "")
            if filename.startswith(root):
                rel = filename[len(root):].lstrip("/\\")
                if rel.endswith(".py"):
                    rel = rel[:-3]
                module = rel.replace("/", ".").replace("\\", ".")
                if module.endswith(".__init__"):
                    module = module[: -len(".__init__")]
                return (f"{module}:{frame.tb_frame.f_code.co_name}:"
                        f"{frame.tb_lineno}")
        except Exception:  # noqa: BLE001 — a bad frame is skipped
            pass
        frame = frame.tb_next
    return ""


def _crash_hook(exc_type: Any, exc_value: Any, tb: Any,
                *, path: str | Path | None = None) -> None:
    """The excepthook body: record the signature ONLY when the
    opt-in is on (read live at crash time — flipping it off
    mid-session stops recording at once). Never raises, never
    records the message, never records when the opt-in is off."""
    try:
        from .config import config

        if not bool(getattr(config, "feedback_reporting_enabled",
                            False)):
            return
        name = getattr(exc_type, "__name__", None) or str(exc_type)
        location = _app_frame_location(tb)
        if not location:
            # No app frame (a crash raised entirely inside a
            # library, or a harness raising outside the tree):
            # the signature still records, with the location
            # honestly marked unknown — dropping it would hide
            # an opted-in crash entirely, and "unknown" is the
            # truth here, not a guess at a location.
            location = "unknown:unknown:0"
        record_crash_signature(name, location, path=path)
    except Exception:  # noqa: BLE001 — the hook must never break
        pass


def install_crash_hook(*, path: str | Path | None = None):
    """Install the crash-signature excepthook (main.py calls this
    at boot). Returns the previous hook so a test can restore it.
    The hook itself is gated on the opt-in — installing it records
    nothing until the user turns reporting on in Settings."""
    previous = sys.excepthook

    def _hook(exc_type, exc_value, tb):
        _crash_hook(exc_type, exc_value, tb, path=path)

    sys.excepthook = _hook
    return previous
