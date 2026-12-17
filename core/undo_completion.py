"""Wave 7 Build 2 — UNDO completion (universal undo).

This COMPLETES the undo work, it does not replace it. The
shared undo store is still ``core/undo_store.py``'s ``UndoStore``,
reached through the shared gate ``core/resilience/resilience_gate.py``,
and the only producers before this build were
``core/undo_producers_p1.py``'s two: "setting changed" and
"file written". Nothing here creates a second undo store, a
second gate, or a second cannot-undo list — the disclosure
below EXTENDS the Wave 3 list, it does not fork it.

What this build adds, and nothing else:

  * Two new undoable change classes, each with a restorer
    that verifies by reading back, exactly as Perfection 1
    required for settings and files:
      - "sandbox file written" / "sandbox file deleted":
        a file inside a Wave 7 light sandbox, restored
        through ``FileSystemSandbox.resolve_inside`` — so a
        restore can never escape the sandbox, restore into
        core, or restore into the app data directory. The
        sandbox root must still exist at restore time; a
        vanished root is a failed restore, never a pretence.
      - "extension state changed": an extension harness
        transition (register / approve / enable / disable),
        restored by writing the recorded prior entry back
        into the harness's own store file and verifying by
        re-reading the state. The restorer refuses protected
        store paths (``assistant.db``, ``.env``) outright
        and never guesses a prior state — the prior entry
        is recorded at transition time, or the change is
        not recorded as undoable at all.
  * The upfront disclosure, extended: the Wave 3
    cannot-take-back list, plus two classes the app
    actually makes that cannot be taken back —
    "extension revoked" (terminal by harness design:
    re-approval and re-registration are refused) and
    "mission journal entry appended" (an audit record:
    removing it would falsify the audit trail). Both are
    recorded non-undoable explicitly, so ``undo_last``
    skips and lists them instead of pretending.
  * Production hooks, same pattern as the loop file-write
    hook: a change is recorded only when an undo store is
    configured in the session; when none is configured the
    change proceeds exactly as today, unrecorded, with no
    undo claim. Recording after a successful transition
    (extension, sandbox run) is deliberate: a failed
    transition must never leave an undo record for a
    change that did not happen. The strict settings/file
    producers keep their record-before pattern unchanged.

What is NOT undoable, and is never given a restorer:
  * Everything on the disclosure list (see
    :func:`cannot_undo_disclosure` — show it BEFORE a
    change, never after it).
  * A sandbox promotion performed outside the sandbox:
    promotion itself is request-only in the sandbox
    module, so there is no production promotion action
    for this build to undo; if a caller ever copies a
    file out, that copy is a real file write, undoable
    only if that write itself was recorded.
  * A change with no restorer, a vanished sandbox root,
    a corrupt harness store, or a tripped failsafe:
    ``undo_last`` reports the failure and preserves the
    record, never as undone.

Own code, stdlib only. No third-party dependency is
introduced by this file (see gui/assets/
UNDO_LICENCE_READ_W7.md).
"""

from __future__ import annotations

import copy
import json
import os
import tempfile
import uuid
from datetime import datetime, timezone
from .plain_errors import plain_error_text

# Change classes this build makes undoable. The two
# Perfection 1 classes keep their names exactly, so the
# existing producers and the Doctor button keep working.
SANDBOX_FILE_WRITTEN = "sandbox file written"
SANDBOX_FILE_DELETED = "sandbox file deleted"
EXTENSION_STATE = "extension state changed"
EXTENSION_REVOKED = "extension revoked"
JOURNAL_APPENDED = "mission journal entry appended"

COVERED_CLASSES = (
    "setting changed",
    "file written",
    SANDBOX_FILE_WRITTEN,
    SANDBOX_FILE_DELETED,
    EXTENSION_STATE,
)

_CANNOT_REASONS = {
    "message sent to another person":
        "already left the machine; it cannot be recalled",
    "payment or purchase completed":
        "completed with a third party; it cannot be recalled",
    "file deleted with no backup and no trash copy":
        "the prior content is gone; there is nothing to restore",
    "message or post published externally":
        "already public outside the app; it cannot be unpublished",
    "system change that already restarted the machine":
        "the machine state already changed; it cannot be rewound",
    # Phase 14f: a placed call cannot be un-placed.
    "call placed":
        "the other end already rang; a call cannot be un-placed",
    EXTENSION_REVOKED:
        "terminal by harness design: re-approval and "
        "re-registration of a revoked extension are refused",
    JOURNAL_APPENDED:
        "an audit record: removing it would falsify the audit trail",
}


def _gate():
    try:
        from .resilience import resilience_gate as gate  # Phase 3 R1: moved to core/resilience/
    except Exception:  # noqa: BLE001
        from core.resilience import resilience_gate as gate  # Phase 3 R1: moved to core/resilience/
    return gate


def _undo_w3():
    try:
        from . import undo_store as mod
    except Exception:  # noqa: BLE001
        from core import undo_store as mod
    return mod


