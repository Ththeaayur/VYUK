"""10e (R6) — the mid-task correction hook. THE one new piece.

What happens without it: the user says mid-task "no — open it in
Word, not Notepad". Nothing captures that. The run may or may not
adapt in the moment; the preference is lost either way (audit §1e
Gap 4 — a repo-wide grep finds no correction handling in any task
path).

What this module is: a thin classifier + router, and only that.
It recognises a mid-task utterance as a correction (not a new task,
not a stop), attributes it to the running task, and writes it to
the two stores that already exist:

* (b1) a failure/correction note on the playbook entry
  (PlaybookStore.note_failure — the entry keeps its proven steps,
  the note names what was wrong and what replaced it);
* (b2) a learned preference fact via
  learning.record_preference (17.3 — the taste record path:
  the same learn_from_text write, plus the D4 refusal gate
  and the evidence bump on a restatement) — so the
  preference is inspectable and forgettable on the Memory
  page like any other learned fact.

It writes NOTHING else and stores NOTHING itself: no new store,
no new file for storage, no new confidence model. When the
corrected run then verifies (verdict "met"), the existing
record_task_lesson path writes the corrected steps as the new
proven lesson; when it fails, the note stands and the old lesson
stands — the correction is remembered as "tried, failed", never
silently promoted.

Why a new file is justified (plan §3.4): the *capture* has no
existing home. task_learning.py writes lessons at terminal
outcomes only, by design; learning.py extracts facts from text
but never sees task context; the coordinator has no correction
input. The classifier + routing live here; everything the capture
*writes to* already exists.

The live re-plan half — applying the correction to the running
task through the existing re-plan path — belongs to the session
that owns mid-task utterances: handle_mid_task_utterance() below
is the seam for it (it classifies and records, and returns the
structured correction for the caller to re-plan with). There is
no in-process route from a spoken utterance to a running task
today (no "currently running task" the turn path can consult),
so the session wiring is owed at the field check, not faked here:
a hook that pretended to re-plan a run it cannot reach would be
exactly the kind of lie this phase exists to remove.

Guardrails, inherited, not re-decided:
* conservative classification — only a marker match is a
  correction; anything else is "other" and the hook never fires;
* secret-shaped corrections are refused before either write
  (the L-30 rule, learning.py); private mode records nothing
  (the learning.py suppression, applied to the note too — a
  private turn leaves no trace in either store);
* a correction is a NOTE until its run verifies — it never
  becomes a lesson on its own, and a retraction ("never mind,
  do it the old way") records the retraction on the entry and
  writes no preference fact.
"""

from __future__ import annotations

import re

# --- classification (deterministic patterns only — no model) ---

_STOP = ("stop", "stop that", "cancel", "cancel that", "halt",
         "stop everything")

_RETRACT = ("never mind", "forget that", "do it the old way",
            "as before", "ignore that", "scratch that",
            "go back to the old way", "do it like before")

# A correction opens with one of these, or carries one of the
# "instead / not" pivots below. The list is deliberately narrow:
# "in X" alone is not a correction ("in the morning" is a time),
# it only counts with a "not Y" pivot in the same utterance.
_CORRECTION_OPENERS = (
    "no ", "no,", "no —", "no -", "not ", "actually ", "actually,",
    "instead ", "use ", "change ", "do it ", "open it ", "wrong",
    "that's wrong", "that is wrong", "that was wrong",
)
_CORRECTION_PIVOTS = (
    " instead of ", ", not ", " not ", " rather than ",
)


def _normalise(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "").strip().lower())


def classify_utterance(text: str) -> str:
    """One mid-task utterance -> "correction" | "retract" |
    "stop" | "other". Pure, deterministic, never raises.

    Order matters: a stop is a stop even when it sounds like a
    correction ("no, stop"), and a retraction is a retraction
    even when it names the old way. Anything without a marker
    is "other" — a new task, a question, conversation — and the
    hook stays out of its way."""
    try:
        raw = _normalise(text).strip(" .,!?।。¡¿")
        low = " ".join(raw.replace(",", " ").split())
        if not low:
            return "other"
        try:
            from ..languages import all_stop_all_phrases

            stop_phrases = all_stop_all_phrases()
        except Exception:  # noqa: BLE001
            stop_phrases = frozenset(_STOP)
        bare = low
        changed = True
        while changed:
            changed = False
            for prefix in ("hey vyuk, ", "hey vyuk ", "vyuk, ", "vyuk ",
                           "please, ", "please ", "okay, ", "okay ",
                           "ok, ", "ok ", "no, ", "no "):
                if bare.startswith(prefix):
                    bare = bare[len(prefix):].strip()
                    changed = True
                    break
        bare_words = bare.split()
        if bare in _STOP or bare in stop_phrases or bare.startswith(
                ("stop ", "cancel ")) or (
                len(bare_words) > 1
                and len(set(bare_words)) == 1
                and bare_words[0] in stop_phrases):
            return "stop"
        if any(raw.startswith(r) or raw == r for r in _RETRACT):
            return "retract"
        if raw.startswith(_CORRECTION_OPENERS):
            return "correction"
        if any(p in f" {raw} " for p in _CORRECTION_PIVOTS):
            # A bare "not" inside a longer sentence is not a
            # correction ("I do not want a reminder") — the pivot
            # only counts when the utterance also names a
            # replacement (", not Y" / "X instead of Y" shape).
            if ", not " in f" {raw} " or " instead of " in raw \
                    or " rather than " in raw:
                return "correction"
        return "other"
    except Exception:  # noqa: BLE001 — classification never breaks a turn
        return "other"


