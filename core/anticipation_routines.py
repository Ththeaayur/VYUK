"""Split from core/anticipation.py (skills split B19).
Move only: code below is verbatim from the old module apart from
module-level import lines.
"""

from __future__ import annotations


from dataclasses import dataclass, field
import re
import unicodedata


_HIDDEN_CHARS = frozenset(
    "\u061c\u180e\u200b\u200c\u200d\u200e\u200f"
    "\u202a\u202b\u202c\u202d\u202e\u2060\u2061\u2062\u2063\u2064"
    "\u2066\u2067\u2068\u2069\ufeff")


def _has_hidden_or_control(value, *, allow_tab=False):
    for ch in value:
        if ch in _HIDDEN_CHARS:
            return True
        code = ord(ch)
        if code == 127 or 128 <= code <= 159:
            return True
        if code < 32 and not (allow_tab and ch == "\t"):
            return True
    return False


def _clean_match_text(value):
    text = unicodedata.normalize("NFC", value)
    text = "".join(ch for ch in text if ch not in _HIDDEN_CHARS)
    return " ".join(text.split()).casefold()


def _clean_echo(value):
    text = unicodedata.normalize("NFC", str(value or ""))
    text = "".join(ch for ch in text if ch not in _HIDDEN_CHARS)
    return " ".join(text.split())


def _copy_routine(routine):
    return Routine(name=routine.name, trigger=routine.trigger,
                   actions=list(routine.actions))



# ---------------------------------------------------------------------------
# PF-14 user-defined routines
# ---------------------------------------------------------------------------


@dataclass
class Routine:
    """A user-defined routine: a plain-language ``trigger`` plus
    plain-language ``actions`` (steps, in order).

    The trigger is stored verbatim; this module does NOT evaluate
    triggers semantically (see trigger_matches_text for the only,
    deliberately literal, helper). Actions are descriptions, not
    code — executing them is the injected executor's job.
    """
    name: str
    trigger: str
    actions: list = field(default_factory=list)

    def __post_init__(self):
        if not isinstance(self.name, str):
            raise ValueError("routine name must be text")
        self.name = unicodedata.normalize("NFC", self.name.strip())
        if not self.name:
            raise ValueError("routine name must not be empty")
        if _has_hidden_or_control(self.name):
            raise ValueError(
                "routine name must not contain hidden or control "
                "characters")
        if not isinstance(self.trigger, str):
            raise ValueError("routine trigger must be text")
        self.trigger = unicodedata.normalize(
            "NFC", self.trigger.strip())
        if not self.trigger:
            raise ValueError("routine trigger must not be empty")
        if _has_hidden_or_control(self.trigger, allow_tab=True):
            raise ValueError(
                "routine trigger must not contain hidden or control "
                "characters")
        if isinstance(self.actions, (str, bytes)) or not isinstance(
                self.actions, (list, tuple)):
            raise ValueError("routine actions must be a list of steps")
        if len(self.name) > 200:
            raise ValueError("routine name must be at most 200 characters")
        if len(self.trigger) > 1000:
            raise ValueError("routine trigger must be at most 1000 characters")
        if len(self.actions) > 100:
            raise ValueError("routine must have at most 100 actions")
        if any(not isinstance(a, str) for a in self.actions):
            raise ValueError("routine actions must be text steps")
        self.actions = [
            unicodedata.normalize("NFC", a.strip())
            for a in self.actions]
        self.actions = [a for a in self.actions if a]
        if any(_has_hidden_or_control(a, allow_tab=True)
               for a in self.actions):
            raise ValueError(
                "routine actions must not contain hidden or control "
                "characters")
        if any(len(a) > 1000 for a in self.actions):
            raise ValueError("routine actions must be at most 1000 characters each")
        if not self.actions:
            raise ValueError("routine must have at least one action")


class RoutineStore:
    """In-memory routine store (editable, deletable).

    No file I/O: persistence, if the product ever wants it, is the
    caller's job (a store that silently wrote to the install tree
    would violate this wave's file boundaries). Names are unique;
    creating a duplicate name raises ValueError.
    """

    def __init__(self):
        self._routines: dict = {}

    @staticmethod
    def _key(name) -> str:
        if not isinstance(name, str):
            return ""
        cleaned = "".join(
            ch for ch in unicodedata.normalize("NFC", name.strip())
            if ch not in _HIDDEN_CHARS)
        return cleaned.casefold()

    def create(self, routine: Routine) -> Routine:
        if not isinstance(routine, Routine):
            raise ValueError("routine must be a Routine")
        stored = _copy_routine(routine)
        key = self._key(stored.name)
        if key in self._routines:
            raise ValueError(f"routine {stored.name!r} already exists")
        self._routines[key] = stored
        return _copy_routine(stored)

    def get(self, name):
        routine = self._routines.get(self._key(name))
        return _copy_routine(routine) if routine is not None else None

    def update(self, name, *, trigger=None, actions=None) -> Routine:
        key = self._key(name)
        routine = self._routines.get(key)
        if routine is None:
            raise KeyError(f"no routine named {name!r}")
        replacement = Routine(
            name=routine.name,
            trigger=routine.trigger if trigger is None else trigger,
            actions=routine.actions if actions is None else actions)
        self._routines[key] = replacement
        return _copy_routine(replacement)

    def delete(self, name) -> bool:
        key = self._key(name)
        if not key:
            return False
        return self._routines.pop(key, None) is not None

    def list_routines(self) -> list:
        return [_copy_routine(self._routines[k])
                for k in sorted(self._routines)]


