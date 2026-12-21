"""Split of task_coordinator: tail funcs (default resolvers, typed turns)."""

from __future__ import annotations

# INTENTIONAL (skills split B43): handle_typed_turn formats receipts
# with format_receipt from the steps module.
from .task_coordinator_steps import format_receipt


def default_plan_names() -> list:
    """J9 playbook names from the persistent store, or [] on any failure."""
    try:
        from ..memory.playbook_store import load_playbook
        _warnings, playbook = load_playbook()
        return list(playbook.names())
    except Exception:  # noqa: BLE001 — resolver failure must not break sending
        return []


def default_routine_names() -> list:
    """Saved routine names from planner, or [] on any failure."""
    try:
        from .planner import get_routines  # Phase 3 B2-remainder: planner now in core/brain/; B1a-2 interim closed
        return [str(r.get("name", "")) for r in get_routines()
                if str(r.get("name", "")).strip()]
    except Exception:  # noqa: BLE001 — resolver failure must not break sending
        return []


def default_plan_steps(name: str):
    """Proven playbook steps for a name, or None."""
    try:
        from ..memory.playbook_store import load_playbook
        _warnings, playbook = load_playbook()
        lookup = playbook.reuse(name)
        if not lookup.get("ok"):
            return None
        return list(lookup.get("steps") or [])
    except Exception:  # noqa: BLE001 — resolver failure becomes a task failure
        return None


def default_routine_steps(name: str):
    """Routine actions for a name, or None."""
    try:
        from .planner import get_routines  # Phase 3 B2-remainder: planner now in core/brain/; B1a-2 interim closed
        from .planner_routines import routine_name_key
        wanted = routine_name_key(name)
        for routine in get_routines():
            if routine_name_key(routine.get("name", "")) == wanted:
                return list(routine.get("actions", []) or [])
        return None
    except Exception:  # noqa: BLE001 — resolver failure becomes a task failure
        return None


def _typed_turn_brain_id(session) -> str | None:
    """Brain id for a typed turn's live brain, or None when unknown.

    Reads the GUI session's engine (gui/window_brain.py
    BrainMixin._brain_engine: gemini/local) through the capability
    contract's engine map. ANY failure — no session, no engine method,
    unknown engine — yields None, never a guessed brain: an unknown
    brain claims no capability (see brain_capabilities). This lookup
    must never break the turn, so it is fully guarded here as well as
    by the GUI hook's own try/except.
    """
    try:
        engine = session._brain_engine()
    except Exception:  # noqa: BLE001 — engine lookup failure is unknown
        return None
    try:
        from .. import brain_capabilities as _bc
        contract = _bc.contract_for_engine(engine)
    except Exception:  # noqa: BLE001 — contract failure is unknown
        return None
    return contract.brain_id if contract is not None else None


def _default_ledger():
    """Production ledger (app data dir), or None when it cannot be built.

    Ledger failure must never break a turn, so any failure here
    yields None and the coordinator runs in-memory-only.
    """
    try:
        from .task_ledger import TaskLedger
        return TaskLedger()
    except Exception:  # noqa: BLE001 — ledger failure is in-memory-only
        return None


def list_interrupted_tasks(session=None, ledger=None) -> list:
    """Interrupted tasks as summaries, for startup recovery.

    The consumer path the GUI (or any session caller) uses on
    startup: interrupted = stored state running or paused, with
    what completed, what remains, and whether the remainder is
    all pure reads (the only case that MAY auto-resume).
    Resolution: explicit ledger > the session coordinator's
    ledger > the default production ledger. ANY failure yields
    [] — a recovery query never breaks startup. No GUI page is
    built here (shell surfaces wait for the owner's own UI
    changes); this callable path + its test are the deliverable.
    """
    resolved = ledger
    if resolved is None and session is not None:
        coord = getattr(session, "_task_coordinator", None)
        resolved = getattr(coord, "_ledger", None) if coord is not None else None
    if resolved is None:
        resolved = _default_ledger()
    if resolved is None:
        return []
    try:
        return resolved.list_interrupted()
    except Exception:  # noqa: BLE001 — recovery query failure is an empty list
        return []


def _companion_second_opinion_brains():
    """(brain_a, brain_b) callables from the companion pair, else None.

    Companion sessions (2026-11-05): the construction-site reader
    for the live session holder's pair. The holder's pair is two
    SESSIONS; the coordinator takes two CALLABLES, so the pair is
    converted here through the EXISTING factory
    (second_opinion_from_sessions) — no factory change. Lazy
    imports (B12 pattern) and guarded — any failure reads as no
    pair and the check stays OFF exactly as before. The callables
    are supplied at coordinator construction; a stashed
    coordinator whose brains are None is refreshed by
    _fill_second_opinion_brains.
    """
    try:
        from ..config import config as _config
        if str(getattr(_config, "brain_engine", "") or "").strip().lower() == "local":
            return None
        from ..funnel import kill_chain as _kc
        if _kc.brain_frozen():
            return None
    except Exception:
        return None
    try:
        from . import companion_sessions as _cs
        pair = _cs.companion_pair()
        if pair is None:
            return None
        from ..w8_wiring_opinion import second_opinion_from_sessions
        return second_opinion_from_sessions(pair[0], pair[1])
    except Exception:  # noqa: BLE001 — no pair, check stays OFF
        return None


