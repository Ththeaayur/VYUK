"""B17 — learning across tasks: record completed goals into the playbook with proof.

Loophole family: "every task starts from zero" — a completed
task's outcome was never recorded as a lesson, so the next task
repeated the same mistake, the same retry, the same wrong first
pick. The playbook existed and the read side existed (run_goal
looks a goal up before picking; the typed path reads proven
steps through default_plan_steps) — but NOTHING in production
ever called .add() or set_proof() (only tests did), so reuse
could only ever hit hand-added entries.

ONE design: on task completion (and on task failure), the
completion path writes the outcome into the playbook — what was
tried, what worked, what failed — with the B10 goal verdict +
the receipt as its proof. The write is ONE place
(:func:`record_task_lesson`), called from the two completion
paths (TurnCoordinator.run_task after the receipt is built,
run_goal's _end on every exit); the read is one place (the
pick's first pick — run_goal's existing playbook lookup, which
runs the proven steps first, then the picker is free).

Decision table (record_task_lesson — never raises; a lesson
failure never breaks a task):

* outcome "completed" + goal verdict "met" → a PROVEN lesson:
  add(name, steps, proof_job_id=<receipt/task id>). The proof
  is the ledger record with that id (receipt + goal verdict).
* outcome "completed" + verdict "unverifiable" / missing →
  write NOTHING. An unverified "success" must never become a
  lesson — the B10 goal verdict is the proof, and without it
  there is no lesson.
* outcome "failed" → a FAILURE lesson: an unproven entry
  naming what failed (add(..., failure=reason)). Recorded,
  never silently dropped, never re-run (reuse refuses
  unproven entries). EXCEPTION: when a PROVEN lesson already
  stands for this goal, the failure was not in its steps (a
  lesson-step failure strikes it first — see strike_lesson),
  so the proof survives and the failure is recorded as a note
  on the entry (note_failure), never by overwriting it.
* outcome "paused" / "cancelled" / anything else → write
  nothing. Only terminal outcomes teach.
* no name, or no steps tried → write nothing (a lesson with
  no steps is not a lesson; the failure is still in the
  receipt/ledger).

A lesson that fails on reuse is STRUCK (:func:`strike_lesson`,
store.strike): demoted to unproven, proof cleared, the struck
(name, proof) pair persisted — never trusted again on the SAME
evidence. A strike fires only on a DEFINITIVE step failure
(run_goal's shared strike-out path, for a step that came from
the playbook queue): a gate refusal never strikes (the safety
stack doing its job is not the lesson being wrong), and a
timeout/unknown outcome never strikes (the step may have
landed — B12's rule). A lesson reused through a typed plan
(default_plan_steps → coordinator) carries no playbook
provenance into run_task, so a failure there does not strike
— known limitation, recorded here, not hidden: the strike
covers the run_goal reuse path, which is the goal loop the
audit is about.

Rejected alternatives (do not re-open):

* writing a lesson per step (noise — a step's outcome without
  the task's outcome is not a lesson);
* letting the picker read the playbook on every pick (a stale
  lesson would steer a task that has already moved on —
  first-pick steering only, through the existing lookup);
* trusting a lesson without its proof (an unverified success
  becoming a lesson is the exact failure — the B10 goal
  verdict is the proof);
* a second learning store (the playbook is the one home —
  revived, not rebuilt).

Reflexion (core/brain/reflection.py) is RETIRED by this batch,
not wired: B12's retry ladder already provides exactly one
bounded retry per step (the same guarantee reflect_and_retry
provides), so wiring a second retry would give two retries per
step and contradict B12; and no brain callable exists at
either completion path to produce a reflection (inventing a
cloud call on every failure would be new capability, not
wiring). See reflection.RETIRED_REASON. Self-Discover
structures stay pinned and unchanged (re-pin deliberately).
"""

from __future__ import annotations


