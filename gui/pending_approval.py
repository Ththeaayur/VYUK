"""GUI presentation for coordinator pending approvals (§7 consumers batch 7).

Batch 6 gave the coordinator a re-issue-after-approval protocol
(``pending_approval`` / ``resolve_pending``) but no GUI code read it,
so a paused task's approval request was invisible. This module is
that GUI layer, and it reuses the EXISTING confirmation popup
(``gui/window_services.ServicesMixin._build_confirm_dialog`` —
headline, about line, collapsed Details, "Don't allow" /
"Allow once", safe button default + initial focus so Enter
denies) instead of inventing a second dialog. No new dialog
contract, no new wording family, no Home change.

Boundaries, stated plainly:

* The dialog is the presentation; ``resolve_pending`` is the
  decision. Showing the dialog approves nothing — only the
  explicit Allow click resolves, and only through the
  coordinator's ``resolve_pending``.
* Silence is denial — and a record: the dialog carries a
  risk-scaled timer (low-risk asks 180 s, everything else
  the gate's 60 s) with a visible countdown and the
  consequence of expiry shown from the first paint. On
  expiry the approval is denied AND recorded in the Missed
  list (gui/pending_approval.record_missed_approval), so
  it stays findable and re-askable — never silently
  denied-and-forgotten. A high-risk Allow gets a second
  confirmation before it counts. HudDialog itself has no
  countdown of its own (see gui/design_system/DECISIONS.md
  — the 60 s default-deny lives in confirm_gate + the
  handler thread wait, not in the dialog); the P8 countdown
  is attached by the presenter via HudDialog.
  attach_countdown, owned by the presenter, not the dialog.
* Voice never resolves: no voice path into
  ``resolve_pending`` exists anywhere in this module, and the
  suite pins that the voice hook (window_services'
  ``_maybe_confirm_reply``) only ever resolves confirm-gate
  requests. A spoken "yes" is not an approval (C-14).
* The §7 tools are confirm-gate tools, hence never
  allowlistable, so the "Always allow this kind" third button
  never appears on a pending-approval dialog.
* Cancel is not deny: the Review flow offers a "Cancel task"
  button beside the dialog's own buttons (presenter chrome
  on the built dialog — the shared S-1 builder is untouched,
  so every other confirm dialog is byte-identical). Deny
  refuses this step and the task stays alive (it fails the
  step honestly, or skips on on_fail=skip); Cancel ends the
  whole task through coordinator.cancel_task, clears the
  pending record, and writes the ledger state "cancelled"
  with no refused outcome appended — the Activity record
  then renders the cancelled state (Partial with at least
  one successful step, Failed otherwise, per
  gui/task_state's standing contract), never "Needs
  approval" again, and the task drops out of future Review
  queues (list_interrupted covers running/paused/verifying
  only). A stale offer cancels nothing: if the live task no
  longer carries the pending record, or the ledger record
  moved on, the cancel path returns None and the task is
  left exactly as it is — a cancel must never land on a
  task the user already approved elsewhere.
* Voice never cancels: no voice path into cancel_task for a
  pending record exists anywhere in this module, and the
  suite pins that the voice hook (window_services'
  _maybe_confirm_reply) only ever resolves confirm-gate
  requests and never routes into the coordinator pending
  path. The one pre-existing voice-adjacent cancel caller,
  core/brain/voice_goal.cancel_voice_goal, cancels the
  voice goal's OWN task on interruption — it never answers
  or dismisses a Review offer and never resolves an
  approval, so it is out of this path, not a second
  spelling of it.
* Dialog first, resolve second: the Review flow presents the
  dialog from the ledger summary (GUI thread), then resolves
  on a worker thread. The worker may run task steps and the
  funnel gate may pop again on re-issue (two-layer protocol,
  standing rule: every execute call gates independently) —
  the GUI thread is free throughout, so no deadlock.
"""

from __future__ import annotations


def pending_approval_summary(pending):
    """Map a coordinator pending record to (tool_name, args_summary).

    Pure, stdlib-only: the tool id, the step label, the engine
    sentence verbatim, and the confirm-flag name. Nothing else
    is invented — no risk/data-scope prose is synthesized here;
    the dialog's own headline/about/note chrome frames it, and
    the Details section carries this summary verbatim (the
    S-1 builder shows "Action: {friendly} ({tool})" + summary).
    Missing fields degrade to the tool id / empty lines, never
    to a fabricated label.
    """
    pending = pending if isinstance(pending, dict) else {}
    _hidden = dict.fromkeys(
        [0x00AD, 0x061C, 0x180E, 0x200B, 0x200E, 0x200F, 0x202A,
         0x202B, 0x202C, 0x202D, 0x202E, 0x2060, 0x2066, 0x2067,
         0x2068, 0x2069, 0xFEFF] + list(range(0x7F, 0xA0)))
    def _text(value):
        return str(value or "").translate(_hidden)
    tool = _text(pending.get("tool"))
    label = _text(pending.get("label")) or tool
    sentence = _text(pending.get("sentence"))
    confirm_arg = _text(pending.get("confirm_arg"))
    lines = [f"Step: {label}"]
    if sentence:
        lines.append(sentence)
    if confirm_arg:
        lines.append(f"Confirm flag: {confirm_arg}")
    return tool, "\n".join(lines)