def _new_change_id() -> str:
    return "undo-" + uuid.uuid4().hex[:12]


def cannot_undo_disclosure() -> dict:
    """The upfront cannot-take-back list — show BEFORE any
    change, never after it. The Wave 3 list, extended with
    the two classes this build adds. ``covered`` names the
    classes that CAN be taken back, with a verified restorer."""
    return {
        "cannot_undo": [
            {"class": name, "reason": _CANNOT_REASONS[name]}
            for name in list(_undo_w3().CANNOT_UNDO) + [
                EXTENSION_REVOKED, JOURNAL_APPENDED]
        ],
        "covered_undoable": [
            {"class": name,
             "note": "undoable with a verified restorer"}
            for name in COVERED_CLASSES
        ],
        "note": "Show this list before a change in one of these "
                "classes. A class on the cannot-undo list is "
                "never recorded as undoable, and undo skips "
                "and lists it instead of pretending.",
    }


def undo_status() -> dict:
    """Undo status: the store summary, the covered classes,
    and the cannot-undo list. Read-only — it changes nothing.
    When no undo store is configured, that is the honest
    answer, not a fabricated empty status. Phase 14f-2
    (C-14f-4): also renders the recent session actions — the
    audit log joined with the undo store (time, action,
    target, outcome, undoable) — so "what did you just do?"
    is answered from existing records, with no new ledger."""
    gate = _gate()
    if gate.shared_undo_store() is None:
        return {"ok": False,
                "reason": "no undo store configured in this session"}
    try:
        summary = gate.shared_undo_store().summary()
    except Exception as exc:  # noqa: BLE001
        return {"ok": False,
                "reason": "undo history is unreadable. "
                + plain_error_text(exc)}
    last_undoable = None
    for entry in reversed(summary):
        if entry.get("can_be_taken_back") and not entry.get("taken_back"):
            last_undoable = entry
            break
    return {
        "ok": True,
        "records": summary,
        "last_undoable": last_undoable,
        "covered_undoable": list(COVERED_CLASSES),
        "cannot_undo": cannot_undo_disclosure()["cannot_undo"],
        "recent_actions": _recent_actions(10),
    }


# ---------------------------------------------------------------------------
# Phase 14f-2 — last-action resolution (C-14f-3) and the audit render
# (C-14f-4). The funnel audit log (core/audit.py read_recent) IS
# the session action log: TaskLedger steps are per-goal and
# ad-hoc voice tool calls never land there, so the plan's "last
# action in the current session's TaskLedger steps" does not map
# — the audit log is the read that does. Undo tools themselves
# are skipped when resolving (an undo_status read is not an
# action, and the undo_last_change call being resolved is not
# audited until after its handler returns).
# ---------------------------------------------------------------------------

_UNDO_TOOLS = frozenset({
    "undo_status", "undo_cannot_list", "undo_last_change"})

# Tool -> (undo class, undoable, target builder, missing-record
# wording). Only tools whose undo story is built are listed:
# send_email (14f-1 hook), write_file (Perfection 1 producer),
# and the extension transitions (Wave 7 producer —
# record_extension_transition). Calendar/snooze/draft join when
# 14a/14d land their restorers; a tool with no entry has no undo
# support, and the resolution says exactly that instead of
# guessing.
_ACTION_CLASSES = {
    "send_email": (
        "message sent to another person",
        False,
        lambda args: (
            "to %s — '%s'" % (args.get("to", ""),
                              args.get("subject", ""))
            if args.get("subject")
            else "to %s" % args.get("to", "")),
        "didn't go through",
    ),
    "write_file": (
        "file written",
        True,
        lambda args: str(args.get("filepath", "")),
        "has no undo record",
    ),
    "extension_register": (
        "extension state changed",
        True,
        lambda args: str(args.get("name", "")),
        "has no undo record",
    ),
    "extension_approve": (
        "extension state changed",
        True,
        lambda args: str(args.get("name", "")),
        "has no undo record",
    ),
    "extension_enable": (
        "extension state changed",
        True,
        lambda args: str(args.get("name", "")),
        "has no undo record",
    ),
    "extension_disable": (
        "extension state changed",
        True,
        lambda args: str(args.get("name", "")),
        "has no undo record",
    ),
    "extension_revoke": (
        "extension revoked",
        False,
        lambda args: str(args.get("name", "")),
        "didn't go through",
    ),
}

# Undo class -> the plain words for "undo that" when it cannot
# be taken back, and the real alternative offered instead.
# Gmail has no unsend-by-API after delivery; a call cannot be
# un-placed.
_UNDO_VERB_PHRASES = {
    "message sent to another person": "unsend the email %s",
    "call placed": "un-place the call to %s",
}

_ALTERNATIVES = {
    "message sent to another person":
        "I can send a correction, shall I?",
    "call placed":
        "I can end the call if it is still active.",
}