def _lesson_steps(steps) -> list:
    """Tried steps as playbook step dicts (tool/args/description).

    A step without a tool, or a non-dict step, is not a step —
    it is dropped, never guessed into one. Args are copied
    (the caller's dicts are never mutated); description is the
    step's label, or the tool name when there is none.

    M-24 (click-anywhere Batch 1): a click_anywhere step is
    never lessoned, and lesson-unsafe coordinate/selector args are
    stripped from every other step's args — a replayed click from
    a stale lesson is the failure the opt-out exists to prevent.
    The strip is scoped (neighbour r3, 2026-11-14): pointer tools'
    coordinate args always, foreign (undeclared) coordinate args
    on registered tools, verbatim for unregistered tools — so a
    lesson still records what actually ran.
    """
    try:
        from ..click_anywhere_tool import filter_lesson_steps as _filter
        steps = _filter(steps)
    except Exception:  # noqa: BLE001 — filter unreadable: fall
        # through to the plain copy below (never breaks a task).
        pass
    out = []
    for step in steps or []:
        if not isinstance(step, dict):
            continue
        tool = str(step.get("tool", "") or "").strip()
        if not tool:
            continue
        args = step.get("args") or {}
        if not isinstance(args, dict):
            args = {}
        description = str(step.get("description")
                          or step.get("label") or tool)
        out.append({"tool": tool, "args": dict(args),
                    "description": description})
    return out


def _note_adapter_session(app_id=None) -> dict:
    """Note one verified session for the foreground app's adapter
    (W-77). Returns {"noted": bool, "app_id": str|None, "reason"}.
    Never raises — a derive failure just skips the note."""
    try:
        ident = str(app_id or "").strip()
        if not ident:
            from ..desktop import perception_adapter as _pa
            from ..desktop import app_adapters as _aa

            try:
                snapshot = _pa.observe() or {}
            except Exception:  # noqa: BLE001 — observe degrades
                snapshot = {}
            foreground = snapshot.get("foreground_identity") or {}
            if not isinstance(foreground, dict) or not foreground:
                return {"noted": False, "app_id": None,
                        "reason": "no foreground app to note"}
            ident = _aa.identify(foreground) or ""
        if not ident:
            return {"noted": False, "app_id": None,
                    "reason": "foreground app not identifiable"}
        from ..desktop import app_adapters as _aa

        _aa.note_adapter_session(ident, True)
        return {"noted": True, "app_id": ident, "reason": ""}
    except Exception as exc:  # noqa: BLE001 — note never breaks a lesson
        return {"noted": False, "app_id": None, "reason": str(exc)}