def _default_playbook():
    """The session's shared playbook store, or None on any failure.

    B17 (learning across tasks): the production coordinator
    writes its lessons into the shared store (the same store
    run_goal's callers already pass in). Lazy import, guarded
    — any failure reads as no playbook, and the completion
    path writes no lesson, exactly as before.
    """
    try:
        from . import goal_client_supply as _supply
        return _supply.shared_playbook()
    except Exception:  # noqa: BLE001 — no playbook, no lesson write
        return None


def _default_coordinator(*, ledger=None, executor=None):
    """The ONE production TurnCoordinator construction site.

    Companion sessions (2026-11-05): default ledger (durable —
    a drop leaves a resumable record) + the companion pair
    when both legs are real (else None — the second-opinion
    check stays OFF exactly as before). Both the typed path
    (handle_typed_turn below) and the voice path
    (planner.run_routine_as_task, Fix 9) build their
    coordinator HERE, so the holder's pair is converted to
    brains in exactly one place. The plumbing-blocker pin
    (tests/test_second_opinion_plumbing_blocker.py) counts
    one supplying TurnCoordinator( call, in this module —
    a second construction site passing
    second_opinion_brains anywhere else in core/brain or
    gui fails it. An explicit ledger keeps its meaning (a
    caller-supplied ledger is adopted; None means the
    default production ledger); an explicit executor is
    for tests only — production callers pass none and get
    the funnel.
    """
    # INTENTIONAL (skills split B43): the composed
    # TurnCoordinator is resolved through the facade module
    # object at call time (B12 pattern) so no impl->facade
    # module-level import is needed and the facade stays
    # importable first.
    from . import task_coordinator as _tc_mod
    return _tc_mod.TurnCoordinator(
        executor=executor,
        ledger=ledger if ledger is not None else _default_ledger(),
        second_opinion_brains=_companion_second_opinion_brains(),
        # B17: the shared playbook — the completion path writes
        # its lessons here (same store run_goal's callers pass).
        playbook=_default_playbook())


def _fill_second_opinion_brains(coord) -> bool:
    """Refresh a stashed coordinator whose brains are None.

    Companion sessions (2026-11-05): closes the first-turn race —
    a coordinator stashed before the local preload finished would
    otherwise leave the check OFF for the whole session. Validates
    the pair shape (tuple, length 2, both callable) before
    assigning, and never overwrites brains the coordinator already
    has (the caller checks that). Returns True when filled.
    """
    try:
        brains = _companion_second_opinion_brains()
        if brains is None:
            return False
        if not isinstance(brains, tuple) or len(brains) != 2:
            return False
        if not callable(brains[0]) or not callable(brains[1]):
            return False
        coord._second_opinion_brains = brains
        return True
    except Exception:  # noqa: BLE001 — refresh failure leaves OFF
        return False


# -- live-coordinator holder (10e, Wave 3 load-bearing fix-up) ----------
# One reference, behind a lock: the coordinator currently running
# (or paused at a step boundary on) a task. run_task notes itself
# on entry and clears itself on every exit; a voice turn consults
# it through live_coordinator() because voice brain turns hold no
# reference to the GUI session's stashed coordinator — and a
# routine's coordinator is a per-call local (run_routine_as_task
# builds one via _default_coordinator and keeps it nowhere), so
# without this holder a spoken mid-task correction would have no
# running task to consult at all. One live coordinator at a time
# (the app runs one task at a time); a newer run replaces an
# older one, and a clear only clears the coordinator that set it.
# A pause does NOT clear: a paused task is still the task the
# user is in, and its remaining steps are still re-plannable.
# This is a holder, not a subsystem: no thread, no queue, no
# scheduling — the coordinator itself is the owner.
import threading as _threading

_LIVE_LOCK = _threading.Lock()
_LIVE_COORDINATOR = None


def note_live_coordinator(coord) -> None:
    """Mark this coordinator live (called on run_task entry)."""
    global _LIVE_COORDINATOR
    with _LIVE_LOCK:
        _LIVE_COORDINATOR = coord


def clear_live_coordinator(coord) -> None:
    """Clear the live mark, but only for the coordinator that set
    it — a stale clear never wipes a newer live run."""
    global _LIVE_COORDINATOR
    with _LIVE_LOCK:
        if _LIVE_COORDINATOR is coord:
            _LIVE_COORDINATOR = None