_OUTCOME_WORDS = {
    "success": "completed",
    "refused": "refused",
    "not_confirmed": "refused",
    "timeout": "timed out",
    "handler_error": "failed",
    "error": "failed",
    "validation": "rejected",
    "unavailable": "unavailable",
    "budget": "held by the safety budget",
}


def _is_read_tool(name, args):
    try:
        from .funnel.tool_classification import classify_call
    except Exception:  # noqa: BLE001
        try:
            from core.funnel.tool_classification import classify_call
        except Exception:  # noqa: BLE001
            return False
    try:
        _needs, is_read = classify_call(name, args)
        return bool(is_read)
    except Exception:  # noqa: BLE001 — unclassifiable: an action
        return False


def _recent_audit_entries(limit=50):
    """The newest audit entries, scoped to THIS session: only
    entries at/after the undo store's configure time count.
    The chain is append-only across sessions, so without the
    boundary a stale entry from a previous run would pose as
    the last action. With no store configured there is no
    boundary, so there is no resolution either — the caller
    falls back to the gate."""
    gate = _gate()
    try:
        boundary = gate.undo_configured_at()
    except Exception:  # noqa: BLE001 — no boundary, no resolution
        boundary = None
    if boundary is None:
        return []
    try:
        from . import audit as _audit
    except Exception:  # noqa: BLE001
        try:
            from core import audit as _audit
        except Exception:  # noqa: BLE001
            return []
    try:
        entries = _audit.read_recent(limit) or []
    except Exception:  # noqa: BLE001 — no audit log, no actions
        return []
    out = []
    for entry in entries:
        try:
            ts = datetime.fromisoformat(str(entry.get("ts", "")))
            if ts.timestamp() < boundary:
                continue
        except Exception:  # noqa: BLE001 — unparseable ts: keep
            pass  # the entry; it cannot be proven stale
        out.append(entry)
    return out


def _action_target(tool, args):
    entry = _ACTION_CLASSES.get(tool)
    if entry is None:
        return ""
    try:
        return entry[2](args)
    except Exception:  # noqa: BLE001 — no target, not a failure
        return ""


def _match_record(records, undo_class, tool, args):
    """The most recent store record for this action, or None.
    Matched on class + target facts (to/subject for a send,
    path for a file write) — a different send's record must
    never stand in for this one. Falls back to the most
    recent record of the class only for tools with no target
    matcher."""
    candidates = [r for r in records if r.get("class") == undo_class]
    if not candidates:
        return None
    if tool == "send_email":
        for record in reversed(candidates):
            after = record.get("after") or {}
            if (after.get("to") == args.get("to")
                    and after.get("subject") == args.get("subject")):
                return record
        return None
    if tool == "write_file":
        for record in reversed(candidates):
            after = record.get("after") or {}
            if after.get("path") == args.get("filepath"):
                return record
        return None
    if tool in ("extension_register", "extension_approve",
                "extension_enable", "extension_disable"):
        for record in reversed(candidates):
            after = record.get("after") or {}
            if after.get("name") == args.get("name"):
                return record
        return None
    if tool == "extension_revoke":
        # The revoke record carries no after-state; its id is
        # "undo-<name>" (see _note_irreversible).
        for record in reversed(candidates):
            if record.get("id") == "undo-%s" % args.get("name"):
                return record
        return None
    return candidates[-1]


def _plain_action(summary):
    """One plain line for the action: "file write to X",
    "email sent to Y — 'subject'". The "(cannot be taken
    back)" suffix rides only when the non-undoable act
    actually completed (its store record exists) — a failed
    send was never sent, so it must not wear the suffix."""
    tool = summary["tool"]
    target = summary.get("target") or ""
    if tool == "send_email":
        plain = "email sent %s" % target if target else "email sent"
    elif tool == "write_file":
        plain = "file write to %s" % target if target else "file write"
    elif tool.startswith("extension_"):
        verb = tool[len("extension_"):]
        plain = ("extension %s for %s" % (verb, target)
                 if target else "extension %s" % verb)
    else:
        plain = tool + (" — %s" % target if target else "")
    if (summary.get("undoable") is False
            and summary.get("record_id") is not None):
        plain += " (cannot be taken back)"
    return plain