def record_task_lesson(playbook, *, name, steps, outcome, goal_verdict,
                       proof_job_id, failure_reason="", app_id=None) -> dict:
    """Write ONE lesson for a finished task. Never raises.

    ``playbook`` is a PlaybookStore (or None — no playbook, no
    write); ``name`` is the goal text / task title (the lookup
    key); ``steps`` are the tried steps (tool/args/description
    dicts); ``outcome`` is the terminal state ("completed" /
    "failed" — anything else writes nothing); ``goal_verdict``
    is the B10 verdict dict (or None); ``proof_job_id`` names
    the ledger record that proves the lesson (f"task:{id}" /
    f"goal:{id}"); ``failure_reason`` names what failed;
    ``app_id`` names the app the task ran in when the caller
    knows it (else it is derived from the foreground app, the
    same way explore_app derives it).

    Returns {"written": bool, "proven": bool, "reason": str,
    ...} — the reason always says why a lesson was or was not
    written, so a skipped write is visible, never silent.
    """
    try:
        if playbook is None:
            return {"written": False, "reason": "no playbook supplied"}
        name = str(name or "").strip()
        if not name:
            return {"written": False,
                    "reason": "no task name to record under"}
        tried = _lesson_steps(steps)
        if not tried:
            return {"written": False,
                    "reason": "no steps were tried; nothing to record"}
        verdict = None
        if isinstance(goal_verdict, dict):
            verdict = str(goal_verdict.get("verdict", "") or "")
        if outcome == "completed":
            if verdict != "met":
                return {"written": False,
                        "reason": (f"goal verdict is "
                                   f"{verdict or 'unrecorded'} — an "
                                   f"unverified success never becomes "
                                   f"a lesson")}
            result = playbook.add(name, tried,
                                  proof_job_id=str(proof_job_id or ""))
            if not result.get("added"):
                return {"written": False,
                        "reason": result.get("reason", "")}
            # 17.3 (D1): the verified-run transfer — a proven
            # lesson that used a preference's preferred option
            # grows that preference's evidence by one. Best
            # effort only: a confirm failure never changes the
            # lesson write, and an unverified outcome never
            # reaches this path (evidence never grows on a
            # guess).
            confirmed = []
            try:
                confirmed = confirm_preference_for_lesson(
                    name, tried).get("confirmed") or []
            except Exception:  # noqa: BLE001 — confirm never
                confirmed = []  # breaks a lesson write
            # W-77 (C-17.2-1): the second session that graduates
            # an explored adapter to PROVEN. explore_app counts
            # session 1 when it maps the app; this verified task
            # completion IS the second verified session — so note
            # it here, on the verified-completed path only. Best
            # effort: the app is derived from the foreground (the
            # same observe + identify explore_app uses) unless the
            # caller supplied app_id; a derive failure just skips
            # the note, never the lesson write.
            adapter = _note_adapter_session(app_id)
            return {"written": True, "proven": bool(result.get("proven")),
                    "reason": result.get("reason", ""),
                    "preference_confirmed": confirmed,
                    "adapter_noted": adapter}
        if outcome == "failed":
            reason = str(failure_reason or "task failed").strip()
            # A proven lesson already stands for this goal: the
            # failure was not in its steps (a lesson-step
            # failure strikes it first — see strike_lesson), so
            # the proof survives and the failure is recorded as
            # a note on the entry, never by overwriting it.
            try:
                lookup = playbook.reuse(name)
            except Exception:  # noqa: BLE001 — a broken lookup is "no lesson"
                lookup = None
            if isinstance(lookup, dict) and lookup.get("ok"):
                noted = False
                try:
                    noted = bool(playbook.note_failure(
                        name,
                        f"goal failed after these steps ran: {reason}"))
                except Exception:  # noqa: BLE001 — a note failure never breaks the lesson
                    noted = False
                return {"written": noted, "proven": True,
                        "failure": reason,
                        "reason": ("failure noted on the proven lesson; "
                                   "the proof stands" if noted else
                                   "proven lesson stands; failure note "
                                   "could not be recorded")}
            result = playbook.add(name, tried, failure=reason)
            if not result.get("added"):
                return {"written": False,
                        "reason": result.get("reason", "")}
            return {"written": True, "proven": False, "failure": reason,
                    "reason": result.get("reason", "")}
        return {"written": False,
                "reason": (f"outcome {outcome!r} is not terminal; only "
                           f"completed/failed tasks write lessons")}
    except Exception as exc:  # noqa: BLE001 — a lesson failure never breaks a task
        return {"written": False, "reason": f"lesson write failed: {exc}"}


def strike_lesson(playbook, *, name, reason="") -> dict:
    """Demote a lesson that failed on reuse. Never raises.

    Delegates to the store's strike(): the entry is demoted to
    unproven, its proof cleared, the struck (name, proof) pair
    persisted — never trusted again on the same evidence.
    Returns the store's strike result, or {"struck": False,
    "reason": ...} when there is no playbook to strike in.
    """
    try:
        if playbook is None:
            return {"struck": False, "reason": "no playbook supplied"}
        if not hasattr(playbook, "strike"):
            return {"struck": False,
                    "reason": "playbook has no strike"}
        return dict(playbook.strike(str(name or ""), str(reason or "")))
    except Exception as exc:  # noqa: BLE001 — a strike failure never breaks a task
        return {"struck": False, "reason": f"strike failed: {exc}"}