def live_coordinator():
    """The coordinator currently running (or paused on) a task,
    or None when no task is live."""
    with _LIVE_LOCK:
        return _LIVE_COORDINATOR


def _substitute_in_step(step, rejected, preferred):
    """A StepDef with `rejected` replaced by `preferred` in its
    string args and label, or None when the step never names the
    rejected text. Verbatim only (case-insensitive match, the
    rest of the string preserved) — never a guess. The step is
    rebuilt (dataclasses.replace), never mutated in place: the
    executor already holds the in-flight step's object, and
    run_task reads the list entry fresh on its next iteration,
    so a replaced entry is visible to the next step and invisible
    to the one already running."""
    from dataclasses import replace as _replace
    changed = False
    new_args = {}
    for key, value in dict(step.args or {}).items():
        if isinstance(value, str) and rejected.lower() in value.lower():
            new_value = value
            start = 0
            lowered = value.lower()
            needle = rejected.lower()
            while True:
                at = lowered.find(needle, start)
                if at < 0:
                    break
                new_value = (new_value[:at] + preferred
                             + new_value[at + len(rejected):])
                lowered = new_value.lower()
                start = at + len(preferred)
            new_args[key] = new_value
            changed = True
        else:
            new_args[key] = value
    new_label = step.label
    if isinstance(new_label, str) and rejected.lower() in new_label.lower():
        lowered = new_label.lower()
        needle = rejected.lower()
        start = 0
        while True:
            at = lowered.find(needle, start)
            if at < 0:
                break
            new_label = (new_label[:at] + preferred
                         + new_label[at + len(rejected):])
            lowered = new_label.lower()
            start = at + len(preferred)
        changed = True
    if not changed:
        return None
    return _replace(step, args=new_args, label=new_label)


def check_mid_task_correction(coordinator, text):
    """(consumed, message): a mid-task utterance against the live run.

    10e (Wave 3 load-bearing fix-up): the correction hook's
    turn-loop entry. The caller passes the coordinator that owns
    the live task (the typed path's stashed coordinator, or
    live_coordinator() for a voice turn) and the user's words.
    No live task -> (False, None): the turn is not a correction,
    it flows on unchanged. A "stop" -> (False, None) too: the
    running task's own stop path owns it. A correction or a
    retraction -> (True, message): the correction is captured
    through handle_mid_task_utterance (durable half: playbook
    note + preference fact), and when it parses a replacement
    the remaining steps are re-planned by verbatim substitution
    — only steps AFTER the one currently running (a running
    task's step at the index is in-flight; a paused task's step
    at the index is still pending, so it IS re-plannable). A
    correction that names no remaining step is recorded only,
    and the message says so — never a claimed re-plan. Never
    raises; a hook failure is (False, None), never a broken turn.
    """
    try:
        if coordinator is None:
            return False, None
        task = coordinator.live_task()
        if task is None:
            return False, None
        playbook = getattr(coordinator, "_playbook", None)
        if playbook is None:
            try:
                from ..memory.playbook_store import load_playbook
                _notes, playbook = load_playbook()
            except Exception:  # noqa: BLE001 — no playbook, no record
                playbook = None
        from .task_correction import handle_mid_task_utterance
        outcome = handle_mid_task_utterance(
            playbook, task_name=task.title, text=text)
        kind = outcome.get("kind")
        if kind not in ("correction", "retract"):
            return False, None
        if kind == "retract":
            # A retraction records the retraction and writes no
            # preference fact — the caller does nothing but the
            # record (10e §3.3); no step is un-substituted (the
            # original text lives in the preference fact, and
            # guessing the reverse substitution would be a lie).
            if outcome.get("retracted"):
                return True, ("Noted — the correction on '%s' is "
                              "retracted; the original steps stand."
                              % task.title)
            return True, ("I couldn't record that retraction (%s)."
                          % (outcome.get("reason") or "no reason given"))
        # Correction: the durable half is recorded (or refused
        # with a reason); the re-plan is the verbatim
        # substitution below, and only what it actually changed.
        if not outcome.get("recorded"):
            return True, ("I couldn't record that correction (%s)."
                          % (outcome.get("reason") or "no reason given"))
        replacement = outcome.get("replacement")
        replanned = 0
        if replacement:
            preferred, rejected = replacement
            start = task._index + 1 if task.state == "running" \
                else task._index
            for i in range(start, len(task.steps)):
                new_step = _substitute_in_step(
                    task.steps[i], rejected, preferred)
                if new_step is not None:
                    task.steps[i] = new_step
                    replanned += 1
            if replanned:
                # Persist the re-plan to the ledger NOW: a
                # funnel resume rebuilds from the record, not
                # from this in-memory task, so an un-written
                # substitution would be lost on resume. Best
                # effort — the recorded preference fact still
                # steers the next run even if the write fails.
                try:
                    coordinator._ledger_write(task)
                except Exception:  # noqa: BLE001 — write failure is not fatal
                    pass
        if replanned:
            return True, ("Noted — from here on '%s' uses '%s' "
                          "instead of '%s' (%d remaining step%s "
                          "updated)."
                          % (task.title, replacement[0], replacement[1],
                             replanned, "" if replanned == 1 else "s"))
        if replacement:
            return True, ("Noted — '%s' now prefers '%s' over '%s', "
                          "but no remaining step names '%s', so "
                          "nothing was re-planned; the preference "
                          "applies to the next run."
                          % (task.title, replacement[0], replacement[1],
                             replacement[1]))
        return True, ("Noted the correction on '%s' — it will steer "
                      "the next run." % task.title)
    except Exception:  # noqa: BLE001 — the hook never breaks a turn
        return False, None