def last_action_summary():
    """The last effectful action in this session, resolved
    from the funnel audit log joined with the undo store —
    or None when nothing was done. The dict carries the
    tool, target, outcome, undo class, whether it can be
    taken back (True / False / None for "no undo support"),
    the reason, the real alternative if any, the matching
    store record id, and "plain" — the one-line wording for
    the undo confirmation dialog."""
    gate = _gate()
    store = gate.shared_undo_store()
    try:
        records = store.records() if store is not None else []
    except Exception:  # noqa: BLE001
        records = []
    for entry in _recent_audit_entries(50):
        tool = str(entry.get("tool", ""))
        if not tool or tool in _UNDO_TOOLS:
            continue
        args = entry.get("args") if isinstance(
            entry.get("args"), dict) else {}
        if _is_read_tool(tool, args):
            continue
        kind = str(entry.get("kind", ""))
        outcome = _OUTCOME_WORDS.get(kind, kind or "completed")
        mapped = _ACTION_CLASSES.get(tool)
        summary = {
            "tool": tool,
            "ts": str(entry.get("ts", "")),
            "target": _action_target(tool, args),
            "outcome": outcome,
            "kind": kind,
        }
        if mapped is None:
            summary.update({
                "class": None,
                "undoable": None,
                "reason": ("no undo support recorded for this "
                           "action — it was not recorded as "
                           "undoable"),
                "alternative": None,
                "record_id": None,
                "unrecorded": False,
            })
            summary["plain"] = _plain_action(summary)
            return summary
        undo_class, undoable, _target_fn, missing = mapped
        record = _match_record(records, undo_class, tool, args)
        summary.update({
            "class": undo_class,
            "undoable": undoable,
            "reason": (None if undoable else _CANNOT_REASONS.get(
                undo_class, "cannot be taken back")),
            "alternative": _ALTERNATIVES.get(undo_class),
            "record_id": record.get("id") if record else None,
            # An undoable action that completed with no store
            # record is the plan's case (c): the effect happened
            # without a producer. A non-undoable action with no
            # record is the opposite — it did not complete (a
            # failed send leaves no record by design, D-A38).
            "unrecorded": (
                kind == "success" and record is None and undoable),
            "missing_wording": missing,
        })
        summary["plain"] = _plain_action(summary)
        return summary
    return None


def _recent_actions(limit=10):
    """The last effectful session actions, rendered for "what
    did you just do?": time, action, target, outcome,
    undoable (yes / no + reason). A READ over the audit log
    joined with the undo store — no new ledger file. Reads
    are not actions here; undo tools are not actions
    either."""
    gate = _gate()
    store = gate.shared_undo_store()
    try:
        records = store.records() if store is not None else []
    except Exception:  # noqa: BLE001
        records = []
    out = []
    for entry in _recent_audit_entries(50):
        if len(out) >= limit:
            break
        tool = str(entry.get("tool", ""))
        if not tool or tool in _UNDO_TOOLS:
            continue
        args = entry.get("args") if isinstance(
            entry.get("args"), dict) else {}
        if _is_read_tool(tool, args):
            continue
        kind = str(entry.get("kind", ""))
        outcome = _OUTCOME_WORDS.get(kind, kind or "completed")
        mapped = _ACTION_CLASSES.get(tool)
        row = {
            "ts": str(entry.get("ts", "")),
            "action": tool,
            "target": _action_target(tool, args),
            "outcome": outcome,
        }
        if mapped is None:
            row.update({
                "undoable": None,
                "undo_reason": "no undo support recorded for this action",
                "record_id": None})
        else:
            undo_class, undoable, _t, _m = mapped
            record = _match_record(records, undo_class, tool, args)
            if not undoable:
                row.update({
                    "undoable": False,
                    "undo_reason": _CANNOT_REASONS.get(
                        undo_class, "cannot be taken back"),
                    "record_id": record.get("id") if record else None})
            elif record is None:
                row.update({
                    "undoable": False,
                    "undo_reason": ("no undo record for this action — "
                                    "the effect happened without a "
                                    "producer"),
                    "record_id": None})
            else:
                taken = any(h.get("action") == "undone"
                            for h in record.get("history", []))
                row.update({
                    "undoable": not taken,
                    "undo_reason": "already taken back" if taken else "",
                    "record_id": record.get("id")})
        out.append(row)
    return out


# ---------------------------------------------------------------------------
# Restorers (registered in the shared gate, one per new class)
# ---------------------------------------------------------------------------


def _unavailable(reason: str):
    try:
        from .undo_store import UndoUnavailable
    except Exception:  # noqa: BLE001
        from core.undo_store import UndoUnavailable
    return UndoUnavailable(reason)


def _restore_sandbox(before) -> bool:
    """Restore a sandbox file, verified by reading back.

    ``before`` carries the sandbox root, the relative path,
    and either the prior content or the missing marker.
    Resolution goes through FileSystemSandbox, so a restore
    can never escape the sandbox or land in core/data.
    """
    try:
        if not isinstance(before, dict):
            return False
        root = before.get("sandbox_root")
        rel = before.get("rel")
        if not root or not rel:
            return False
        try:
            from . import sandbox_filesystem as sandbox_mod
        except Exception:  # noqa: BLE001
            from core import sandbox_filesystem as sandbox_mod
        sandbox = sandbox_mod.FileSystemSandbox(root)
        if "expected_content" in before or \
                before.get("expected_missing"):
            current = sandbox.read(rel)
            if before.get("expected_missing"):
                if current["ok"]:
                    raise _unavailable(
                        "that sandbox file was recreated since "
                        "the change was recorded, so undoing "
                        "would overwrite the newer file")
            elif not current["ok"] or \
                    current.get("content") != \
                    before["expected_content"]:
                raise _unavailable(
                    "that sandbox file was changed again since "
                    "the change was recorded, so undoing would "
                    "overwrite the newer content")
        if before.get("missing"):
            result = sandbox.delete(rel)
            # Deleting a file that is already absent is the
            # restored state, not a failure: verify absence.
            if not result["ok"] and "no such file" not in result["reason"]:
                return False
            return sandbox.read(rel)["ok"] is False
        content = before.get("content")
        if not isinstance(content, str):
            return False
        if not sandbox.write(rel, content)["ok"]:
            return False
        read = sandbox.read(rel)
        return read["ok"] and read.get("content") == content
    except ValueError:
        raise
    except Exception:  # noqa: BLE001 — a restorer failure is a failure
        return False