def forget_lesson(playbook, *, name) -> dict:
    """10e (R7): forget ONE lesson by name. Never raises.

    Delegates to the store's forget_lesson(): the entry is
    deleted and the store atomic-saved, struck pairs for the
    name dropped with it. Forgetting a lesson never deletes a
    learned fact and vice versa — the namespaces stay separate
    (Q10). Returns {"forgotten": bool, "reason": str}."""
    try:
        if playbook is None:
            return {"forgotten": False, "reason": "no playbook supplied"}
        if not hasattr(playbook, "forget_lesson"):
            return {"forgotten": False,
                    "reason": "playbook has no forget_lesson"}
        forgotten = bool(playbook.forget_lesson(str(name or "")))
        return {"forgotten": forgotten,
                "reason": ("" if forgotten else
                           f"no playbook entry {str(name or '')!r}")}
    except Exception as exc:  # noqa: BLE001 — a forget failure never breaks a task
        return {"forgotten": False, "reason": f"forget failed: {exc}"}


def list_lessons(playbook) -> list:
    """10e (R7): every goal lesson for inspection — the
    Memory page's "Learned workflows" section and the voice
    inspect path read through here. Never raises; a missing
    playbook (or one without the read path) lists nothing."""
    try:
        if playbook is None or not hasattr(playbook, "list_lessons"):
            return []
        lessons = playbook.list_lessons()
        return list(lessons) if isinstance(lessons, list) else []
    except Exception:  # noqa: BLE001 — a broken read lists nothing
        return []


# ---------------------------------------------------------------------------
# Taste and judgment (Phase 17, item 17.3 — D1/D2/D3/D5 at the
# recall point). The preference layer itself lives in
# core/memory/learning.py; this module is where a preference
# STEERS a run: at the existing first-pick playbook lookup
# (run_goal), and at the terminal outcome (record_task_lesson).
# Nothing here raises; a steering failure leaves the recalled
# lesson exactly as recall returned it.
# ---------------------------------------------------------------------------

def _taste():
    """The taste layer (lazy import — the learning module must
    never be loaded for a caller that only needs lessons)."""
    from ..memory import learning as _learning

    return _learning


