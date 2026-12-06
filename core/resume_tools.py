"""10c resume-by-voice tools (Wave 3 load-bearing fix-up).

Resume was GUI-only: the startup-recovery offer lived in a
dialog, and the ledger machinery (TaskLedger.list_interrupted /
list_interrupted_goals / rebuild_task / rebuild_goal,
TurnCoordinator.resume_ledger_task, planner_rungoal.resume_goal)
had no voice entry. These three funnel tools are that entry:

  * list_interrupted — read-only. Lists interrupted tasks AND
    goals from the task ledger (the ONE durable record — never
    a second store), with what completed, what remains, and why
    each stopped.
  * resume_task — confirm-gated. Resumes one interrupted task
    by id or exact title, running its remaining steps inline
    through the coordinator (executor: the funnel, so every
    step keeps its own confirm/allowlist gate).
  * resume_goal — confirm-gated. Resumes one interrupted goal
    by id or exact goal text, but ONLY when it is plan-backed:
    the T-5 prefix (re-verify the in-flight step, then re-gate
    the remaining steps through the plan-approval dialog) runs
    first, the approved pair is handed to resume_goal, and a
    resolve-only picker serves the approved steps one at a
    time, exactly like run_plan_tool's resolve-only _pick.
    A plan-less goal is refused honestly BEFORE any resume is
    consumed — the funnel has no model picker to continue an
    open-ended goal, and a picker returning done/None at once
    would end the goal without doing anything.

Registration follows the undo_tools.py coordinator pattern:
handlers + register_all(registry), invoked from the Mind pack
(_register_mind_tools, beside create_plan / run_plan). The
owning modules (task_ledger, planner_rungoal, the coordinator)
stay free of funnel imports.

Double-run window (documented, not hidden): a record left
"running" by a crash resumes — that is the point. Two resumes
racing the same record serialise on the ledger lock; the
second finds the record terminal and rebuild raises, so it is
an honest refusal, never a double run of a step. Completed
steps are never re-executed (the rebuild index points past
them).

Own code, stdlib only. No third-party dependency is
introduced by this file.
"""

from __future__ import annotations

import asyncio
import json
import threading

# Test seam (the phone_link _PHONE_LINK_INJECT precedent):
# production leaves this empty. Keys: "ledger" (TaskLedger),
# "coordinator" (TurnCoordinator), "observe" (callable returning
# an observation dict, for the goal resume's change checks).
_RESUME_INJECT = {}


def _error(reason: str) -> str:
    return json.dumps({"ok": False, "message": reason})


def _ledger():
    """The ledger to read/resume from: injected, else production."""
    if "ledger" in _RESUME_INJECT:
        return _RESUME_INJECT["ledger"]
    try:
        from .brain.task_coordinator_tail import _default_ledger
        return _default_ledger()
    except Exception:  # noqa: BLE001 — no ledger, no resume
        return None


def _coordinator(ledger):
    """A coordinator driving the funnel executor for this ledger."""
    if "coordinator" in _RESUME_INJECT:
        return _RESUME_INJECT["coordinator"]
    from .brain.task_coordinator import TurnCoordinator
    return TurnCoordinator(ledger=ledger)


def _observe():
    """The goal resume's observation callable, if injected."""
    return _RESUME_INJECT.get("observe")