def interrupted_pending_approvals(summaries):
    """Pending-approval offers inside ``list_interrupted`` output.

    Pure, stdlib-only. Returns [(task_id, pending-copy)] for
    every summary whose ``pending_approval`` is a dict carrying
    a tool. Summaries without one, malformed entries, and
    entries without a task id are dropped, never offered.
    """
    out = []
    for summary in summaries or []:
        if not isinstance(summary, dict):
            continue
        pending = summary.get("pending_approval")
        if not isinstance(pending, dict) or not pending.get("tool"):
            continue
        task_id = summary.get("task_id")
        if not task_id:
            continue
        out.append((str(task_id), dict(pending)))
    return out


def pending_approvals_count(ledger=None):
    """The ONE pending-approvals count (UI Phase 2, D-P2-02).

    The Activity badge, the Activity page's "Review pending
    approvals (N)" button, the Home headline's "N approvals
    waiting", and the Review queue itself all read this
    function — never their own count — so the badge, the page,
    and the queue can never disagree again.

    The count is the Review queue's length:
    ``interrupted_pending_approvals(list_interrupted())`` —
    interrupted (running / paused / verifying), non-goal
    records whose pending_approval is a dict carrying a tool.
    Before Phase 2 the three surfaces each counted
    differently: the page counted paused live records from
    all_records() (which INCLUDED paused goal records and
    EXCLUDED verifying records), the Home headline counted
    every record with any truthy pending_approval (goals,
    stale dicts without a tool, terminal records included),
    and only the Review queue used this formula. A verifying
    record with a pending approval counted in the queue but
    showed no card anywhere — the badge and the page
    disagreed in both directions. Never raises: a broken
    ledger reads as zero (the badge hides; the page shows
    its own unavailable row) — a count must never break a
    page.
    """
    try:
        from voice_assistant.core.gui_facade import TaskLedger

        if ledger is None:
            ledger = TaskLedger()
        return len(interrupted_pending_approvals(
            ledger.list_interrupted()))
    except Exception:  # noqa: BLE001 — a count never breaks a page.
        return 0


def approval_risk(pending):
    """The risk tier of a pending approval (P8, D-TIMEOUT).

    Pure, stdlib-only. "high" for irreversible actions —
    deleting, sending, spending, publishing, sharing — read
    from the tool / label / sentence / confirm flag;
    "low" for read-only asks (read, list, view, search,
    preview); everything else is "medium". The tier drives
    the timeout length and the second confirmation, never
    the outcome: no tier is ever silently denied faster.
    """
    import re

    pending = pending if isinstance(pending, dict) else {}
    text = " ".join(str(pending.get(key) or "") for key in
                    ("tool", "label", "sentence", "confirm_arg")).lower()
    # Split on anything that is not a letter first: tool ids
    # use underscores ("delete_file", "send_email"), and a
    # word-boundary regex never matches inside them.
    text = re.sub(r"[^a-z]+", " ", text)
    if re.search(
            r"\b(delete|remove|erase|wipe|uninstall|format|send|"
            r"purchase|buy|spend|pay|transfer|publish|share|"
            r"upload|grant)\b", text):
        return "high"
    if re.search(
            r"\b(read|list|view|open|search|show|fetch|check|"
            r"preview|look)\b", text):
        return "low"
    return "medium"


def approval_timeout_s(pending):
    """The risk-scaled timeout for a pending approval (P8).

    Low-risk confirmations get longer (180 s); every other
    tier keeps the gate's 60 s default — a high-risk action
    never gets a *shorter* silent window, it gets the same
    60 s countdown plus a second confirmation on Allow
    (see present_pending_dialog). ``timeout_s`` passed
    explicitly by a caller still wins; this is the default.
    """
    try:
        from voice_assistant.core.gui_facade import confirm_gate
        default = float(confirm_gate.DEFAULT_TIMEOUT_S)
    except Exception:  # noqa: BLE001 — one timeout source
        default = 60.0
    if approval_risk(pending) == "low":
        return 180.0
    return default