def steer_recall_with_preference(playbook, *, query, lookup,
                                 preferences=None, today=None) -> dict:
    """D1/D5 at the recall point: a trusted preference covering
    the query steers which proven lesson runs.

    * The recalled lesson already uses the preferred option ->
      it runs, announced ("Using Word, as you prefer for
      morning notes") — applied, not steered.
    * It uses the rejected option (and not the preferred one)
      and another proven lesson for the same query uses the
      preferred one -> steer to that lesson, announced.
    * It uses the rejected option and no other lesson uses the
      preferred one -> the run proceeds with the recalled
      lesson, but the conflict is surfaced in the announcement
      ("You prefer Word ... but the lesson I have uses
      Notepad — say which to keep") — never silently resolved.
    * No trusted preference covers the query -> the lookup is
      returned untouched, no announcement.

    The candidate bar is recall's own keyword bar (Jaccard
    >= 0.5 over stemmed tokens, ties break by name). Returns
    {"applied", "steered", "lookup", "matched_name",
    "announcement", "conflict", "reason"}. Never raises."""
    try:
        learning = _taste()
        if not isinstance(lookup, dict) or not lookup.get("ok"):
            return {"applied": False, "steered": False,
                    "lookup": lookup, "matched_name": "",
                    "announcement": "", "conflict": None,
                    "reason": "no recalled lesson to steer"}
        prefs = preferences if preferences is not None else \
            learning.get_preferences(playbook=playbook, today=today)
        pref = learning.preference_for_task(
            query, preferences=prefs, trusted_only=True, today=today)
        if pref is None:
            return {"applied": False, "steered": False,
                    "lookup": lookup, "matched_name": "",
                    "announcement": "", "conflict": None,
                    "reason": "no trusted preference covers this task"}
        preferred = str(pref.get("preferred", "") or "")
        rejected = str(pref.get("rejected", "") or "")
        task = str(pref.get("task", "") or "") or query
        steps = lookup.get("steps") or []
        if preferred and learning._steps_use_option(steps, preferred):
            return {"applied": True, "steered": False,
                    "lookup": lookup,
                    "matched_name": lookup.get("matched_name", ""),
                    "announcement": (
                        f"Using {preferred}, as you prefer for "
                        f"{task}."),
                    "conflict": None, "reason": ""}
        if rejected and learning._steps_use_option(steps, rejected) \
                and not (preferred and
                         learning._steps_use_option(steps, preferred)):
            # The recalled lesson contradicts the preference:
            # look for another proven lesson for the same query
            # that uses the preferred option.
            recalled_name = str(lookup.get("matched_name", "") or "")
            want = learning._taste_tokens(query)
            best = None  # (jaccard, name, lookup)
            for name in playbook.names():
                if name == recalled_name:
                    continue
                candidate = playbook.reuse(name)
                if not candidate.get("ok"):
                    continue
                have = learning._taste_tokens(name)
                if not want or not have:
                    continue
                overlap = len(want & have)
                if not overlap:
                    continue
                jaccard = overlap / len(want | have)
                if jaccard < 0.5:
                    continue
                candidate_steps = candidate.get("steps") or []
                if not learning._steps_use_option(
                        candidate_steps, preferred):
                    continue
                if learning._steps_use_option(
                        candidate_steps, rejected):
                    continue
                key = (jaccard, )
                if best is None or key > best[0] or (
                        key == best[0] and name < best[1]):
                    best = (key, name, candidate)
            if best is not None:
                steered = dict(best[2], matched_name=best[1],
                               tier="taste-steered",
                               score=best[0][0])
                return {"applied": True, "steered": True,
                        "lookup": steered, "matched_name": best[1],
                        "announcement": (
                            f"You prefer {preferred} for {task}, "
                            f"so I'm using the {best[1]!r} lesson "
                            f"instead of {recalled_name!r}."),
                        "conflict": None, "reason": ""}
            conflict = {
                "kind": "preference-vs-lesson",
                "task": task,
                "preference": pref,
                "lesson": recalled_name,
                "question": (
                    f"You prefer {preferred} for {task}, but the "
                    f"lesson {recalled_name!r} uses {rejected}. "
                    f"Which should I keep?"),
            }
            return {"applied": False, "steered": False,
                    "lookup": lookup,
                    "matched_name": recalled_name,
                    "announcement": (
                        f"You prefer {preferred} for {task}, but "
                        f"the lesson I have uses {rejected} — say "
                        f"which to keep and I'll fix it."),
                    "conflict": conflict, "reason": ""}
        return {"applied": False, "steered": False,
                "lookup": lookup,
                "matched_name": lookup.get("matched_name", ""),
                "announcement": "", "conflict": None,
                "reason": ("the trusted preference does not cover "
                           "this lesson's steps")}
    except Exception as exc:  # noqa: BLE001 — steering never
        return {"applied": False, "steered": False,
                "lookup": lookup, "matched_name": "",
                "announcement": "", "conflict": None,
                "reason": f"taste steering failed: {exc}"}