_PROTECTED_STORE_NAMES = frozenset({"assistant.db", ".env"})


def _extension_undo_guard(before, current_entry) -> None:
    """Refuse an extension undo whose target moved on.

    Round 10: the gate's undo skips newer non-undoable records,
    so without this guard undoing an old enable after a revoke
    would write the prior entry back over the revoked one and
    resurrect a terminally revoked extension. A current state
    that no longer matches the recorded after-state is refused
    the same way: undo never overwrites a newer transition."""
    prior = before.get("prior_entry")
    prior_state = prior.get("state") if isinstance(prior, dict) \
        else None
    current_state = current_entry.get("state") \
        if isinstance(current_entry, dict) else None
    if current_state == "revoked" and prior_state != "revoked":
        raise _unavailable(
            "that extension has since been revoked, and a "
            "revocation cannot be taken back")
    expected = before.get("expected_state")
    if expected is not None and current_state != expected:
        raise _unavailable(
            "that extension changed again since the recorded "
            "change, so undoing would overwrite the newer state")


def _restore_extension(before) -> bool:
    """Restore an extension harness entry, verified by re-read.

    ``before`` carries the harness store path, the extension
    name, and the prior entry (or the missing marker when
    the extension did not exist). The prior entry is written
    back atomically, with an undo event appended to its log,
    and the state is verified by re-reading the store.

    One production trap, handled here and not left to the
    caller: the tools and the Doctor card share ONE harness
    instance holding entries in memory. Editing the store
    file alone would leave that instance stale, and its
    next save would overwrite the undo. So when the shared
    harness instance exists and its store path matches,
    the restorer mutates that instance and saves through
    it; the direct file edit is only the fallback for a
    harness that was never shared (tests, one-off loads).
    """
    try:
        if not isinstance(before, dict):
            return False
        store_path = before.get("store_path")
        name = before.get("name")
        if not store_path or not name:
            return False
        if os.path.basename(str(store_path)) in _PROTECTED_STORE_NAMES:
            return False
        shared = None
        try:
            from . import integration_harness_tools as _w6
        except Exception:  # noqa: BLE001
            try:
                from core import integration_harness_tools as _w6
            except Exception:  # noqa: BLE001
                _w6 = None
        if _w6 is not None:
            candidate = getattr(_w6, "_shared_harness", None)
            if candidate is not None and \
                    getattr(_w6, "_shared_harness_path", None) == str(store_path):
                shared = candidate
        if shared is not None:
            _extension_undo_guard(
                before, shared.entries.get(name))
            if before.get("missing"):
                previous = shared.entries.pop(name, None)
                ok, _err = shared._save()
                if not ok:
                    if previous is not None:
                        shared.entries[name] = previous
                    return False
                return shared.status(name) is None
            prior = before.get("prior_entry")
            if not isinstance(prior, dict) or "state" not in prior:
                return False
            entry = copy.deepcopy(prior)
            log = entry.setdefault("log", [])
            if not isinstance(log, list):
                entry["log"] = log = []
            log.append({"at": datetime.now(timezone.utc).isoformat(),
                        "event": "undo-restored",
                        "reason": "undo restored the prior entry"})
            previous = shared.entries.get(name)
            shared.entries[name] = entry
            ok, _err = shared._save()
            if not ok:
                if previous is None:
                    shared.entries.pop(name, None)
                else:
                    shared.entries[name] = previous
                return False
            status = shared.status(name)
            return isinstance(status, dict) and \
                status.get("state") == prior["state"]
        with open(store_path, encoding="utf-8") as handle:
            data = json.load(handle)
        if not isinstance(data, dict) or not isinstance(
                data.get("entries"), dict):
            return False
        entries = data["entries"]
        _extension_undo_guard(before, entries.get(name))
        if before.get("missing"):
            entries.pop(name, None)
            expected_state = None
        else:
            prior = before.get("prior_entry")
            if not isinstance(prior, dict) or "state" not in prior:
                return False
            entry = copy.deepcopy(prior)
            log = entry.setdefault("log", [])
            if not isinstance(log, list):
                entry["log"] = log = []
            log.append({"at": datetime.now(timezone.utc).isoformat(),
                        "event": "undo-restored",
                        "reason": "undo restored the prior entry"})
            entries[name] = entry
            expected_state = prior["state"]
        directory = os.path.dirname(os.path.abspath(store_path))
        fd, tmp = tempfile.mkstemp(dir=directory, prefix=".ext_undo_")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle, indent=2, sort_keys=True)
            os.replace(tmp, store_path)
        except Exception:  # noqa: BLE001
            try:
                os.unlink(tmp)
            except OSError:
                pass
            return False
        with open(store_path, encoding="utf-8") as handle:
            check = json.load(handle)
        actual = check.get("entries", {}).get(name)
        if expected_state is None:
            return actual is None
        return isinstance(actual, dict) and actual.get("state") == expected_state
    except ValueError:
        raise
    except Exception:  # noqa: BLE001 — a restorer failure is a failure
        return False