def approval_timeout_consequence(pending, timeout_s):
    """The plain-language consequence of an approval expiring.

    Shown on the countdown from the first paint, so expiry
    is never a surprise: a denial is recorded in the Missed
    list (findable, re-askable), never silently forgotten.
    """
    seconds = int(float(timeout_s))
    risk = approval_risk(pending)
    if risk == "high":
        return (
            f"If you don't answer in {seconds}s, nothing happens "
            "— this is denied and listed under Missed approvals, "
            "and allowing it asks you twice.")
    return (
        f"If you don't answer in {seconds}s, this is denied and "
        "listed under Missed approvals so you can ask again.")


# -- Missed approvals (P8, §7 A13 / D-TIMEOUT) -----------------------
#
# An approval that times out is denied AND recorded: the
# record is the proof nothing was silently denied-and-
# forgotten. The store is one small JSON file under the
# app data dir (the ledger stays the task truth — a Missed
# entry is a pointer at a still-paused task, and the Review
# queue still offers it from list_interrupted). Every
# function is best-effort and never raises: a broken store
# reads as empty, and a failed write keeps the in-memory
# entry for the life of the process only. Entries are
# keyed by task id (one per task — a re-timeout replaces
# the older entry for the same task).

_MISSED_FILENAME = "missed_approvals.json"


def _missed_store_path(data_dir=None):
    """The Missed store path, or None when it cannot be found."""
    from pathlib import Path

    if data_dir is not None:
        try:
            return Path(str(data_dir)) / _MISSED_FILENAME
        except Exception:  # noqa: BLE001 — no store then
            return None
    try:
        from voice_assistant.core.gui_facade import (
            config_module as _cfg_mod)
        return Path(str(_cfg_mod.DATA_DIR)) / _MISSED_FILENAME
    except Exception:  # noqa: BLE001 — no store then
        return None


def _missed_read(data_dir=None):
    """The stored Missed entries (a list), or [] when unreadable."""
    import json

    path = _missed_store_path(data_dir=data_dir)
    if path is None:
        return []
    try:
        if not path.exists():
            return []
        with open(path, "rb") as handle:
            blob = handle.read(1024 * 1024 + 1)
        if len(blob) > 1024 * 1024:
            return []
        entries = json.loads(blob.decode("utf-8"))
    except Exception:
        return []
    if not isinstance(entries, list):
        return []
    out = []
    for entry in entries[:200]:
        if not isinstance(entry, dict):
            continue
        clean = {}
        for key, value in entry.items():
            if isinstance(key, str) and len(key) <= 64:
                if isinstance(value, str):
                    clean[key] = value[:1000]
                elif isinstance(value, (int, float, bool)) or value is None:
                    clean[key] = value
        out.append(clean)
    return out


def _missed_write(entries, data_dir=None):
    """Persist the Missed entries; False when unwritable."""
    import json

    path = _missed_store_path(data_dir=data_dir)
    if path is None:
        return False
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            try:
                with open(path, "rb") as handle:
                    blob = handle.read(1024 * 1024 + 1)
                usable = len(blob) <= 1024 * 1024 and isinstance(
                    json.loads(blob.decode("utf-8")), list)
            except Exception:
                usable = False
            if not usable:
                import datetime as _dt
                import os as _os
                stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
                target = path.with_name(f"{path.name}.corrupt-{stamp}")
                n = 2
                while target.exists():
                    target = path.with_name(
                        f"{path.name}.corrupt-{stamp}-{n}")
                    n += 1
                _os.replace(path, target)
        from voice_assistant.core.gui_facade import store_base

        store_base.atomic_write(
            path, json.dumps(entries[-200:], indent=2))
        return True
    except Exception:  # noqa: BLE001 — a failed write keeps the
        return False  # entry in memory for this process only.


def record_missed_approval(task_id, pending, *, kind="approval",
                           outcome="timeout", timeout_s=None,
                           data_dir=None):
    """Record an expired approval/question/decision (P8).

    ``kind`` is "approval", "question", "reconcile",
    "recovery" or "plan". The entry carries the task id,
    the tool/label/sentence (so the Missed list can show
    what was asked without re-reading the ledger), the
    risk tier and timeout for approvals, and the UTC time
    it expired. Returns the entry dict. Never raises.
    """
    import datetime

    pending = pending if isinstance(pending, dict) else {}
    tool, summary = pending_approval_summary(pending) \
        if kind == "approval" else (
            str(pending.get("tool") or ""),
            str(pending.get("label") or pending.get("tool") or ""))
    try:
        recorded_at = datetime.datetime.now(
            datetime.timezone.utc).isoformat()
    except Exception:  # noqa: BLE001 — an undated entry still counts
        recorded_at = ""
    entry = {
        "task_id": str(task_id or pending.get("task_id") or ""),
        "kind": str(kind or "approval"),
        "tool": tool,
        "label": str(pending.get("label") or tool),
        "summary": summary,
        "outcome": str(outcome or "timeout"),
        "risk": approval_risk(pending) if kind == "approval" else "",
        "timeout_s": (None if timeout_s is None
                      else float(timeout_s)),
        "recorded_at": recorded_at,
    }
    entries = _missed_read(data_dir=data_dir)
    entries = [e for e in entries
               if str(e.get("task_id") or "")
               != str(entry["task_id"] or "")
               or not entry["task_id"]]
    entries.append(entry)
    _missed_write(entries, data_dir=data_dir)
    return entry