def confirm_preference_for_lesson(task_name, steps,
                                  preferences=None,
                                  today=None) -> dict:
    """D1, the verified-run transfer: a PROVEN lesson (a run
    that verified) that used a preference's preferred option
    grows that preference's evidence by one — the second
    transfer the trust bar needs. Called ONLY from the proven
    path of record_task_lesson; an unverified success never
    calls it (evidence never grows on a guess). When the
    lesson's steps use the REJECTED option instead, nothing is
    confirmed — the run contradicts the preference, and that
    is a conflict to surface, not evidence. Returns
    {"confirmed": [keys], "contradicted": pref-or-None,
    "reason"}. Never raises."""
    try:
        learning = _taste()
        task_name = str(task_name or "").strip()
        if not task_name:
            return {"confirmed": [], "contradicted": None,
                    "reason": "no task name"}
        prefs = preferences if preferences is not None else \
            learning.get_preferences(today=today)
        pref = learning.preference_for_task(
            task_name, preferences=prefs, today=today)
        if pref is None:
            return {"confirmed": [], "contradicted": None,
                    "reason": "no preference covers this task"}
        preferred = str(pref.get("preferred", "") or "")
        rejected = str(pref.get("rejected", "") or "")
        steps = steps or []
        if preferred and learning._steps_use_option(steps, preferred):
            result = learning.confirm_preference(pref["key"],
                                                 today=today)
            if result.get("confirmed"):
                return {"confirmed": [pref["key"]],
                        "contradicted": None, "reason": ""}
            return {"confirmed": [], "contradicted": None,
                    "reason": result.get("reason", "")}
        if rejected and learning._steps_use_option(steps, rejected):
            return {"confirmed": [], "contradicted": pref,
                    "reason": ("the verified run used the rejected "
                               "option — the preference is "
                               "contradicted, not confirmed")}
        return {"confirmed": [], "contradicted": None,
                "reason": ("the verified run used neither the "
                           "preferred nor the rejected option")}
    except Exception as exc:  # noqa: BLE001
        return {"confirmed": [], "contradicted": None,
                "reason": f"confirm failed: {exc}"}


