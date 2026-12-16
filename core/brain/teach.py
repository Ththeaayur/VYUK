"""Wave 8 (v5.63) — Teach mode (A8 #1).

Demonstrate once -> she records, generalises, replays with
per-step verification.

HARD RULES, enforced by construction and tested in
test_v563_teach_secondopinion_feed.py:

* Replay executes ONLY through an injected executor callable.
  This module never calls a tool, a brain, or the registry
  directly, and it declares no new tool. The executor is the
  funnel: every replay step goes through it, and nothing else
  in this module can cause an effect.
* Every replay step is verified BEFORE the next step runs.
  A failed verification halts the replay at that step with a
  plain-words reason. There is no silent skip and no faked
  success: a halted replay reports status ``"halted"`` and the
  number of steps actually completed.
* Generalisation is conservative. A taught sequence replays
  only on inputs matching its recorded pattern: every
  ``{placeholder}`` in a step's arguments must be declared in
  ``pattern`` as a full-match regular expression, and every
  replay input for that placeholder must full-match it.
  Anything else is refused BEFORE any step executes, with a
  reason naming the offending input and the pattern it missed.
  Non-placeholder argument values are fixed: they replay
  exactly as recorded, never generalised.
* No new dependencies (stdlib only), no weights, no
  telemetry, no lifelog, no third-party material — so no
  third-party licence is involved in this module at all.

Versioned string introduced by this module (pre-pinned for
the 5.63.0 assembly; core/version.py is NOT touched here and
still reads 5.62.0 until the coordinator assembles the wave):
``VERSION = "5.63.0"``.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field

VERSION = "5.63.0"

__all__ = [
    "VERSION",
    "TaughtStep",
    "TaughtSequence",
    "ReplayResult",
    "live_chain",
    "profile_builder",
    "stl_bounds",
    "record",
    "verify_result",
    "substitute",
]


# ---------------------------------------------------------------------------
# Verification specs (serialisable dicts, so a taught sequence can be
# stored and reloaded without pickling callables).
# ---------------------------------------------------------------------------
#   {"kind": "ok"}
#       The executor result must be a dict with a truthy "ok" entry.
#   {"kind": "field_equals", "field": <name>, "value": <value>}
#       result[field] must equal value.
#   {"kind": "field_contains", "field": <name>, "substring": <text>}
#       result[field] must be a string containing substring.
# ---------------------------------------------------------------------------

_VERIFY_KINDS = ("ok", "field_equals", "field_contains")


def _result_detail(result):
    parts = []
    for key in ("reason", "error"):
        value = result.get(key)
        if isinstance(value, str) and value.strip():
            parts.append(value.strip())
    for key in ("problems", "mismatches", "missing"):
        value = result.get(key)
        if isinstance(value, (list, tuple)) and value:
            parts.append("; ".join(str(item) for item in value))
    detail = "; ".join(parts)
    return detail[:600]


def verify_result(spec, result):
    """Check one executor result against one verification spec.

    Returns ``(passed, reason)``; ``reason`` is "" when passed and a
    plain-words explanation otherwise. A non-dict result, an unknown
    spec kind, or a malformed spec all FAIL — never pass silently.
    """
    if not isinstance(spec, dict) or spec.get("kind") not in _VERIFY_KINDS:
        return False, "the step's verification check itself is malformed, so it cannot pass"
    if not isinstance(result, dict):
        return False, "the step did not return a usable result to check"
    kind = spec["kind"]
    if kind == "ok":
        if result.get("ok"):
            return True, ""
        detail = _result_detail(result)
        return False, ("the step did not report success"
                       + (f": {detail}" if detail else ""))
    field_name = spec.get("field")
    if not isinstance(field_name, str) or not field_name:
        return False, "the step's verification check names no field to check"
    if field_name not in result:
        return False, f"the step's result has no field named {field_name!r} to check"
    value = result[field_name]
    if kind == "field_equals":
        if value == spec.get("value"):
            return True, ""
        detail = _result_detail(result)
        return False, (
            f"the step's {field_name} was {value!r}, "
            f"not the expected {spec.get('value')!r}"
            + (f": {detail}" if detail else "")
        )
    # field_contains
    substring = spec.get("substring")
    if not isinstance(value, str) or not isinstance(substring, str):
        return False, f"the step's {field_name} is not text that can be checked"
    if substring in value:
        return True, ""
    return False, f"the step's {field_name} did not contain {substring!r}"


_PLACEHOLDER_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _placeholders_in(value):
    """Placeholder names occurring in a step-argument value tree."""
    found = set()
    if isinstance(value, str):
        found.update(_PLACEHOLDER_RE.findall(value))
    elif isinstance(value, dict):
        for key, item in value.items():
            found.update(_placeholders_in(key))
            found.update(_placeholders_in(item))
    elif isinstance(value, (list, tuple)):
        for item in value:
            found.update(_placeholders_in(item))
    return found


def _substitute_value(value, inputs):
    if isinstance(value, str):
        def _replace(match):
            name = match.group(1)
            return str(inputs[name]) if name in inputs else match.group(0)
        return _PLACEHOLDER_RE.sub(_replace, value)
    if isinstance(value, dict):
        return {_substitute_value(k, inputs): _substitute_value(v, inputs)
                for k, v in value.items()}
    if isinstance(value, list):
        return [_substitute_value(v, inputs) for v in value]
    if isinstance(value, tuple):
        return tuple(_substitute_value(v, inputs) for v in value)
    return value


def substitute(args, inputs):
    """Return ``args`` with every ``{placeholder}`` replaced from ``inputs``."""
    if not isinstance(args, dict):
        raise ValueError("step arguments must be a dict")
    return _substitute_value(args, inputs)


@dataclass(frozen=True)
class TaughtStep:
    """One recorded step: an existing tool name, its arguments, and
    the verification spec its executor result must satisfy."""

    tool: str
    args: dict = field(default_factory=dict)
    verify: dict = field(default_factory=lambda: {"kind": "ok"})

    def __post_init__(self):
        if not isinstance(self.tool, str) or not self.tool:
            raise ValueError("a taught step needs a non-empty tool name")
        if not isinstance(self.args, dict):
            raise ValueError("a taught step's arguments must be a dict")
        if not isinstance(self.verify, dict):
            raise ValueError("a taught step's verification spec must be a dict")

    def placeholders(self):
        return _placeholders_in(self.args)

    def instantiated(self, inputs):
        return TaughtStep(
            tool=self.tool,
            args=substitute(self.args, inputs),
            verify=dict(self.verify),
        )

    def to_dict(self):
        return {"tool": self.tool, "args": self.args, "verify": self.verify}

    @classmethod
    def from_dict(cls, data):
        if not isinstance(data, dict):
            raise ValueError(
                "each taught step must be an object with a 'tool' "
                "field naming an existing tool, an 'args' object "
                "with its arguments, and a 'verify' object with "
                "the check")
        tool = data.get("tool")
        if not isinstance(tool, str) or not tool.strip():
            raise ValueError(
                "each taught step needs a 'tool' field naming an "
                "existing tool, plus an 'args' object with its "
                "arguments and a 'verify' object with the check")
        args = data.get("args")
        if args is None:
            args = {}
        if not isinstance(args, dict):
            raise ValueError(
                "a taught step's 'args' field must be an object "
                "with the tool's arguments")
        verify = data.get("verify")
        if verify is None:
            verify = {"kind": "ok"}
        if not isinstance(verify, dict):
            raise ValueError(
                "a taught step's 'verify' field must be an object "
                "with the check, for example {'kind': 'ok'}")
        return cls(tool=tool, args=dict(args), verify=dict(verify))


@dataclass(frozen=True)
class TaughtSequence:
    """A recorded, conservatively generalised sequence.

    ``pattern`` maps each placeholder name used in the steps to a
    regular-expression string. Replay inputs must full-match their
    pattern; the pattern is deliberately tight (full-match, not
    search), so a near-miss input refuses instead of replaying
    against the wrong thing.
    """

    name: str
    steps: tuple
    pattern: dict = field(default_factory=dict)

    def __post_init__(self):
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("a taught sequence needs a non-empty name")
        if not self.steps:
            raise ValueError("a taught sequence needs at least one step")
        steps = tuple(
            s if isinstance(s, TaughtStep) else TaughtStep.from_dict(s)
            for s in self.steps
        )
        object.__setattr__(self, "steps", steps)
        if not isinstance(self.pattern, dict):
            raise ValueError("a taught sequence's pattern must be a dict")
        used = set()
        for step in steps:
            used.update(step.placeholders())
        declared = set(self.pattern)
        if used - declared:
            raise ValueError(
                "placeholders used but not declared in the pattern: "
                + ", ".join(sorted(used - declared))
            )
        if declared - used:
            raise ValueError(
                "pattern entries declared but never used in any step: "
                + ", ".join(sorted(declared - used))
            )
        for param, regex in self.pattern.items():
            try:
                re.compile(regex)
            except re.error as exc:
                raise ValueError(
                    f"pattern for {param!r} is not a valid pattern: {exc}"
                ) from exc

    def match_inputs(self, inputs):
        """Return ``(ok, reason)`` for a replay-input dict.

        ``ok`` is False (with a plain-words reason naming the input
        and the pattern) when an input is missing or fails its
        pattern. Extra inputs are ignored: they match nothing and
        change nothing.
        """
        if not isinstance(inputs, dict):
            return False, "replay inputs must be a dict of named values"
        for param, regex in self.pattern.items():
            if param not in inputs:
                return False, (
                    f"replay refused: input {param!r} is missing — "
                    f"this taught sequence only replays when every "
                    f"recorded input is supplied"
                )
            value = str(inputs[param])
            if re.fullmatch(regex, value) is None:
                return False, (
                    f"replay refused: input {param!r} was {value!r}, "
                    f"which does not match the recorded pattern "
                    f"{regex!r} — this sequence only replays on "
                    f"inputs matching what was demonstrated"
                )
        return True, ""

    def to_dict(self):
        return {
            "name": self.name,
            "pattern": dict(self.pattern),
            "steps": [s.to_dict() for s in self.steps],
        }

    @classmethod
    def from_dict(cls, data):
        if not isinstance(data, dict):
            raise ValueError("a taught sequence record must be a dict")
        return cls(
            name=data["name"],
            steps=[TaughtStep.from_dict(s) for s in data.get("steps") or []],
            pattern=dict(data.get("pattern") or {}),
        )


def record(name, raw_steps, pattern=None):
    """Record a demonstration as a :class:`TaughtSequence`.

    ``raw_steps`` is a list of ``TaughtStep`` objects or of dicts
    with ``tool`` / ``args`` / ``verify`` keys. Recording performs
    no effects and calls no executor — it only stores what was
    demonstrated, plus the conservative pattern it may replay on.
    """
    steps = [
        s if isinstance(s, TaughtStep) else TaughtStep.from_dict(s)
        for s in raw_steps
    ]
    return TaughtSequence(name=name, steps=tuple(steps),
                          pattern=dict(pattern or {}))


@dataclass
class ReplayResult:
    """The outcome of one replay. ``status`` is exactly one of:

    * ``"completed"`` — every step ran and verified.
    * ``"halted"`` — a step failed or its verification failed;
      no later step ran. ``reason`` says which step and why.
    * ``"refused"`` — inputs did not match the recorded pattern
      (or a tool was unknown); no step ran at all.
    """

    status: str
    steps_completed: int
    reason: str = ""
    step_results: list = field(default_factory=list)

    @property
    def ok(self):
        return self.status == "completed"


def replay(sequence, executor, inputs, available_tools=None):
    """Replay ``sequence`` through the injected ``executor`` only.

    ``executor(tool, args)`` must return a dict (with an ``"ok"``
    entry for the default check). When ``available_tools`` is given,
    a step naming a tool outside it is refused before anything
    runs; the executor's own tool set is otherwise authoritative
    and its failure halts the replay honestly.

    Every step is verified before the next runs. A failed step
    halts the replay: later steps never execute, and the result
    never claims success for work that did not verify.
    """
    if not isinstance(sequence, TaughtSequence):
        raise ValueError("replay needs a TaughtSequence")
    if not callable(executor):
        raise ValueError("replay needs an injected executor callable")
    inputs = inputs or {}
    ok, reason = sequence.match_inputs(inputs)
    if not ok:
        return ReplayResult(status="refused", steps_completed=0, reason=reason)
    if available_tools is not None:
        known = set(available_tools)
        for index, step in enumerate(sequence.steps, start=1):
            if step.tool not in known:
                return ReplayResult(
                    status="refused", steps_completed=0,
                    reason=(
                        f"replay refused: step {index} names tool "
                        f"{step.tool!r}, which is not an existing tool "
                        f"this replay may use — taught sequences replay "
                        f"only through existing tools"
                    ),
                )
    results = []
    for index, step in enumerate(sequence.steps, start=1):
        concrete = step.instantiated(inputs)
        try:
            outcome = executor(concrete.tool, concrete.args)
        except Exception as exc:  # noqa: BLE001 - any executor failure halts
            return ReplayResult(
                status="halted", steps_completed=index - 1,
                reason=(
                    f"replay stopped at step {index} ({step.tool}): "
                    f"the step raised an error ({exc}) — no later step ran"
                ),
                step_results=results,
            )
        passed, why = verify_result(step.verify, outcome)
        results.append({"step": index, "tool": step.tool,
                        "verified": passed, "reason": why})
        if not passed:
            return ReplayResult(
                status="halted", steps_completed=index - 1,
                reason=(
                    f"replay stopped at step {index} ({step.tool}): "
                    f"{why} — no later step ran"
                ),
                step_results=results,
            )
    return ReplayResult(status="completed",
                        steps_completed=len(sequence.steps),
                        reason="", step_results=results)


# ---------------------------------------------------------------------------
# Live-built chains (Phase 9b, plan §4g).
#
# ``replay()`` runs a FIXED recorded sequence. A game turn cannot be
# recorded in advance — the next step depends on what the last
# observe step SAW — so the chain is built live, one step at a
# time, by a STEP BUILDER the caller supplies. ``live_chain()``
# reuses replay()'s semantics exactly (same verify-before-next,
# same halt-on-failure, same ReplayResult evidence) with a
# different input: a builder instead of a fixed sequence.
#
# A step is DATA, never a callable smuggled into the chain:
#   {"tool": <name>, "args": {...}, "verify": {...},
#    "store_as": <state key>}          — an effectful step: run
#       through the injected executor (the funnel), verified
#       before the next step is built.
#   {"read": <name>, "args": {...}, "verify": {...},
#    "store_as": <state key>}          — a read-only step: resolved
#       by name through the DRIVER-owned ``reads`` table (reads
#       have no effect, so they need no funnel gate; the capture
#       guard runs first inside the read itself).
#   {"halt": "<plain-words reason>"}  — the builder's way of
#       refusing to build a next step (no provably-safe move, an
#       ambiguous board): the chain halts with that reason and no
#       step runs. A guess is never built as a step.
#   None                              — the builder ends the chain
#       cleanly (status "completed").
# An optional "detail" string on a step is carried into the
# step result, so the transcript can say what the step did in
# words ("clicked (512, 384); cell (3,4) covered -> 2").
#
# ``builder(state)`` is called before EVERY step and sees the
# state updated from every verified step's ``store_as`` result —
# that is how state passes between steps. A step that fails its
# verification, a builder that raises, a ``stop_check()`` trip,
# or the ``max_steps`` safety bound halts the chain: no later
# step runs, and the ReplayResult carries the reason and the
# per-step evidence (attempted vs verified, with per-step ms).
# ---------------------------------------------------------------------------

def live_chain(builder, executor, state, *, reads=None,
               available_tools=None, stop_check=None, max_steps=100):
    """Run a live-built chain through the injected executor.

    ``builder(state)`` returns the next step dict (or None to end
    the chain cleanly, or ``{"halt": reason}`` to refuse the next
    step). Each step is verified with ``verify_result`` BEFORE the
    next step is built. A failed step, a builder-raised error, a
    ``stop_check()`` trip, or the step bound halts the chain with
    a ``ReplayResult`` (status "halted", steps_completed, reason,
    step_results) — no later step runs. A step naming a tool
    outside ``available_tools`` (when given) is refused before
    anything runs. The executor is the ONLY path to an effect;
    reads resolve through the driver's ``reads`` table, never as
    callables. Game-agnostic: any later multi-tool chain reuses
    this runner with its own builder and reads.
    """
    if not callable(builder):
        raise ValueError("live_chain needs a step-builder callable")
    if not callable(executor):
        raise ValueError("live_chain needs an injected executor callable")
    if not isinstance(state, dict):
        raise ValueError("live_chain needs the chain state as a dict")
    reads = reads or {}
    if not isinstance(reads, dict):
        raise ValueError("live_chain reads must be a table of named reads")
    try:
        max_steps = int(max_steps)
    except (TypeError, ValueError):
        raise ValueError("live_chain max_steps must be an integer")
    if max_steps < 1:
        raise ValueError("live_chain max_steps must be at least 1")
    known_tools = None if available_tools is None else set(available_tools)
    results = []
    steps = 0
    while True:
        if stop_check is not None:
            try:
                stopped = bool(stop_check())
            except Exception as exc:  # noqa: BLE001 — a broken
                # stop check fails closed: the chain halts rather
                # than run on without a working stop.
                return ReplayResult(
                    status="halted", steps_completed=steps,
                    reason=(
                        "the chain's stop check failed "
                        f"({exc}) — the chain halted rather than "
                        "run on without a working stop"),
                    step_results=results)
            if stopped:
                return ReplayResult(
                    status="halted", steps_completed=steps,
                    reason="stopped by the user — no further step ran",
                    step_results=results)
        if steps >= max_steps:
            return ReplayResult(
                status="halted", steps_completed=steps,
                reason=(
                    f"the chain hit its {max_steps}-step safety "
                    "bound — no later step ran"),
                step_results=results)
        try:
            step = builder(state)
        except Exception as exc:  # noqa: BLE001 — any builder
            # failure halts, exactly like a failed step.
            return ReplayResult(
                status="halted", steps_completed=steps,
                reason=(
                    "the chain could not build its next step "
                    f"({exc}) — no later step ran"),
                step_results=results)
        if step is None:
            return ReplayResult(status="completed",
                                steps_completed=steps,
                                reason="", step_results=results)
        if not isinstance(step, dict):
            return ReplayResult(
                status="halted", steps_completed=steps,
                reason=(
                    "the chain built a step that is not a step "
                    "record — no later step ran"),
                step_results=results)
        if "halt" in step:
            return ReplayResult(
                status="halted", steps_completed=steps,
                reason=str(step.get("halt") or "the chain halted"),
                step_results=results)
        steps += 1
        args = step.get("args") or {}
        if not isinstance(args, dict):
            return ReplayResult(
                status="halted", steps_completed=steps - 1,
                reason=(
                    f"the chain stopped at step {steps}: the step's "
                    "arguments are not a dict — no later step ran"),
                step_results=results)
        verify = step.get("verify") or {"kind": "ok"}
        if "tool" in step:
            kind = "tool"
            name = step["tool"]
            if not isinstance(name, str) or not name:
                return ReplayResult(
                    status="halted", steps_completed=steps - 1,
                    reason=(
                        f"the chain stopped at step {steps}: the "
                        "step names no tool — no later step ran"),
                    step_results=results)
            if known_tools is not None and name not in known_tools:
                return ReplayResult(
                    status="refused", steps_completed=steps - 1,
                    reason=(
                        "the chain refused: step "
                        f"{steps} names tool {name!r}, which is not "
                        "an existing tool this chain may use — "
                        "chains run only through existing tools"),
                    step_results=results)
            started = time.monotonic()
            try:
                outcome = executor(name, args)
            except Exception as exc:  # noqa: BLE001 — any
                # executor failure halts, exactly like replay().
                return ReplayResult(
                    status="halted", steps_completed=steps - 1,
                    reason=(
                        f"the chain stopped at step {steps} "
                        f"({name}): the step raised an error "
                        f"({exc}) — no later step ran"),
                    step_results=results)
            ms = (time.monotonic() - started) * 1000.0
        elif "read" in step:
            kind = "read"
            name = step["read"]
            if not isinstance(name, str) or not name:
                return ReplayResult(
                    status="halted", steps_completed=steps - 1,
                    reason=(
                        f"the chain stopped at step {steps}: the "
                        "step names no read — no later step ran"),
                    step_results=results)
            if name not in reads:
                return ReplayResult(
                    status="halted", steps_completed=steps - 1,
                    reason=(
                        f"the chain stopped at step {steps}: the "
                        f"read table has no read named {name!r} — "
                        "no later step ran"),
                    step_results=results)
            started = time.monotonic()
            try:
                outcome = reads[name](args)
            except Exception as exc:  # noqa: BLE001 — a read that
                # raises is a failed read, not a crash.
                return ReplayResult(
                    status="halted", steps_completed=steps - 1,
                    reason=(
                        f"the chain stopped at step {steps} "
                        f"(read {name}): the read raised an error "
                        f"({exc}) — no later step ran"),
                    step_results=results)
            ms = (time.monotonic() - started) * 1000.0
        else:
            return ReplayResult(
                status="halted", steps_completed=steps - 1,
                reason=(
                    f"the chain stopped at step {steps}: the step "
                    "names neither a tool nor a read — no later "
                    "step ran"),
                step_results=results)
        passed, why = verify_result(verify, outcome)
        entry = {"step": steps, "kind": kind, "name": name,
                 "verified": passed, "reason": why,
                 "ms": round(ms, 1)}
        detail = step.get("detail")
        if isinstance(detail, str) and detail:
            entry["detail"] = detail
        results.append(entry)
        # The step's result lands in state whether or not it
        # verified: verification gates whether the chain
        # CONTINUES, not whether the driver can see what
        # happened. A failed step's output is the next
        # iteration's fix input (the §4f loop: the driver reads
        # the failed run's text from state to build the fix) —
        # dropping it left the driver with a halt reason but no
        # failure text. For the game chain this changes nothing
        # load-bearing: a failed observe stores its
        # ``board_ok False`` outcome under "observe", which the
        # summary reads as "the board could not be read", and
        # the driver never decides from a stored failed board
        # (the chain halted before any decide step).
        store_as = step.get("store_as")
        if isinstance(store_as, str) and store_as:
            state[store_as] = outcome
        if not passed:
            return ReplayResult(
                status="halted", steps_completed=steps - 1,
                reason=(
                    f"the chain stopped at step {steps} ({name}): "
                    f"{why} — no later step ran"),
                step_results=results)


# ---------------------------------------------------------------------------
# Profile-parameterised chain builder (Phase 10, item 10f).
#
# The five 10f proofs (Fusion part, video edit, DAW track,
# build-a-game, PC migration) are all the same shape — the §4f
# script-and-verify loop from the Phase 9 plan — with different
# steps. The profile is DATA, not code: an ordered list of
# phases, each naming one existing tool (or read) plus where
# the chain goes next. No per-task module, no new file: the
# builder is glue between existing tools, promoted here from
# the Proof 2/3 test-harness builder shape.
#
# A profile is a dict:
#   {"id": <name>, "phases": [phase, ...]}
# A phase is a dict:
#   {"name": <str>, "step": <step dict> | None, "next": ...}
#   - "step" is a live_chain step dict (tool/read, args, verify,
#     store_as, detail). String args may carry {placeholders},
#     substituted from the chain state at build time — plain
#     names or dotted paths (``{decide.key}`` reads
#     state["decide"]["key"]); a placeholder that resolves to
#     nothing is left untouched, so file contents containing
#     braces pass through unchanged.
#   - "step": None ends the chain cleanly (status "completed").
#   - a phase with "halt": <plain-words reason> instead of a
#     step halts the chain with that reason (the stop rule's
#     landing place: after N failed fixes, the chain asks the
#     user instead of looping forever). A phase may also carry
#     "halt_when": {"field": ..., "equals": ..., "reason": ...}
#     — checked when the phase is reached, so a bad state
#     (the player fell, the render is silent) halts with a
#     named reason instead of running the next step.
#   - "next" decides the phase after this one:
#       None            — the chain ends after this step.
#       "<phase name>"  — go there unconditionally.
#       {"field": "<store_key>.<field>", "equals": <value>,
#        "then": "<phase>", "else": "<phase>",
#        "max_attempts": <int>, "attempt_key": "<state key>",
#        "give_up": "<phase>"}
#           — after the step's result lands under "store_as",
#           the dotted field is read out of the state and
#           compared; "then" on equality, "else" otherwise.
#           When "max_attempts" is given, every "else" outcome
#           increments state["attempt_key"]; past the max the
#           chain goes to "give_up" instead of "else" — that is
#           the N=3 stop rule, as data.
#   A phase the profile never names, or a "next" naming no
#   phase, halts the chain with the reason named — a broken
#   profile fails loudly, never silently continues.
#
# The builder also keeps a per-phase timing log in
# state["_profile_log"] (one entry per completed step: phase,
# stage, ms) so every proof can report its per-step timings
# against its latency budget, split VYUK-overhead vs app-time
# by the stage each phase names.
# ---------------------------------------------------------------------------

def _profile_field(state, dotted):
    """Read a dotted ``store_key.field[.subfield]`` path out of
    the chain state. Returns ``(found, value)``; a missing key
    is a failed lookup, never a guessed default."""
    parts = str(dotted).split(".")
    current = state
    for part in parts:
        if not isinstance(current, dict) or part not in current:
            return False, None
        current = current[part]
    return True, current


def _profile_substitute(value, state):
    """Substitute ``{name}`` / ``{dotted.path}`` placeholders
    from the chain state. A placeholder that resolves is
    replaced; one that does not is left untouched, so a file
    that legitimately contains braces (a GDScript dict, a
    JSON literal) passes through unchanged."""
    if isinstance(value, str):
        def _replace(match):
            name = match.group(1)
            found, resolved = _profile_field(state, name)
            if found:
                return str(resolved)
            if name in state:
                return str(state[name])
            return match.group(0)
        return re.sub(r"\{([A-Za-z_][A-Za-z0-9_.]*)\}", _replace, value)
    if isinstance(value, dict):
        return {_profile_substitute(k, state): _profile_substitute(v, state)
                for k, v in value.items()}
    if isinstance(value, list):
        return [_profile_substitute(v, state) for v in value]
    if isinstance(value, tuple):
        return tuple(_profile_substitute(v, state) for v in value)
    return value


def profile_builder(profile):
    """Return a ``live_chain`` step builder driven by ``profile``
    (data). The returned builder is a plain function of the
    chain state; it builds exactly one next step per call, or
    None to end the chain, or ``{"halt": reason}`` to refuse
    the next step. It never calls a tool itself — every effect
    goes through the injected executor, every read through the
    driver's reads table, exactly like every other
    ``live_chain`` builder."""
    if not isinstance(profile, dict):
        raise ValueError("a chain profile must be a dict")
    phases = profile.get("phases")
    if not isinstance(phases, list) or not phases:
        raise ValueError("a chain profile needs a non-empty phases list")
    by_name = {}
    for phase in phases:
        if not isinstance(phase, dict) or not phase.get("name"):
            raise ValueError("every profile phase needs a name")
        if phase["name"] in by_name:
            raise ValueError(
                "profile phase %r is named twice" % phase["name"])
        by_name[phase["name"]] = phase
    first = phases[0]["name"]

    def builder(state):
        now = time.monotonic()
        prev = state.pop("_prev", None)
        if prev is not None:
            step_name, stage, started = prev
            state.setdefault("_profile_log", []).append({
                "step": step_name, "stage": stage,
                "ms": round((now - started) * 1000.0, 1)})
        # Resolve the pending transition left by the previous
        # phase, now that its step's result has landed in state.
        resolved = _resolve_next(state)
        if resolved is None:
            return None
        if isinstance(resolved, dict):
            return resolved  # a halt record
        # A phase with no step and a "next" is a pass-through
        # (a conditional halt, a join): it advances without
        # running a step. The loop below walks through
        # pass-throughs in this same call, bounded so a profile
        # that loops through pass-throughs forever halts
        # instead of spinning.
        for _ in range(100):
            name = state.get("_profile_phase", first)
            phase = by_name.get(name)
            if phase is None:
                return {"halt": (
                    "the chain stopped: the profile names no phase "
                    "%r — the profile is broken, so I stopped rather "
                    "than guess." % (name,))}
            if "halt" in phase:
                return {"halt": str(phase.get("halt")
                                    or "the chain halted")}
            halt_when = phase.get("halt_when")
            if isinstance(halt_when, dict):
                found, value = _profile_field(
                    state, halt_when.get("field") or "")
                if found and value == halt_when.get("equals"):
                    return {"halt": str(halt_when.get("reason")
                                        or "the chain halted")}
            step = phase.get("step")
            if step is None:
                nxt = phase.get("next")
                if nxt is None:
                    return None
                state["_pending_next"] = (nxt, name)
                state["_profile_phase"] = _resolve_next(state)
                if state["_profile_phase"] is None:
                    return None
                if isinstance(state["_profile_phase"], dict):
                    return state["_profile_phase"]  # a halt record
                continue
            if not isinstance(step, dict):
                return {"halt": (
                    "the chain stopped at phase %r: the step is not a "
                    "step record — no later step ran." % (name,))}
            built = dict(step)
            args = built.get("args") or {}
            if not isinstance(args, dict):
                return {"halt": (
                    "the chain stopped at phase %r: the step's "
                    "arguments are not a dict — no later step ran."
                    % (name,))}
            try:
                built["args"] = _profile_substitute(args, state)
            except Exception as exc:  # noqa: BLE001 — a bad
                # placeholder is a broken profile, not a guess.
                return {"halt": (
                    "the chain stopped at phase %r: the step's "
                    "arguments could not be built (%s) — no later "
                    "step ran." % (name, exc))}
            state["_pending_next"] = (phase.get("next"), name)
            stage = (phase.get("stage") or built.get("stage")
                     or "vyuk_ms")
            detail = built.get("detail") or name
            state["_prev"] = (detail, stage, now)
            return built
        return {"halt": (
            "the chain stopped: the profile loops through "
            "step-less phases without ever building a step — "
            "the profile is broken, so I stopped rather than "
            "spin forever.")}

    def _resolve_next(state):
        """Resolve a pending ``(rule, from_phase)`` into a phase
        name, None (chain ends), or a ``{"halt": ...}`` record.
        Kept separate so pass-through phases can resolve a
        transition inside the same builder call."""
        pending = state.pop("_pending_next", None)
        if pending is None:
            return state.get("_profile_phase", first)
        rule, from_phase = pending
        if rule is None:
            return None
        if isinstance(rule, str):
            name = rule
        else:
            found, value = _profile_field(
                state, rule.get("field") or "")
            if not found:
                return {"halt": (
                    "the chain stopped after %s: the next step "
                    "depends on %r, which the last step did not "
                    "report — I stopped rather than guess."
                    % (from_phase, rule.get("field")))}
            branch = ("then" if value == rule.get("equals")
                      else "else")
            if branch == "else" and rule.get("max_attempts") is not None:
                key = rule.get("attempt_key") or "fix_attempts"
                attempts = int(state.get(key) or 0) + 1
                state[key] = attempts
                if attempts > int(rule["max_attempts"]):
                    name = rule.get("give_up")
                    if not name:
                        return {"halt": (
                            "the chain stopped after %s: %d failed "
                            "attempts, so I stopped and am asking "
                            "you instead of looping forever."
                            % (from_phase,
                               int(rule["max_attempts"])))}
                else:
                    name = rule.get("else")
            else:
                name = rule.get(branch)
        if not name or name not in by_name:
            return {"halt": (
                "the chain stopped after %s: the profile names "
                "no next phase %r — the profile is broken, so I "
                "stopped rather than guess."
                % (from_phase, name))}
        state["_profile_phase"] = name
        return name

    return builder


# ---------------------------------------------------------------------------
# STL bounds check (Phase 10, item 10f, Fusion proof).
#
# A ~15-line pure read, as the plan allows: parse a binary or
# ASCII STL and return its triangle count and bounding box, so
# the Fusion chain can verify a part against the SPOKEN spec
# (150 mm tall) instead of against "a file exists". A part
# that is 15 mm tall because a unit was wrong (mm vs cm) is a
# fail, caught here, not at the printer. No state, no storage,
# no new module — the function lives next to the builder it
# serves, and the chain calls it as a read step.
# ---------------------------------------------------------------------------

def stl_bounds(data):
    """Parse STL bytes; return triangle count + bounding box.

    Returns ``{"ok": True, "triangles": n, "bounds": {"x": [lo,
    hi], "y": [...], "z": [...]}, "size_mm": {"x": dx, ...}}``
    or ``{"ok": False, "reason": ...}``. Binary STL is detected
    by length (84 + 50 * count); ASCII by a leading "solid"
    with "vertex" lines. A truncated binary file, a count that
    disagrees with the length, or a file with no vertices all
    fail — an unverifiable part is never reported as measured.
    """
    import struct

    if not isinstance(data, (bytes, bytearray)) or not data:
        return {"ok": False, "reason": "no STL data to measure"}
    data = bytes(data)
    vertices = []
    count = 0
    # Binary first: a binary STL's 84-byte header carries a
    # triangle count the file length must match exactly. (An
    # ASCII STL can also start with "solid", so the length
    # check — not the first word — decides.)
    is_binary = False
    if len(data) >= 84:
        try:
            count = struct.unpack("<I", data[80:84])[0]
        except struct.error:
            count = 0
        is_binary = count > 0 and len(data) == 84 + 50 * count
        if (not is_binary and count > 0
                and len(data) < 84 + 50 * count
                and not data[:5] == b"solid"):
            return {"ok": False,
                    "reason": "the STL is truncated: it declares %d "
                              "triangles but the file is too short"
                              % count}
    if is_binary:
        for i in range(count):
            base = 84 + 50 * i
            for v in range(3):
                off = base + 12 + v * 12
                vertices.append(struct.unpack("<fff", data[off:off + 12]))
    else:
        count = 0  # the header count above was a binary guess
        try:
            text = data.decode("ascii")
        except UnicodeDecodeError:
            return {"ok": False,
                    "reason": "the STL is neither binary nor ASCII"}
        for line in text.splitlines():
            parts = line.split()
            if len(parts) == 4 and parts[0] == "vertex":
                try:
                    vertices.append(tuple(float(p) for p in parts[1:]))
                except ValueError:
                    return {"ok": False,
                            "reason": "the STL has a vertex that is "
                                      "not a number: %r" % line.strip()}
                count += 1
        if count == 0 or not vertices:
            return {"ok": False,
                    "reason": "the STL has no triangles to measure"}
        count //= 3
    xs = [v[0] for v in vertices]
    ys = [v[1] for v in vertices]
    zs = [v[2] for v in vertices]
    bounds = {"x": [min(xs), max(xs)], "y": [min(ys), max(ys)],
              "z": [min(zs), max(zs)]}
    return {"ok": True, "triangles": count, "bounds": bounds,
            "size_mm": {axis: round(bounds[axis][1] - bounds[axis][0], 3)
                        for axis in ("x", "y", "z")}}