def _clean_side(text: str) -> str:
    """One side of a replacement, cleaned for the preference
    sentence: leading correction openers ("no — ", "actually, ")
    and verbs ("open it in ", "use ", "in ") and trailing
    punctuation stripped, short phrases only."""
    side = str(text or "").strip().strip(" .,;:!?\"'").strip()
    for prefix in ("no — ", "no - ", "no, ", "no ", "actually, ",
                   "actually ", "not "):
        if side.lower().startswith(prefix):
            side = side[len(prefix):].strip()
            break
    for prefix in ("open it in ", "open it with ", "do it in ",
                   "do it with ", "use ", "in ", "with "):
        if side.lower().startswith(prefix):
            side = side[len(prefix):].strip()
            break
    side = side.strip(" .,;:!?\"'").strip()
    if not side or len(side.split()) > 8:
        return ""
    return side


def parse_replacement(text: str):
    """(preferred, rejected) from "X instead of Y" / "X, not Y" /
    "not Y, X" shapes, or None when the utterance names no clean
    replacement. Pure, never raises. A long or empty side is not
    a replacement — the correction is still recorded, just
    without a parsed preference pair."""
    try:
        raw = str(text or "").strip()
        if not raw:
            return None
        m = re.search(r"(.+?)\s+instead of\s+(.+)$", raw,
                      flags=re.IGNORECASE)
        if m:
            pref, rej = _clean_side(m.group(1)), _clean_side(m.group(2))
            return (pref, rej) if pref and rej else None
        m = re.search(r"(.+?),\s*not\s+(.+)$", raw, flags=re.IGNORECASE)
        if m:
            pref, rej = _clean_side(m.group(1)), _clean_side(m.group(2))
            return (pref, rej) if pref and rej else None
        m = re.search(r"^\s*not\s+(.+?),\s*(.+)$", raw,
                      flags=re.IGNORECASE)
        if m:
            rej, pref = _clean_side(m.group(1)), _clean_side(m.group(2))
            return (pref, rej) if pref and rej else None
        return None
    except Exception:  # noqa: BLE001 — parsing never breaks a turn
        return None


def _refused_secret(text: str) -> bool:
    """True when the correction is secret-shaped (the L-30 rule):
    it must reach neither store."""
    try:
        from ..memory.memory import looks_like_credential

        return bool(looks_like_credential("", str(text or "")))
    except Exception:  # noqa: BLE001 — unreadable: do not refuse on a guess
        return False


def _private_mode_on() -> bool:
    try:
        from ..private_mode import private_mode_on

        return bool(private_mode_on())
    except Exception:  # noqa: BLE001 — unreadable: not private
        return False


def _find_entry_name(playbook, task_name: str):
    """The playbook entry for a task (exact, else
    case-insensitive), or None. The correction notes the entry
    the run is actually using — a recall may have matched a
    differently-named lesson, so the caller passes the lesson
    name when it knows it (task_name is that name here)."""
    try:
        if playbook is None or not hasattr(playbook, "names"):
            return None
        if task_name in playbook.names():
            return task_name
        lowered = str(task_name or "").lower()
        for name in playbook.names():
            if str(name).lower() == lowered:
                return name
    except Exception:  # noqa: BLE001 — no entry then
        return None
    return None