def decide_taste_choice(task, options, *, default="",
                        reversible=True, playbook=None, ask_fn=None,
                        preferences=None, today=None) -> dict:
    """The §3c taste loop as one decision function (D1–D5):

    trusted preference covering the task -> apply it,
    announced (D1); no trusted preference and the choice is
    reversible/low-stakes -> the default, announced with the
    override in the same breath (D2); no trusted preference
    and the choice is irreversible/outcome-defining -> ASK by
    voice through ask_fn (D3) — the answer is recorded as a
    preference fact in the same step, so the question is asked
    once; a stale trusted preference is re-verified before it
    is trusted again (D5 decay).

    `options` is a list (or a comma-separated string) of at
    least two options; `default` is the proposed option (the
    first option when not given); `ask_fn(question, option)
    -> bool | None` is the confirm-gate ask (injected in tests,
    request_confirmation in production) — True is a yes, False
    is a no, None is "could not ask" (no handler); an ask_fn
    that raises denies. At most ONE question per turn, never a
    chain. A "no" declines the proposal for this run only: the
    run proceeds with the other option and NOTHING is recorded
    (a no is not a stated preference).
    Correctness choices never reach this function (D4) — the
    caller decides taste-ness; this function only decides
    among valid options. Returns {"decision", "choice",
    "announcement", "recorded", "preference", "question",
    "reason"}; decision is "preference" | "default" |
    "asked" | "declined" | "ask_needed" | "error". Never
    raises."""
    try:
        learning = _taste()
        task = str(task or "").strip()
        if isinstance(options, str):
            raw = [o.strip() for o in options.split(",")]
        elif isinstance(options, (list, tuple)):
            raw = [str(o or "").strip() for o in options]
        else:
            raw = []
        seen: list[str] = []
        for option in raw:
            if option and option not in seen:
                seen.append(option)
        options = seen
        if not task:
            return {"decision": "error", "choice": None,
                    "announcement": "", "recorded": False,
                    "preference": None, "question": "",
                    "reason": "a taste choice needs a task"}
        if len(options) < 2:
            return {"decision": "error", "choice": None,
                    "announcement": "", "recorded": False,
                    "preference": None, "question": "",
                    "reason": ("a taste choice needs at least two "
                               "options")}
        default = str(default or "").strip()
        if default not in options:
            default = options[0]
        other = next(o for o in options if o != default)
        prefs = preferences if preferences is not None else \
            learning.get_preferences(playbook=playbook, today=today)
        trusted = learning.preference_for_task(
            task, preferences=prefs, trusted_only=True, today=today)
        if trusted is not None:
            preferred = str(trusted.get("preferred", "") or "")
            if preferred in options:
                return {"decision": "preference", "choice": preferred,
                        "announcement": (
                            f"Using {preferred}, as you prefer for "
                            f"{task}."),
                        "recorded": False, "preference": trusted,
                        "question": "", "reason": ""}
        stale = None
        for pref in prefs:
            if pref.get("stale") and pref.get("evidence", 0) >= \
                    learning.TASTE_TRUST_EVIDENCE:
                if learning.preference_for_task(
                        task, preferences=[pref], today=today) is not None:
                    stale = pref
                    break
        if reversible:
            note = ""
            if stale is not None and str(
                    stale.get("preferred", "") or "") in options:
                note = (f" You used to prefer "
                        f"{stale.get('preferred')} for {task} — say "
                        f"'use {stale.get('preferred')}' if that's "
                        f"still true.")
            return {"decision": "default", "choice": default,
                    "announcement": (
                        f"I'll use {default} for {task} — say 'use "
                        f"{other}' if you'd rather.{note}"),
                    "recorded": False,
                    "preference": stale if stale is not None else None,
                    "question": "", "reason": ""}
        # Irreversible / outcome-defining: ask (D3). The spoken
        # question names the options (no single right answer)
        # and proposes the default — the confirm gate answers
        # yes/no, so the proposal is the question.
        if stale is not None and str(
                stale.get("preferred", "") or "") in options:
            question = (
                f"There's no single right answer for {task} — "
                f"{' or '.join(options)} would all work. You used "
                f"to prefer {stale.get('preferred')} — still "
                f"true?")
            proposed = str(stale.get("preferred", ""))
        else:
            question = (
                f"There's no single right answer for {task} — "
                f"{' or '.join(options)} would all work. Use "
                f"{default}?")
            proposed = default
        if ask_fn is None:
            return {"decision": "ask_needed", "choice": None,
                    "announcement": "", "recorded": False,
                    "preference": stale if stale is not None else None,
                    "question": question,
                    "reason": ("no ask channel — the choice is "
                               "irreversible and no preference "
                               "covers it")}
        try:
            answer = ask_fn(question, proposed)
        except Exception:  # noqa: BLE001 — a broken ask denies
            answer = False
        if answer is None:
            return {"decision": "ask_needed", "choice": None,
                    "announcement": "", "recorded": False,
                    "preference": stale if stale is not None else None,
                    "question": question,
                    "reason": ("no confirmation handler — the "
                               "question could not be asked")}
        if answer:
            if stale is not None and proposed == str(
                    stale.get("preferred", "") or ""):
                confirmed = learning.confirm_preference(
                    stale["key"], today=today)
                return {"decision": "asked", "choice": proposed,
                        "announcement": (
                            f"Noted — still {proposed} for {task}."),
                        "recorded": bool(confirmed.get("confirmed")),
                        "preference": stale, "question": question,
                        "reason": ""}
            recorded = learning.record_preference(
                f"I prefer {proposed} over {other} for {task}.",
                source="learned:voice")
            return {"decision": "asked", "choice": proposed,
                    "announcement": (
                        f"Noted — {proposed} for {task} from now "
                        f"on."),
                    "recorded": bool(recorded.get("recorded")),
                    "preference": None, "question": question,
                    "reason": "" if recorded.get("recorded") else
                              str(recorded.get("reason", ""))}
        return {"decision": "declined",
                "choice": default if proposed != default else other,
                "announcement": (
                    f"OK — using "
                    f"{default if proposed != default else other} "
                    f"for {task} this time. Nothing recorded; say "
                    f"'use {proposed}' next time if that's the one "
                    f"you want."),
                "recorded": False, "preference": None,
                "question": question,
                "reason": ("the owner declined the proposal; a no "
                           "is not a stated preference")}
    except Exception as exc:  # noqa: BLE001 — a decision failure
        return {"decision": "error", "choice": None,
                "announcement": "", "recorded": False,
                "preference": None, "question": "",
                "reason": f"taste decision failed: {exc}"}