@dataclass(frozen=True)
class RoutinePlan:
    """A planned (not executed) routine run."""
    routine_name: str
    steps: tuple
    executor_required: bool = True


@dataclass
class RoutineResult:
    """The outcome of plan() / run().

    ``status`` is one of: "plan-only" (no executor — nothing ran),
    "completed" (every step routed through the executor OK), or
    "failed" (a step failed — see failed_step_index / failed_step
    / error; execution stopped at that step). ``ok`` is True only
    for "completed". A failed routine always names WHICH step
    failed, by index and by its plain-language text.
    """
    routine_name: str
    status: str
    executed_steps: list = field(default_factory=list)
    planned_steps: list = field(default_factory=list)
    failed_step_index: int | None = None
    failed_step: str | None = None
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.status == "completed"


def trigger_matches_text(routine: Routine, text) -> bool:
    if routine is None or not isinstance(text, str):
        return False
    raw_trigger = getattr(routine, "trigger", None)
    if not isinstance(raw_trigger, str):
        return False
    trigger = _clean_match_text(raw_trigger)
    if not trigger:
        return False
    haystack = _clean_match_text(text)
    pattern = r"(?<!\w)" + re.escape(trigger) + r"(?!\w)"
    negations = ("not", "never", "no", "don't", "dont",
                 "doesn't", "doesnt", "didn't", "didnt",
                 "won't", "wont", "can't", "cant", "cannot",
                 "stop", "cancel", "skip", "nor")
    for match in re.finditer(pattern, haystack):
        after = haystack[match.end():].lstrip()
        if re.match(r"(?:,\s*)?(?:not|never)\b", after) or \
                re.match(r"no\s+(?:today|now|tonight)\b", after):
            continue
        before = haystack[:match.start()].rstrip()
        words = re.findall(r"[\w']+", before)
        blocked = False
        for word in reversed(words[-10:]):
            if word in ("and", "then", "but"):
                break
            if word in negations:
                blocked = True
                break
        if blocked:
            continue
        return True
    return False


class RoutineRunner:
    """Runs routines ONLY through an injected executor.

    ``executor(step_text, routine_name)`` is the funnel: in
    production it is the tool funnel that owns the human confirm
    gate, so a routine can never bypass confirmation — this runner
    has no direct execution path at all (no shell, no tool call,
    no GUI action exists in this module). The executor signals a
    step failure by returning False or by raising; either way the
    runner stops at that step and names it in the result.
    """

    def __init__(self, executor=None):
        self._executor = executor

    def plan(self, routine: Routine) -> RoutinePlan:
        """Plan a routine: the steps, in order, never executed."""
        if not isinstance(routine, Routine):
            raise ValueError("routine must be a Routine")
        checked = _copy_routine(routine)
        return RoutinePlan(routine_name=checked.name,
                           steps=tuple(checked.actions),
                           executor_required=True)

    def run(self, routine: Routine) -> RoutineResult:
        """Run a routine through the injected executor — or plan
        only when there is none.

        WITHOUT an executor this method REFUSES direct execution:
        it returns a "plan-only" result with zero executed steps
        and never attempts any step. WITH an executor every step
        is routed through it, in order, stopping at the first
        failure and naming that step.
        """
        if not isinstance(routine, Routine):
            return RoutineResult(
                routine_name="routine",
                status="failed",
                executed_steps=[],
                planned_steps=[],
                error="routine must be a Routine; nothing was executed",
            )
        try:
            checked = _copy_routine(routine)
        except (TypeError, ValueError) as exc:
            return RoutineResult(
                routine_name=_clean_echo(routine.name)[:200]
                if isinstance(routine.name, str) else "routine",
                status="failed",
                executed_steps=[],
                planned_steps=[],
                error=f"routine is not valid ({exc}); "
                      "nothing was executed",
            )
        routine = checked
        planned = list(routine.actions)
        if self._executor is not None and not callable(self._executor):
            return RoutineResult(
                routine_name=routine.name,
                status="failed",
                executed_steps=[],
                planned_steps=planned,
                error="executor is not callable; nothing was executed",
            )
        if self._executor is None:
            return RoutineResult(
                routine_name=routine.name,
                status="plan-only",
                executed_steps=[],
                planned_steps=planned,
                error=("refused — no executor injected; routine planned "
                       "only and nothing was executed (routines never "
                       "execute directly and never bypass the confirm gate)"),
            )
        executed = []
        for index, step in enumerate(planned):
            try:
                outcome = self._executor(step, routine.name)
            except Exception as exc:  # noqa: BLE001 — executor failure IS the report
                return RoutineResult(
                    routine_name=routine.name,
                    status="failed",
                    executed_steps=executed,
                    planned_steps=planned,
                    failed_step_index=index,
                    failed_step=step,
                    error=_clean_echo(
                        f"{type(exc).__name__}: {exc}")[:500],
                )
            if outcome is not True:
                return RoutineResult(
                    routine_name=routine.name,
                    status="failed",
                    executed_steps=executed,
                    planned_steps=planned,
                    failed_step_index=index,
                    failed_step=step,
                    error=("executor declined step (returned False)"
                           if outcome is False else
                           "executor returned no success confirmation "
                           f"({type(outcome).__name__}); the step is "
                           "not counted as done"),
                )
            executed.append(step)
        return RoutineResult(
            routine_name=routine.name,
            status="completed",
            executed_steps=executed,
            planned_steps=planned,
        )