def list_missed_approvals(data_dir=None):
    """The Missed entries, oldest first. Never raises."""
    try:
        return list(_missed_read(data_dir=data_dir))
    except Exception:  # noqa: BLE001 — a broken store reads empty
        return []


def missed_approvals_count(data_dir=None):
    """The ONE Missed count. Never raises."""
    try:
        return len(list_missed_approvals(data_dir=data_dir))
    except Exception:  # noqa: BLE001 — a count never breaks a page
        return 0


def clear_missed_approval(task_id, data_dir=None):
    """Drop one Missed entry. True when one was dropped."""
    task_id = str(task_id or "")
    if not task_id:
        return False
    entries = _missed_read(data_dir=data_dir)
    kept = [e for e in entries
            if str(e.get("task_id") or "") != task_id]
    if len(kept) == len(entries):
        return False
    return _missed_write(kept, data_dir=data_dir)


def clear_all_missed_approvals(data_dir=None):
    """Drop every Missed entry (user-initiated only)."""
    _missed_write([], data_dir=data_dir)


def build_missed_approvals_dialog(window, entries=None, *,
                                  data_dir=None):
    """Build the Missed approvals dialog (no exec — testable).

    Lists every expired approval/question/decision with what
    was asked and when it expired. Each entry carries
    "Ask again" (re-present the dialog — Approve/Deny stay
    usable after the countdown ends) and "Deny" (resolve
    the denial now); the dialog itself decides nothing — it
    returns the chosen (task_id, action) in
    ``_missed_outcome`` and the caller resolves it through
    the normal resolve paths. An empty list shows the §4.4
    empty state, never a bare sentence. The dialog carries
    ``_missed_entries`` and ``_missed_outcome`` for tests.
    Raises on a build failure (the caller treats that as
    "error", never as a decision).
    """
    from PySide6.QtWidgets import (
        QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget,
    )

    from .design_system.dialogs import HudDialog
    from .design_system.empty import EmptyState
    from .style import TEXT_MUTED

    entries = list(entries if entries is not None
                   else list_missed_approvals(data_dir=data_dir))
    dlg = HudDialog(window, title="VYUK — approvals you missed")
    layout = dlg.content_layout()
    dlg.add_title("Approvals you missed",
                  eyebrow="MISSED — NOTHING WAS SILENTLY DENIED")
    dlg.add_body(
        "These expired unanswered — nothing was allowed, and "
        "nothing was forgotten. Ask again to answer one now, "
        "or Deny to refuse it. The task stays paused until "
        "you decide.")
    if not entries:
        empty = EmptyState(
            headline="Nothing missed",
            sentence="When an approval expires unanswered, it "
                     "shows up here — nothing is silently denied.",
            icon="check")
        layout.addWidget(empty)
    else:
        for entry in entries:
            task_id = str(entry.get("task_id") or "")
            kind = str(entry.get("kind") or "approval")
            label = str(entry.get("label") or entry.get("tool")
                        or "Approval")
            when = str(entry.get("recorded_at") or "")
            row = QWidget()
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.setSpacing(8)
            left = QVBoxLayout()
            left.setContentsMargins(0, 0, 0, 0)
            left.setSpacing(2)
            head = QLabel(f"{label} ({kind})")
            head.setStyleSheet("font-size: 13px; font-weight: 600;")
            head.setWordWrap(True)
            left.addWidget(head)
            sub = QLabel(
                (f"Expired {when} — task {task_id}" if when
                 else f"Task {task_id}") if task_id
                else "Expired unanswered")
            sub.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 12px;")
            sub.setWordWrap(True)
            left.addWidget(sub)
            row_layout.addLayout(left, 1)

            def _choose(action, _task_id=task_id):
                dlg._missed_outcome = (_task_id, action)
                dlg.accept()

            btn_ask = QPushButton("Ask again")
            btn_ask.clicked.connect(lambda: _choose("reask"))
            row_layout.addWidget(btn_ask)
            btn_deny = QPushButton("Deny")
            btn_deny.clicked.connect(lambda: _choose("deny"))
            row_layout.addWidget(btn_deny)
            layout.addWidget(row)
    row = QHBoxLayout()
    row.addStretch(1)
    btn_close = QPushButton("Close")
    btn_close.clicked.connect(dlg.accept)
    row.addWidget(btn_close)
    layout.addLayout(row)
    dlg._missed_entries = entries
    dlg._missed_outcome = None
    return dlg