def record_correction(playbook, *, task_name, correction_text,
                      learn: bool = True) -> dict:
    """Record one mid-task correction to the two existing stores.
    Never raises.

    (b1) note_failure() on the playbook entry — the proven steps
    stay, the note names the correction and (when parsed) the
    replacement. (b2) learn_from_text() with a preference
    sentence the deterministic extractor captures: "I prefer X
    over Y for <task>" when a replacement parsed, else a
    "remember that for <task>: <correction>" note. Returns
    {"recorded", "noted", "fact_stored", "preference", "reason"}.

    Refusals, stated not silent: secret-shaped text reaches
    neither store; private mode records nothing; a correction
    with no playbook entry still lands as a preference fact
    (the fact is the durable half — the note has nowhere to
    attach), and the reason says so."""
    try:
        task_name = str(task_name or "").strip()
        correction_text = str(correction_text or "").strip()
        if not task_name or not correction_text:
            return {"recorded": False, "noted": False,
                    "fact_stored": False, "preference": "",
                    "reason": "a correction needs a task and text"}
        if _private_mode_on():
            return {"recorded": False, "noted": False,
                    "fact_stored": False, "preference": "",
                    "reason": "private mode is on: nothing recorded"}
        if _refused_secret(correction_text):
            return {"recorded": False, "noted": False,
                    "fact_stored": False, "preference": "",
                    "reason": "refused: secret-shaped correction "
                              "is never learned"}
        pair = parse_replacement(correction_text)
        preference = ""
        if pair is not None:
            preference = (f"I prefer {pair[0]} over {pair[1]} "
                          f"for {task_name}.")
        note = f"user corrected this mid-task: {correction_text}"
        if pair is not None:
            note += f" (use {pair[0]} instead of {pair[1]})"
        noted = False
        entry_name = _find_entry_name(playbook, task_name)
        if entry_name is not None and hasattr(playbook, "note_failure"):
            try:
                noted = bool(playbook.note_failure(entry_name, note))
            except Exception:  # noqa: BLE001 — a note failure is "not noted"
                noted = False
        fact_stored = False
        refusal_reason = ""
        if learn:
            try:
                # 17.3 (D1/D4): the (b2) write goes through the
                # taste record path — same sentence, same source,
                # same stored fact, plus the D4 refusal gate
                # (a correction naming a deletion / CAPTCHA /
                # skipping verification is refused at record
                # time) and the evidence bump on a restatement
                # (a repeated correction is the second transfer
                # the trust bar needs). The hook's contract is
                # unchanged: fact_stored is still "a fact landed".
                from ..memory.learning import record_preference

                sentence = preference or (
                    f"remember that for {task_name}: {correction_text}")
                outcome = record_preference(
                    sentence, source="learned:correction")
                stored = outcome.get("stored") or []
                fact_stored = bool(stored)
                if outcome.get("refused"):
                    refusal_reason = str(outcome.get("reason", ""))
            except Exception:  # noqa: BLE001 — a fact failure is "not stored"
                fact_stored = False
        recorded = bool(noted or fact_stored)
        if recorded:
            reason = ""
            if entry_name is None:
                reason = ("no playbook entry for this task — the "
                          "correction is kept as a preference fact only")
            elif refusal_reason:
                reason = refusal_reason
        else:
            reason = (refusal_reason or
                      "correction could not be recorded in either store")
        return {"recorded": recorded, "noted": noted,
                "fact_stored": fact_stored, "preference": preference,
                "reason": reason}
    except Exception as exc:  # noqa: BLE001 — recording never breaks a task
        return {"recorded": False, "noted": False, "fact_stored": False,
                "preference": "", "reason": f"correction failed: {exc}"}


def retract_correction(playbook, *, task_name,
                       correction_text="") -> dict:
    """The user took a correction back ("never mind, do it the
    old way"). The retraction is recorded as a note on the entry
    — the old lesson stands, the correction stays visible as
    "tried, then retracted" — and NO preference fact is written:
    a retracted correction must not steer the next run. Never
    raises. Returns {"retracted", "reason"}."""
    try:
        task_name = str(task_name or "").strip()
        if not task_name:
            return {"retracted": False, "reason": "no task to retract for"}
        if _private_mode_on():
            return {"retracted": False,
                    "reason": "private mode is on: nothing recorded"}
        entry_name = _find_entry_name(playbook, task_name)
        if entry_name is None or not hasattr(playbook, "note_failure"):
            return {"retracted": False,
                    "reason": f"no playbook entry for {task_name!r}"}
        note = "correction retracted by the user — use the original steps"
        if correction_text:
            note += f" (was: {str(correction_text).strip()})"
        retracted = bool(playbook.note_failure(entry_name, note))
        return {"retracted": retracted,
                "reason": "" if retracted else "note could not be recorded"}
    except Exception as exc:  # noqa: BLE001 — a retraction never breaks a task
        return {"retracted": False, "reason": f"retraction failed: {exc}"}


def handle_mid_task_utterance(playbook, *, task_name, text) -> dict:
    """The seam for the session that owns mid-task utterances.

    Classifies one utterance spoken during a running task and,
    for a correction or a retraction, records it through the
    hook above. Returns {"kind", "recorded"/"retracted",
    "replacement", "reason", ...} — the caller re-plans the
    live run from "replacement" (preferred, rejected) when kind
    is "correction", and does nothing but the record when kind
    is "retract" or "stop". "other" means: not a correction, the
    hook did nothing, route the utterance as a new turn. Never
    raises; never claims a re-plan it did not perform (the
    re-plan is the caller's — this function records, it does
    not execute)."""
    try:
        kind = classify_utterance(text)
        if kind == "correction":
            result = record_correction(
                playbook, task_name=task_name, correction_text=text)
            return dict(result, kind="correction",
                        replacement=parse_replacement(text))
        if kind == "retract":
            result = retract_correction(
                playbook, task_name=task_name, correction_text=text)
            return dict(result, kind="retract", replacement=None)
        return {"kind": kind, "recorded": False, "retracted": False,
                "replacement": None,
                "reason": ("not a correction — route as a new turn"
                           if kind == "other" else
                           "stop — the running task's own stop path owns this")}
    except Exception as exc:  # noqa: BLE001 — the seam never breaks a turn
        return {"kind": "other", "recorded": False, "retracted": False,
                "replacement": None, "reason": f"correction hook failed: {exc}"}