def ensure_undo_completion_registered() -> dict:
    """Register every undo restorer in the shared gate
    (idempotent): the two Perfection 1 producers, plus the
    sandbox and extension restorers from this build."""
    try:
        from . import undo_producers_p1 as prod
    except Exception:  # noqa: BLE001
        from core import undo_producers_p1 as prod
    prod.ensure_producers_registered()
    gate = _gate()
    gate.register_undo_restorer(SANDBOX_FILE_WRITTEN, _restore_sandbox)
    gate.register_undo_restorer(SANDBOX_FILE_DELETED, _restore_sandbox)
    gate.register_undo_restorer(EXTENSION_STATE, _restore_extension)
    return {"ok": True,
            "classes": list(COVERED_CLASSES)}


def reset_undo_completion_for_tests() -> None:
    """No module-level state of its own to clear (the gate
    and the producers own theirs); kept for symmetry with
    the producers' test reset."""
    return None


# ---------------------------------------------------------------------------
# Producers — sandbox files
# ---------------------------------------------------------------------------


def snapshot_sandbox_priors(sandbox, actions) -> dict:
    """Snapshot prior content for write/delete actions, BEFORE
    a sandbox run. A prior is {"content": ...} or
    {"missing": True} — never a guess. Refused/malformed
    actions get no snapshot and are never recorded."""
    priors = {}
    if not isinstance(actions, list):
        return priors
    for action in actions:
        if not isinstance(action, dict):
            continue
        if action.get("kind") not in ("write", "delete"):
            continue
        rel = action.get("path")
        if not isinstance(rel, str) or rel in priors:
            continue
        try:
            resolved = sandbox.resolve_inside(rel)
        except Exception:  # noqa: BLE001
            continue
        if not resolved.get("ok"):
            continue
        target = resolved["path"]
        try:
            read = sandbox.read(rel)
        except Exception:  # noqa: BLE001
            continue
        if read["ok"]:
            priors[rel] = {"content": read["content"]}
        elif not os.path.lexists(target):
            priors[rel] = {"missing": True}
    return priors


def record_sandbox_run(sandbox_root, report, priors) -> dict:
    """Record the ALLOWED write/delete actions of a completed
    sandbox run, one undo record each, with the snapshot
    priors. Refused actions are never recorded. When no undo
    store is configured, nothing is recorded and the run
    stands exactly as it ran — no undo claim is made."""
    gate = _gate()
    if gate.shared_undo_store() is None:
        return {"ok": False, "recorded": 0,
                "reason": "no undo store configured in this session"}
    if not isinstance(report, dict):
        return {"ok": False, "recorded": 0, "reason": "no run report"}
    recorded = 0
    sandbox = None
    try:
        from . import sandbox_filesystem as sandbox_mod
    except Exception:  # noqa: BLE001
        try:
            from core import sandbox_filesystem as sandbox_mod
        except Exception:  # noqa: BLE001
            sandbox_mod = None
    if sandbox_mod is not None:
        try:
            sandbox = sandbox_mod.FileSystemSandbox(sandbox_root)
        except Exception:  # noqa: BLE001 — guard simply absent
            sandbox = None
    final_kinds = {}
    for allowed in report.get("allowed", []):
        if isinstance(allowed, dict) \
                and allowed.get("kind") in ("write", "delete"):
            final_kinds[allowed.get("path")] = allowed.get("kind")
    for rel, kind in final_kinds.items():
        if rel not in priors:
            continue
        prior = priors[rel]
        before = {"sandbox_root": str(sandbox_root), "rel": rel}
        before.update(prior)
        if sandbox is not None:
            current = sandbox.read(rel)
            if current["ok"]:
                before["expected_content"] = current["content"]
            else:
                before["expected_missing"] = True
        change_class = (SANDBOX_FILE_WRITTEN if kind == "write"
                        else SANDBOX_FILE_DELETED)
        after = {"sandbox_root": str(sandbox_root), "rel": rel}
        result = gate.record_undo_change(
            _new_change_id(), change_class=change_class,
            before=before, after=after)
        if result.get("ok"):
            recorded += 1
    return {"ok": True, "recorded": recorded}