def present_missed_approvals_dialog(window, *, data_dir=None):
    """Show the Missed approvals dialog, GUI thread only.

    Returns (task_id, "reask" | "deny") for an explicit
    per-entry choice, or None for Close / window close /
    dialog failure. This function presents ONLY — the
    caller resolves the choice (re-ask re-presents the
    approval dialog; deny resolves through
    resolve_pending_answer with approved=False).
    """
    from PySide6.QtWidgets import QDialog

    try:
        dlg = build_missed_approvals_dialog(window, data_dir=data_dir)
        dlg.finished.connect(dlg.deleteLater)
    except Exception:  # noqa: BLE001 — a broken popup decides nothing
        return None
    try:
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return None
    except Exception:  # noqa: BLE001 — a broken popup decides nothing
        return None
    return getattr(dlg, "_missed_outcome", None)


def present_pending_dialog(window, pending, *, timeout_s=None,
                           task_id=None):
    """Show the EXISTING confirm dialog for one pending record.

    GUI thread only. Returns True for an explicit "Allow once"
    click, False for "Don't allow", window close, the silence
    timeout, or any dialog failure. A broken popup denies —
    it never waves an approval through (the same fail-closed
    rule as ``_on_confirm_requested``: designed builder first,
    plain builder on failure, deny if both fail).

    P8: the dialog carries a visible countdown (risk-scaled
    timeout — low-risk asks get 180 s, everything else the
    gate's 60 s) with the consequence of expiry shown from
    the first paint; an expiry is denied AND recorded in
    the Missed list (see record_missed_approval), so it
    stays findable and re-askable. A high-risk Allow gets a
    second confirmation before it counts — Enter on that
    second dialog denies, per the deny-default rule.

    This function presents ONLY — it never calls
    ``resolve_pending``. The caller resolves the returned bool
    (on a worker thread, via :func:`resolve_pending_answer`).
    """
    from PySide6.QtWidgets import QDialog

    if timeout_s is None:
        timeout_s = approval_timeout_s(pending)
    # D-16: normalise before the crop read — a non-dict pending
    # raised AttributeError here instead of denying cleanly.
    pending = pending if isinstance(pending, dict) else {}
    tool, summary = pending_approval_summary(pending)
    crop = pending.get("stored_crop")
    # C7 dialog crop: pass the crop through ONLY when the record
    # carries one. The plain (tool, summary) call is the
    # long-standing builder contract — every record without a
    # crop (all existing callers and stubs) keeps it exactly,
    # so a builder that predates the crop slot still works.
    crop_kw = {"stored_crop": crop} if crop is not None else {}
    try:
        dlg = window._build_confirm_dialog(tool, summary, **crop_kw)
    except Exception:  # noqa: BLE001 — presentation must never
        try:  # deny the human their say: the plain dialog
            dlg = window._build_plain_confirm_dialog(
                tool, summary, **crop_kw)
        except Exception:  # noqa: BLE001 — a broken popup
            return False  # denies, never allows.
    dlg.finished.connect(dlg.deleteLater)
    timer = _attach_approval_countdown(
        dlg, pending, timeout_s, task_id=task_id)
    try:
        accepted = (dlg.exec() == QDialog.DialogCode.Accepted)
    except Exception:  # noqa: BLE001 — a broken popup denies.
        accepted = False
    finally:
        try:
            timer.stop()
        except Exception:  # noqa: BLE001 — teardown never raises.
            pass
    if not accepted:
        return False
    if approval_risk(pending) == "high":
        # Second confirmation for irreversible actions (P8,
        # A13c): the countdown plus a second ask, never a
        # shorter silent window. The confirm dialog is
        # deny-default — No holds initial focus, so Enter
        # denies here too.
        from .design_system.dialogs import HudDialog

        try:
            sure = HudDialog.confirm(
                window, "VYUK — are you sure?",
                f"This {tool or 'action'} can't be undone. "
                "Allow it for real?",
                destructive=True)
        except Exception:  # noqa: BLE001 — a broken second
            sure = False  # ask denies, never allows.
        if not sure:
            return False
    return True