def handle_typed_turn(session, text: str, *, coordinator=None,
                      plan_names=None, routine_names=None,                      plan_steps_for=None, routine_steps_for=None,
                      ledger=None, plan_hook=None) -> bool:
    """Session-handler-level entry: True when the coordinator handled the turn.

    The GUI calls this from ``_send_typed_message`` after the
    submit ack and before the live send. A coordinator-handled
    turn posts its receipt through the session's system-message
    path and the caller must NOT also send it live. Any other
    turn returns False and the existing path runs unchanged. The
    coordinator is stashed on the session so pause/resume/cancel
    address the same task registry across turns.
    """
    coord = coordinator
    if coord is None:
        coord = getattr(session, "_task_coordinator", None)
        if coord is None:
            # Fix 9: the coordinator comes from the one
            # shared construction site (_default_coordinator
            # above) — default ledger (guarded: ledger
            # failure runs in-memory-only) + the companion
            # pair when both legs are real (else None — the
            # check stays OFF exactly as before, default-on
            # preserved per the owner ruling when the pair
            # exists). An explicitly passed coordinator keeps
            # its own ledger (or none).
            coord = _default_coordinator(ledger=ledger)
            try:
                session._task_coordinator = coord
            except Exception:  # noqa: BLE001 — stash failure is harmless
                pass
        elif getattr(coord, "_second_opinion_brains", None) is None:
            # Companion sessions (2026-11-05): this coordinator was
            # stashed before the pair was ready (the local preload
            # takes seconds). Refresh it once the pair exists —
            # never overwrite brains it already has, and never
            # touch an explicitly passed coordinator.
            _fill_second_opinion_brains(coord)
    # 10e (Wave 3 load-bearing fix-up): a mid-task correction
    # ("no, open it in Word, not Notepad") is captured before
    # the turn is classified — the live run's remaining steps
    # are re-planned by verbatim substitution, and the turn is
    # consumed. Anything that is not a correction (including a
    # stop, which the running task's own stop path owns) flows
    # on to handle_turn unchanged.
    consumed, correction_message = check_mid_task_correction(
        coord, text)
    if consumed:
        post = getattr(session, "_add_system", None)
        if post is not None and correction_message:
            try:
                post(correction_message)
            except Exception:  # noqa: BLE001 — posting never breaks a turn
                pass
        try:
            from ..audit_chain import flush as _audit_flush

            _audit_flush(force=True)
        except Exception:  # noqa: BLE001 — flush never breaks a turn
            pass
        return True
    if plan_names is None:
        plan_names = default_plan_names()
    if routine_names is None:
        routine_names = default_routine_names()
    if plan_steps_for is None:
        plan_steps_for = default_plan_steps
    if routine_steps_for is None:
        routine_steps_for = default_routine_steps
    result = coord.handle_turn(
        text, plan_names=plan_names, routine_names=routine_names,
        plan_steps_for=plan_steps_for, routine_steps_for=routine_steps_for,
        brain_id=_typed_turn_brain_id(session), plan_hook=plan_hook)
    if not result["handled"]:
        return False
    receipt = result["receipt"]
    post = getattr(session, "_add_system", None)
    if post is not None:
        try:
            if receipt is not None:
                post(format_receipt(receipt))
            elif result["error"]:
                post(f"Couldn't run {result['classification'].kind} "
                     f"{result['classification'].name!r}: {result['error']}")
        except Exception:  # noqa: BLE001 — posting never breaks the turn
            pass
    # 10g (F1): turn-end durability point — a coordinator-handled
    # typed turn is a complete turn, so the audit chain lands on
    # disk now (write-through + the 5 s background thread cover
    # the rest). Best-effort: a flush failure never breaks a turn.
    try:
        from ..audit_chain import flush as _audit_flush

        _audit_flush(force=True)
    except Exception:  # noqa: BLE001 — flush never breaks a turn
        pass
    return True