def write_sandbox_file_with_undo(sandbox, rel, content,
                                 change_id=None) -> dict:
    """Strict sandbox-write producer: snapshot, record, then
    write. When no undo store is configured, nothing is
    written — a write advertised as undoable must actually
    be undoable."""
    gate = _gate()
    if gate.shared_undo_store() is None:
        return {"ok": False,
                "reason": "no undo store configured in this session"}
    priors = snapshot_sandbox_priors(
        sandbox, [{"kind": "write", "path": rel}])
    before = {"sandbox_root": str(sandbox.root), "rel": rel,
              "expected_content": content}
    before.update(priors.get(rel, {"missing": True}))
    result = gate.record_undo_change(
        change_id or _new_change_id(), change_class=SANDBOX_FILE_WRITTEN,
        before=before,
        after={"sandbox_root": str(sandbox.root), "rel": rel})
    if not result.get("ok"):
        return {"ok": False, "reason": result.get("reason", "record failed")}
    written = sandbox.write(rel, content)
    if not written["ok"]:
        try:
            gate.shared_undo_store().void(
                result["record"]["id"],
                "the sandbox change itself failed, "
                "so there is nothing to undo")
        except Exception:  # noqa: BLE001
            pass
        return {"ok": False, "reason": written["reason"],
                "change_id": result["record"]["id"]}
    return {"ok": True, "change_id": result["record"]["id"],
            "before": before}


def delete_sandbox_file_with_undo(sandbox, rel,
                                  change_id=None) -> dict:
    """Strict sandbox-delete producer: the prior content is
    the restoration, so a file that does not exist is
    refused, never recorded as a deletion of nothing."""
    gate = _gate()
    if gate.shared_undo_store() is None:
        return {"ok": False,
                "reason": "no undo store configured in this session"}
    priors = snapshot_sandbox_priors(
        sandbox, [{"kind": "delete", "path": rel}])
    prior = priors.get(rel)
    if prior is None or prior.get("missing"):
        return {"ok": False,
                "reason": f"no such file in sandbox: {rel}"}
    before = {"sandbox_root": str(sandbox.root), "rel": rel,
              "expected_missing": True}
    before.update(prior)
    result = gate.record_undo_change(
        change_id or _new_change_id(), change_class=SANDBOX_FILE_DELETED,
        before=before,
        after={"sandbox_root": str(sandbox.root), "rel": rel})
    if not result.get("ok"):
        return {"ok": False, "reason": result.get("reason", "record failed")}
    deleted = sandbox.delete(rel)
    if not deleted["ok"]:
        try:
            gate.shared_undo_store().void(
                result["record"]["id"],
                "the sandbox change itself failed, "
                "so there is nothing to undo")
        except Exception:  # noqa: BLE001
            pass
        return {"ok": False, "reason": deleted["reason"],
                "change_id": result["record"]["id"]}
    return {"ok": True, "change_id": result["record"]["id"],
            "before": before}


# ---------------------------------------------------------------------------
# Producers — extension transitions, and irreversible records
# ---------------------------------------------------------------------------


def record_extension_transition(store_path, name, prior_entry,
                                after_state, *, change_id=None) -> dict:
    """Record an extension transition AFTER it succeeds, with
    the prior entry captured before it. ``prior_entry`` is
    the full harness entry dict, or None when the extension
    did not exist. A failed transition must never be recorded
    — the caller records only on success, so this function
    refuses a non-dict prior that is not None, and refuses
    when no undo store is configured (the transition stands,
    unrecorded, exactly as today)."""
    gate = _gate()
    if gate.shared_undo_store() is None:
        return {"ok": False,
                "reason": "no undo store configured in this session"}
    if prior_entry is not None and not isinstance(prior_entry, dict):
        return {"ok": False, "reason": "prior entry must be a dict or None"}
    before = {"store_path": str(store_path), "name": name,
              "expected_state": after_state}
    if prior_entry is None:
        before["missing"] = True
    else:
        before["prior_entry"] = copy.deepcopy(prior_entry)
    result = gate.record_undo_change(
        change_id or _new_change_id(), change_class=EXTENSION_STATE,
        before=before,
        after={"store_path": str(store_path), "name": name,
               "state": after_state})
    if not result.get("ok"):
        return {"ok": False, "reason": result.get("reason", "record failed")}
    return {"ok": True, "change_id": result["record"]["id"],
            "before": before}


def note_irreversible_change(change_id, *, change_class, after=None) -> dict:
    """Record a change as explicitly non-undoable, so undo
    skips and lists it. Used for "extension revoked" and
    "mission journal entry appended": neither is on the
    Wave 3 forced list, so the explicit flag is what keeps
    them honest. No restorer is ever registered for them.
    ``after`` (Phase 14f) carries target-only facts for the
    record — recipient + subject for a sent message, name +
    number for a placed call — NEVER message text."""
    gate = _gate()
    if gate.shared_undo_store() is None:
        return {"ok": False,
                "reason": "no undo store configured in this session"}
    store = gate.shared_undo_store()
    try:
        entry = store.record(str(change_id), change_class=change_class,
                             before=None, after=after, undoable=False)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "reason": plain_error_text(exc),
                "undoable": False}
    return {"ok": True, "record": entry, "undoable": False}