def attach_timed_dialog(dlg, timeout_s, consequence, on_expire):
    """Attach a visible countdown to any timed HudDialog (P8).

    Shared by the approval/question/reconcile/recovery/plan
    presenters: the dialog shows the countdown label + bar
    with ``consequence`` from the first paint; on expiry
    ``on_expire`` runs (it rejects the dialog). Returns the
    timer (stopped by the caller in teardown). A dialog
    without attach_countdown (an older builder or a test
    stub) falls back to a bare single-shot timer, which
    still runs ``on_expire``.
    """
    from PySide6.QtCore import QTimer

    attach = getattr(dlg, "attach_countdown", None)
    if callable(attach):
        try:
            return attach(timeout_s, consequence, on_expire=on_expire)
        except Exception:  # noqa: BLE001 — fall through to the
            pass  # bare timer below.
    timer = QTimer(dlg)
    timer.setSingleShot(True)
    timer.timeout.connect(on_expire)
    try:
        timer.start(int(float(timeout_s) * 1000))
    except Exception:  # noqa: BLE001 — a timer failure must
        pass  # not break the dialog itself.
    return timer


def _attach_approval_countdown(dlg, pending, timeout_s, *,
                               task_id=None):
    """Attach the P8 countdown to a built approval dialog.

    Returns the timer (stopped by the caller in teardown).
    On expiry the approval is recorded in the Missed list
    and the dialog rejects — the denial is findable, never
    silent. A dialog without attach_countdown (an older
    builder or a test stub) falls back to the pre-P8 bare
    timer, which still records the Missed entry on expiry.
    """
    def _on_expire():
        try:
            record_missed_approval(
                task_id, pending, kind="approval",
                outcome="timeout", timeout_s=timeout_s)
        except Exception:  # noqa: BLE001 — a failed record
            pass  # never breaks the dialog itself.
        try:
            dlg.reject()
        except Exception:  # noqa: BLE001 — teardown never raises
            pass

    return attach_timed_dialog(
        dlg, timeout_s,
        approval_timeout_consequence(pending, timeout_s),
        _on_expire)


_REVIEW_CANCEL_CODE = 2  # QDialog custom result code for
# "Cancel task": distinct from Accepted (1, Allow) and
# Rejected (0, Don't allow / close / silence timeout), so
# the Review flow can never mistake a cancel for a deny.


def present_pending_dialog_with_cancel(window, pending, *,
                                       timeout_s=None, task_id=None):
    """Show the Review dialog WITH a "Cancel task" button.

    GUI thread only. Returns "allow" for an explicit "Allow
    once" click, "deny" for "Don't allow", window close, the
    silence timeout, or any dialog failure, and "cancel"
    ONLY for an explicit "Cancel task" click. The dialog is
    the SAME shared S-1 builder as present_pending_dialog
    (designed builder first, plain builder on failure) with
    presenter chrome appended to the built instance: one
    muted line stating cancel ends the whole task (it is not
    the same as Don't allow) plus the button itself. The
    builder is never modified, so every other confirm dialog
    is unchanged. A broken popup denies — it never waves an
    approval through, and it never invents a cancel either:
    if the cancel row cannot be attached to the built
    dialog, this raises instead of presenting a Review
    dialog that silently lacks the affordance (the queue
    treats that as "no decision", never as a deny).

    This function presents ONLY — it never calls
    resolve_pending or cancel_task. The caller resolves or
    cancels the returned outcome (on a worker thread, via
    resolve_pending_answer / cancel_pending_answer).
    """
    from PySide6.QtWidgets import (QHBoxLayout, QLabel,
                                   QPushButton, QDialog)
    from .style import TEXT_MUTED

    if timeout_s is None:
        timeout_s = approval_timeout_s(pending)
    # D-16: normalise before the crop read — a non-dict pending
    # raised AttributeError here instead of denying cleanly.
    pending = pending if isinstance(pending, dict) else {}
    tool, summary = pending_approval_summary(pending)
    crop = pending.get("stored_crop")
    # C7 dialog crop: same conditional threading as
    # present_pending_dialog — the kwarg passes only when the
    # record carries a crop, so the plain (tool, summary) call
    # stays byte-identical for every record without one.
    crop_kw = {"stored_crop": crop} if crop is not None else {}
    try:
        dlg = window._build_confirm_dialog(tool, summary, **crop_kw)
    except Exception:  # noqa: BLE001 — presentation must never
        try:  # deny the human their say: the plain dialog
            dlg = window._build_plain_confirm_dialog(
                tool, summary, **crop_kw)
        except Exception:  # noqa: BLE001 — a broken popup
            return "deny"  # denies, never allows.
    # Presenter chrome on the built instance (never a builder
    # change): the cancel affordance lives here and only here,
    # so the journal reconcile flow — which reuses
    # present_pending_dialog with a synthetic record and no
    # task to cancel — never offers it.
    try:
        note = QLabel(
            "Cancel task ends the whole task — it is not the "
            "same as Don't allow, which only refuses this step.")
        note.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 12px;")
        note.setWordWrap(True)
        dlg.content_layout().addWidget(note)
        row = QHBoxLayout()
        row.addStretch(1)
        btn_cancel = QPushButton("Cancel task")
        btn_cancel.clicked.connect(
            lambda: dlg.done(_REVIEW_CANCEL_CODE))
        row.addWidget(btn_cancel)
        dlg.content_layout().addLayout(row)
    except Exception:  # noqa: BLE001 — a Review dialog
        raise RuntimeError(  # without its cancel affordance
            "Review dialog cannot carry the cancel button")
    dlg.finished.connect(dlg.deleteLater)
    timer = _attach_approval_countdown(
        dlg, pending, timeout_s, task_id=task_id)
    try:
        result = dlg.exec()
    except Exception:  # noqa: BLE001 — a broken popup denies.
        result = QDialog.DialogCode.Rejected
    finally:
        try:
            timer.stop()
        except Exception:  # noqa: BLE001 — teardown never raises.
            pass
    if result == _REVIEW_CANCEL_CODE:
        return "cancel"
    if result == QDialog.DialogCode.Accepted:
        if approval_risk(pending) == "high":
            # Second confirmation for irreversible actions
            # (P8, A13c) — same rule as present_pending_dialog.
            from .design_system.dialogs import HudDialog

            try:
                sure = HudDialog.confirm(
                    window, "VYUK — are you sure?",
                    f"This {tool or 'action'} can't be undone. "
                    "Allow it for real?",
                    destructive=True)
            except Exception:  # noqa: BLE001 — a broken second
                sure = False  # ask denies, never allows.
            if not sure:
                return "deny"
        return "allow"
    return "deny"