def _run_async(coro_fn):
    """Drive an async resume from this sync handler.

    The _drive_plan_sync precedent (core/brain/planner_plans.py):
    asyncio.run() when no loop is running in this thread; a
    fresh thread with its own loop when one is (asyncio.run()
    cannot be called from a running loop). The thread is joined,
    so the tool result is the resume's full report.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro_fn())
    box: dict = {}

    def _target():
        box["result"] = asyncio.run(coro_fn())

    worker = threading.Thread(target=_target, daemon=True)
    worker.start()
    worker.join()
    return box["result"]


def _resolve_task(ledger, query):
    """(record, error): an interrupted task by id or exact title.

    Never a guess: an exact id wins; else an exact title match
    (case-insensitive); ambiguous titles refuse with the
    candidates; anything else refuses naming what was asked for.
    Only interrupted records are candidates — a terminal record
    is history, not resumable, and rebuild_task raises for it.
    """
    from .brain.task_coordinator_tail import list_interrupted_tasks
    summaries = list_interrupted_tasks(ledger=ledger)
    query = str(query or "").strip()
    if not query:
        return None, "Say which task to resume — its title or id."
    for summary in summaries:
        if str(summary.get("task_id") or "") == query:
            return ledger.get(query), None
    matches = [s for s in summaries
               if str(s.get("title") or "").strip().lower()
               == query.lower()]
    if len(matches) == 1:
        return ledger.get(str(matches[0].get("task_id") or "")), None
    if len(matches) > 1:
        titles = ", ".join(
            "'%s' (%s)" % (m.get("title"), m.get("task_id"))
            for m in matches)
        return None, (
            "Several interrupted tasks are called '%s': %s — "
            "say the task id to pick one." % (query, titles))
    return None, (
        "No interrupted task called '%s' — say 'what was "
        "interrupted' to hear the list." % query)


def _resolve_goal(ledger, query):
    """(record, error): an interrupted goal by id or exact text."""
    summaries = ledger.list_interrupted_goals()
    query = str(query or "").strip()
    if not query:
        return None, "Say which goal to resume — its text or id."
    for summary in summaries:
        if str(summary.get("goal_id") or "") == query:
            return ledger.get_goal(query), None
    matches = [s for s in summaries
               if str(s.get("goal_text") or "").strip().lower()
               == query.lower()]
    if len(matches) == 1:
        return ledger.get_goal(str(matches[0].get("goal_id") or "")), None
    if len(matches) > 1:
        texts = ", ".join(
            "'%s' (%s)" % (m.get("goal_text"), m.get("goal_id"))
            for m in matches)
        return None, (
            "Several interrupted goals match '%s': %s — "
            "say the goal id to pick one." % (query, texts))
    return None, (
        "No interrupted goal called '%s' — say 'what was "
        "interrupted' to hear the list." % query)


def list_interrupted_handler():
    """List interrupted tasks and goals from the ledger.

    Read-only: two ledger reads, nothing else. The summaries
    carry what completed, what remains, and why each stopped.
    """
    from .brain.task_coordinator_tail import list_interrupted_tasks
    ledger = _ledger()
    if ledger is None:
        return _error("No task ledger is available — "
                      "nothing interrupted is recorded.")
    tasks = list_interrupted_tasks(ledger=ledger)
    goals = ledger.list_interrupted_goals()
    lines = []
    for summary in tasks:
        remaining = summary.get("remaining_labels") or []
        lines.append(
            "Task '%s' (%s): %d of %d steps done, %d remaining%s%s"
            % (summary.get("title"), summary.get("task_id"),
               summary.get("completed", 0),
               summary.get("completed", 0) + len(remaining),
               len(remaining),
               (" — next: " + remaining[0]) if remaining else "",
               (" — " + str(summary.get("reason") or ""))
               if summary.get("reason") else ""))
    for summary in goals:
        lines.append(
            "Goal '%s' (%s): %d steps used, window %d%s"
            % (summary.get("goal_text"), summary.get("goal_id"),
               summary.get("steps_used", 0),
               summary.get("budget_windows_used", 1),
               (" — " + str(summary.get("reason") or ""))
               if summary.get("reason") else ""))
    if not lines:
        lines.append("Nothing is interrupted — no task or goal "
                     "is waiting to be resumed.")
    return json.dumps({
        "ok": True,
        "message": "\n".join(lines),
        "tasks": tasks,
        "goals": goals,
    })


def resume_task_handler(task):
    """Resume one interrupted task by id or exact title.

    Runs the remaining steps inline through the coordinator and
    returns the receipt: completed steps are never re-executed,
    gated steps re-gate through the funnel (a prior approval
    never carries across a restart), and a denial at the resume
    point settles the task failed rather than silently skipping
    past it (resume_ledger_task).
    """
    ledger = _ledger()
    if ledger is None:
        return _error("No task ledger is available — "
                      "there is nothing to resume from.")
    record, error = _resolve_task(ledger, task)
    if error is not None:
        return _error(error)
    coordinator = _coordinator(ledger)
    try:
        receipt = coordinator.resume_ledger_task(record, ledger=ledger)
    except ValueError as exc:
        return _error(str(exc))
    except Exception as exc:  # noqa: BLE001 — a failed resume is a message
        return _error("Resuming that task failed (%s: %s)."
                      % (type(exc).__name__, exc))
    if receipt is None:
        return _error("That task is no longer paused — it may "
                      "already have finished elsewhere.")
    total = len(receipt.steps or [])
    return json.dumps({
        "ok": True,
        "message": (
            "Resumed '%s' — %s: %d of %d steps done%s."
            % (receipt.title, receipt.state, receipt.completed,
               total,
               (" — " + receipt.reason) if receipt.reason else "")),
        "task_id": receipt.task_id,
        "state": receipt.state,
        "completed": receipt.completed,
        "steps": total,
        "remaining": receipt.remaining,
        "reason": receipt.reason,
    })


def resume_goal_handler(goal):
    """Resume one interrupted goal by id or exact goal text.

    Plan-backed goals only (see the module note): the T-5
    prefix runs first — settle the in-flight step, then re-gate
    the remaining steps through the plan-approval dialog — and
    the approved pair is handed to resume_goal with a
    resolve-only picker serving the approved steps. A plan-less
    goal is refused before any resume is consumed.
    """
    ledger = _ledger()
    if ledger is None:
        return _error("No task ledger is available — "
                      "there is nothing to resume from.")
    record, error = _resolve_goal(ledger, goal)
    if error is not None:
        return _error(error)
    plan = record.get("approved_plan") if isinstance(record, dict) else None
    if not isinstance(plan, dict) or not plan.get("steps"):
        return _error(
            "That goal has no saved plan to resume from — say the "
            "goal again and I'll work it from here.")
    from .brain.planner_rungoal import (
        _re_gate_remaining,
        _resume_verify_in_flight,
        _write_resume_paused,
        resume_goal as _resume_goal,
    )
    goal_id = str(record.get("task_id") or "")

    async def _main():
        try:
            state = ledger.rebuild_goal(record)
        except ValueError as exc:
            return _error(str(exc))
        state, blocked = await _resume_verify_in_flight(
            state, observe=_observe())
        if blocked is not None:
            _write_resume_paused(ledger, record, state, blocked)
            return json.dumps({
                "ok": False,
                "message": (
                    "Goal paused on resume: %s. "
                    "Re-issue the goal to try again." % blocked),
            })
        gated, gate_blocked = _re_gate_remaining(
            goal_id, record, state)
        if gated is None:
            _write_resume_paused(ledger, record, state,
                                 gate_blocked)
            return json.dumps({
                "ok": False,
                "message": (
                    "Goal paused on resume: %s. "
                    "Re-issue the goal to try again."
                    % gate_blocked),
            })
        approved = list(gated[1] or [])
        if not approved:
            return _error(
                "That goal has no remaining plan steps to "
                "resume — say the goal again and I'll work "
                "it from here.")

        async def _pick(_goal_text, _observation, _history):
            if not approved:
                return {"done": "resumed plan steps complete"}
            step = approved.pop(0)
            return {
                "tool": str(getattr(step, "tool", "") or ""),
                "args": dict(getattr(step, "args", None) or {}),
            }

        result = await _resume_goal(
            goal_id, ledger=ledger, pick_action=_pick,
            observe=_observe(), plan_approval=gated)
        return json.dumps({"ok": True, "message": result})

    try:
        return _run_async(_main)
    except Exception as exc:  # noqa: BLE001 — a failed resume is a message
        return _error("Resuming that goal failed (%s: %s)."
                      % (type(exc).__name__, exc))


def register_all(registry) -> None:
    """Register the 3 resume tools (10c, Wave 3 load-bearing)."""
    registry.register(
        name="list_interrupted",
        description="List the tasks and goals that were interrupted — crashed, paused, or stopped mid-way — with what each completed, what remains, and why it stopped. Read-only; it changes nothing. Use when the user asks what was interrupted, what they were working on, or what to resume.",
        parameters={"type": "object", "properties": {}},
        handler=list_interrupted_handler,
    )
    registry.register(
        name="resume_task",
        description="Resume an interrupted task by its title or id (say 'what was interrupted' first to hear the list) — run its remaining steps from where it stopped. Completed steps are never re-run. The resume asks for confirmation first. Use when the user says resume a task, pick up where they left off, or continue a task that stopped.",
        parameters={
            "type": "object",
            "properties": {
                "task": {"type": "string",
                         "description": "The interrupted task's title or id"},
            },
            "required": ["task"],
        },
        handler=resume_task_handler,
    )
    registry.register(
        name="resume_goal",
        description="Resume an interrupted goal by its text or id (say 'what was interrupted' first to hear the list) — but only when the goal has a saved plan: the remaining plan steps are re-approved first, then run from where the goal stopped. A goal with no saved plan is refused honestly — say it again instead. The resume asks for confirmation first. Use when the user says resume a goal or continue a goal that stopped.",
        parameters={
            "type": "object",
            "properties": {
                "goal": {"type": "string",
                         "description": "The interrupted goal's text or id"},
            },
            "required": ["goal"],
        },
        handler=resume_goal_handler,
    )