def undo_last_change() -> dict:
    """Undo the last ACTION (Phase 14f-2, C-14f-3) — not just
    the last undoable record. The resolution, in order:

    * no session action at all: fall back to the store's last
      undoable record (e.g. a change recorded outside the
      funnel, such as a GUI setting change); when the store is
      empty too, say so — never a fabricated "nothing to undo".
    * the last action did not complete (refused / failed /
      timed out): nothing to undo, and the words name what
      actually happened to it.
    * the last action is undoable but has no store record:
      the plan's case (c) — the effect happened without a
      producer. That is a bug report, not an answer.
    * the last action cannot be taken back: say plainly what
      it was, why, and the real alternative — and do NOT fall
      through and undo an older record in its place (the
      pre-14f-2 gate behaviour undid whatever was older,
      which is not what "undo that" means).
    * the last action has no undo support recorded: say so.
    * the last action is undoable: the gate's target must BE
      that action's record — undoing a different (newer,
      non-funnel) record would undo something the user did
      not ask about, so a mismatch refuses instead.

    Callers that are not already confirm-gated must not call
    this directly. The Doctor page's Undo button calls the
    gate directly and keeps its own "last change that CAN be
    taken back" wording — it is unaffected by this."""
    gate = _gate()
    last = last_action_summary()
    if last is None:
        if gate.shared_undo_store() is None:
            return {"undone": False,
                    "reason": "no undo store configured in this session"}
        try:
            summary = gate.shared_undo_store().summary()
        except Exception as exc:  # noqa: BLE001
            return {"undone": False,
                    "reason": "undo history is unreadable. "
                + plain_error_text(exc)}
        if not any(e.get("can_be_taken_back")
                   and not e.get("taken_back") for e in summary):
            return {"undone": False,
                    "reason": ("no recorded action — nothing has been "
                               "done in this session that I can undo")}
        result = gate.undo_last(approved=True)
        result["last_action"] = None
        return result
    if last["outcome"] != "completed":
        if last["kind"] in ("refused", "not_confirmed"):
            why = "it was not confirmed"
        elif last["kind"] == "timeout":
            why = "it timed out, so its outcome is unknown"
        else:
            why = "it failed"
        return {"undone": False, "last_action": last,
                "reason": ("That %s %s — there is nothing to undo."
                           % (_plain_action(last), why))}
    if last.get("unrecorded"):
        return {"undone": False, "last_action": last,
                "unrecorded_effect": True,
                "reason": ("That %s has no undo record — the effect "
                           "happened without a producer. This is a "
                           "bug in the undo wiring, not something "
                           "you did wrong; the action itself stands."
                           % _plain_action(last))}
    if last.get("undoable") is False:
        if last.get("record_id") is None:
            # No store record for a completed non-undoable action:
            # it did not complete after all (a failed send leaves
            # no record by design, D-A38).
            return {"undone": False, "last_action": last,
                    "reason": ("That %s %s — there is nothing to "
                               "undo." % (_plain_action(last),
                                         last.get("missing_wording",
                                                  "didn't go through")))}
        phrase = _UNDO_VERB_PHRASES.get(last.get("class") or "")
        if phrase:
            verb = phrase % (last.get("target") or "")
        else:
            verb = "take back that change"
        reason = ("I can't %s — %s. %s"
                  % (verb,
                     last.get("reason") or "it cannot be taken back",
                     last.get("alternative") or ""))
        return {"undone": False, "last_action": last,
                "reason": reason.strip(),
                "alternative": last.get("alternative")}
    if last.get("undoable") is None:
        return {"undone": False, "last_action": last,
                "reason": ("That %s has no undo support recorded — "
                           "it was not recorded as undoable, so "
                           "there is nothing to take back."
                           % _plain_action(last))}
    store = gate.shared_undo_store()
    if store is None:
        return {"undone": False, "last_action": last,
                "reason": "no undo store configured in this session"}
    target = None
    try:
        store_summary = store.summary()
    except Exception as exc:  # noqa: BLE001
        return {"undone": False, "last_action": last,
                "reason": "undo history is unreadable. "
                + plain_error_text(exc)}
    for entry in reversed(store_summary):
        if entry.get("can_be_taken_back") and not entry.get("taken_back"):
            target = entry
            break
    if target is None or target.get("id") != last.get("record_id"):
        return {"undone": False, "last_action": last,
                "reason": ("The last undoable record is a different "
                           "change than the last action — refusing "
                           "rather than undoing the wrong thing.")}
    result = gate.undo_last(approved=True)
    result["last_action"] = last
    return result