def cancel_pending_answer(task_id, *, live_coordinator=None,
                          ledger=None):
    """Cancel one pending-approval task, worker-safe (no Qt).

    Live first, mirroring resolve_pending_answer: when the
    live coordinator holds the task, it is the truth — a
    live-held task with no pending record means a stale
    offer, which cancels nothing (None) rather than killing
    a task the user already approved elsewhere.

    Otherwise the rebuild path: a fresh coordinator bound
    to the ledger resumes the interrupted record (a rebuilt
    pending task re-stops at its pending step — C-14
    re-gating holds), then the cancel lands on it. When the
    resume itself settles the task (funnel-gate denial, or
    the step no longer pending), the task already moved on
    and the cancel returns None instead of killing a live
    task. None only when nothing was found, the offer was
    stale, or the task moved on; True when the task was
    cancelled. The cancel writes the ledger state
    "cancelled" with no refused outcome appended — that is
    what distinguishes it from a deny in the record.
    """
    task_id = str(task_id)
    if live_coordinator is not None:
        try:
            held = live_coordinator.get_task(task_id)
        except Exception:  # noqa: BLE001 — a broken live lookup
            return None  # is not a licence to rebuild over it.
        if held is not None:
            if live_coordinator.pending_approval(task_id) is None:
                return None
            return bool(live_coordinator.cancel_task(task_id))
    if ledger is None:
        return None
    record = ledger.get(task_id)
    if not isinstance(record, dict):
        return None
    # D-17: a verifying record cancels too — it carries a pending
    # approval the Review queue offers (P2-02), and refusing it
    # left the offer live to re-queue forever.
    if record.get("state") not in ("paused", "verifying"):
        return None
    pend = record.get("pending_approval")
    if not isinstance(pend, dict) or not pend.get("tool"):
        return None
    from voice_assistant.core.gui_facade import TurnCoordinator  # Phase 3 B1a-2: moved to core/brain/

    coordinator = TurnCoordinator(ledger=ledger)
    receipt = coordinator.resume_ledger_task(record, ledger=ledger)
    if receipt is None:
        return None
    if coordinator.pending_approval(task_id) is None:
        return None
    return bool(coordinator.cancel_task(task_id))


def cancel_held_task(task_id, *, live_coordinator=None):
    """Cancel a task the live coordinator holds (presenter-only cancel path).

    The single place outside ``cancel_pending_answer`` that may
    call ``cancel_task``: recovery offers are not pending
    approvals, so they cannot go through ``cancel_pending_answer``
    (it gates on a pending record and would refuse them), but
    the GUI boundary still requires every ``cancel_task`` call
    to live in this presenter module. The caller keeps the
    ``get_task`` check (only a held task is cancelled); this
    helper only performs the cancel itself. True when the task
    was cancelled, False when the coordinator refused it or the
    cancel failed — never raises, so a failed cancel abandons
    nothing.
    """
    if live_coordinator is None:
        return False
    try:
        return bool(live_coordinator.cancel_task(task_id))
    except Exception:  # noqa: BLE001 — a failed cancel abandons nothing.
        return False


def resolve_pending_answer(task_id, approved, *, live_coordinator=None,
                           ledger=None):
    """Resolve one pending approval, worker-safe (no Qt).

    Live first: when the live coordinator holds the task, it is
    the truth — a pending record resolves through it, and a
    live-held task with no pending record means a stale answer,
    which resolves nothing (None) rather than rebuilding a
    live task from the ledger behind its back.

    Otherwise the rebuild path: a fresh coordinator bound to
    the ledger resumes the interrupted record (a rebuilt
    pending task re-stops at its pending step — C-14 re-gating
    holds), then the dialog answer resolves it. When the resume
    itself settles the task (funnel-gate denial, or the step
    no longer pending), the resume receipt is returned instead
    — the task did change state, and the caller refreshes from
    it. None only when nothing was found or resumable.
    """
    task_id = str(task_id)
    if live_coordinator is not None:
        try:
            held = live_coordinator.get_task(task_id)
        except Exception:  # noqa: BLE001 — a broken live lookup
            return None  # is not a licence to rebuild over it.
        if held is not None:
            if live_coordinator.pending_approval(task_id) is None:
                return None
            return live_coordinator.resolve_pending(
                task_id, approved=bool(approved))
    if ledger is None:
        return None
    record = ledger.get(task_id)
    if not isinstance(record, dict):
        return None
    from voice_assistant.core.gui_facade import TurnCoordinator  # Phase 3 B1a-2: moved to core/brain/

    coordinator = TurnCoordinator(ledger=ledger)
    receipt = coordinator.resume_ledger_task(record, ledger=ledger)
    if receipt is None:
        return None
    if coordinator.pending_approval(task_id) is None:
        return receipt
    return coordinator.resolve_pending(task_id, approved=bool(approved))


def review_pending_queue(window, queue, *, live_coordinator=None,
                         ledger=None, refresh=None, poll_ms=500):
    """Offer each pending approval in turn, then refresh.

    GUI thread only for the dialog half: each queue head gets
    :func:`present_pending_dialog_with_cancel` (modal, so the
    user answers before anything else runs), then its outcome
    lands on a worker thread: "allow"/"deny" resolve via
    :func:`resolve_pending_answer` (which may run task steps
    and re-pop the funnel gate — the GUI thread is free
    throughout, so no deadlock), "cancel" cancels via
    :func:`cancel_pending_answer` (the whole task ends, the
    ledger records "cancelled" with no refused outcome).
    A poll timer advances the queue only when the worker
    lands; when the queue empties, ``refresh`` (the Activity
    refresh) runs. A dialog dismissal counts as denial,
    never approval and never cancel; a stale offer resolves
    or cancels nothing and the refresh simply shows the new
    state; a dialog that cannot carry its cancel affordance
    decides nothing at all (the offer stays live for the
    next Review pass instead of being misread as a deny).
    ``window`` need only carry the confirm-dialog builders
    (the MainWindow does, via ServicesMixin).
    """
    import threading

    from PySide6.QtCore import QTimer

    from .pending_poll import show_worker_failure, stop_poll_timer

    if not queue:
        if callable(refresh):
            try:
                refresh()
            except Exception:  # noqa: BLE001 — refresh never
                pass  # breaks the review flow.
        return
    task_id, pending = queue[0]
    try:
        outcome = present_pending_dialog_with_cancel(
            window, pending, task_id=task_id)
    except Exception:  # noqa: BLE001 — a broken Review dialog
        outcome = "error"  # decides nothing: neither deny
        # nor cancel is invented for an offer never shown.
    done = threading.Event()
    failure = {}

    def _work():
        try:
            if outcome == "cancel":
                cancel_pending_answer(
                    task_id,
                    live_coordinator=live_coordinator, ledger=ledger)
            elif outcome in ("allow", "deny"):
                resolve_pending_answer(
                    task_id, outcome == "allow",
                    live_coordinator=live_coordinator, ledger=ledger)
        except Exception as exc:  # noqa: BLE001 — S-02: surfaced
            failure["exc"] = exc  # in _tick, never swallowed.
        finally:
            done.set()

    threading.Thread(target=_work, daemon=True).start()
    timer = QTimer(window)
    timer.setSingleShot(False)

    def _tick():
        if done.is_set():
            stop_poll_timer(timer)
            if "exc" in failure:
                show_worker_failure(window, "Review approval",
                                    failure["exc"])
            review_pending_queue(
                window, queue[1:], live_coordinator=live_coordinator,
                ledger=ledger, refresh=refresh, poll_ms=poll_ms)

    timer.timeout.connect(_tick)
    timer.start(int(poll_ms))
