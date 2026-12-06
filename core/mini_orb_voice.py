"""Mini orb voice routing (Wave 2b).

Wave 2 built the pointer mixin methods on the window
(``gui/window_memory_presence.py`` — ``_mini_orb_point_here``,
``_mini_orb_click_there``, ``_mini_orb_answer_pointer_ask``,
``_mini_orb_answer_click_ask``) and proved them by direct calls,
but no funnel / brain hook routed spoken turns to them: a user
saying "there", "look here", "click there" or "yes, look here"
got nothing. This module is that hook, following the exact
precedent of the Phone Link live-turn matcher
(``core/phone_link.py::try_live_phone_link_turn``):

* a deterministic, pre-model matcher — the phrase either matches
  one tight shape or the turn falls through to the model
  unchanged;
* voice-only: it requires an active voice turn
  (``core/voice_origin.voice_turn_active``), so a typed "there"
  or a typed "yes" answering some other question never matches;
* the window registers its dispatch in ``_MINI_ORB_VOICE_INJECT``
  (the ``_PHONE_LINK_INJECT`` pattern) — no dispatch registered,
  no match, the turn falls through;
* never raises: any failure falls through to the normal turn.

The dispatch protocol: ``dispatch(action, arg) -> dict`` with
``{"handled": bool, "said": [str, ...]}``. ``"said"`` is what the
window said about the action (the window captures its own
``_mini_orb_say`` lines while the dispatch runs, so the outcome
is spoken exactly once — by the session, in the brain voice —
never twice). ``"handled"`` is False only for an "answer" with
no ask pending: a "yes" with nothing to confirm must fall
through to the normal turn, never arm a target or click.

"Yes" scoping: the matcher only routes a turn that IS an
answer — a bare affirmation, or an affirmation plus a
pointer/click restatement ("yes, look here", "yes, click it").
A "yes" carrying anything else ("yes, open Chrome") does not
match and falls through. Which pending ask a "yes" answers is
the window's call: the click ask first (it was asked last),
then the pointer ask.

Confirm-first (D-ORB-05) is preserved, not re-decided here:
the ladder inside ``_mini_orb_click_there`` asks first for a
raw-coordinate rung and for a consequential click, and clicks a
named, non-consequential element directly — the Wave 2 reading.
That reading is in tension with D-ORB-05's literal "confirm-first
for any click"; the tension is flagged in the Wave 2b report,
and this module does not change it.
"""

import re

#: The window's voice dispatch, registered from
#: ``MemoryPresenceMixin._init_presence`` (and cleared with None).
#: One key, one seam — the matcher calls nothing else.
_MINI_ORB_VOICE_INJECT: dict = {}


def register_mini_orb_voice_dispatch(fn) -> None:
    """Register (or clear, with None) the window's voice dispatch.

    ``fn(action, arg)`` runs one voice action on the window and
    returns ``{"handled": bool, "said": [str, ...]}`` — see the
    module docstring. The window owns the GUI-thread hop and the
    speech capture; the matcher only calls this one function.
    """
    if fn is None:
        _MINI_ORB_VOICE_INJECT.pop("dispatch", None)
    else:
        _MINI_ORB_VOICE_INJECT["dispatch"] = fn


# ---------------------------------------------------------------------------
# Normalisation — the failsafe precedent (core/failsafe.py):
# case, surrounding whitespace and trailing sentence punctuation
# only, plus an optional "vyuk" / "hey vyuk" prefix. A tight
# predicate must never swallow a real command, so anything
# carrying extra words does not match.
# ---------------------------------------------------------------------------

def _normalize(text) -> str:
    try:
        normalized = " ".join(str(text or "").lower().split())
    except Exception:  # noqa: BLE001 — a predicate must never raise
        return ""
    normalized = normalized.strip(" .,!?")
    # A comma after her name ("vyuk, there") is punctuation.
    normalized = normalized.replace(",", " ")
    normalized = " ".join(normalized.split()).strip(" .,!?")
    for prefix in ("hey vyuk ", "vyuk "):
        if normalized.startswith(prefix):
            normalized = normalized[len(prefix):]
            break
    return normalized


try:
    from .brain.turn_machine_input import (
        _BARE_AFFIRMATIONS as _BARE_AFFIRMATIONS,
    )
except Exception:  # noqa: BLE001 — same vocabulary, local copy
    _BARE_AFFIRMATIONS = frozenset({
        "yes", "yeah", "yep", "yup", "sure", "ok", "okay", "go ahead",
        "do it", "confirm", "confirmed",
    })

#: Words allowed after an affirmation / negation in an answer to
#: the orb's own asks. Anything else ("yes, open Chrome") is a
#: real turn, not an answer, and must fall through.
_ANSWER_RESTATEMENTS = frozenset({
    "look", "here", "there", "watch", "it", "click", "that",
})

_BARE_NEGATIONS = frozenset({"no", "nope", "nah", "no thanks"})

_POINT_PHRASES = frozenset({"there", "look here"})

_POINT_FALLBACK = "Watching."
_CLICK_FALLBACK = "Clicked."
_ANSWER_FALLBACK = "Done."


def matches_mini_orb_point(text) -> bool:
    """True when the turn is ONLY a point command: "there" or
    "look here" (optionally prefixed by her name). "There is a
    problem" and "look here at this" do not match — the tight
    predicate never swallows a real command."""
    return _normalize(text) in _POINT_PHRASES


#: The "click there [on]" prefix in the speaker's own words.
_CLICK_PREFIX_RE = re.compile(
    r"^\s*(?:hey\s+vyuk[,\s]+|vyuk[,\s]+)?click\s+there"
    r"(?:\s+on\b)?\s*(.*)$",
    re.IGNORECASE)


def matches_mini_orb_click(text):
    """The click target for a "click there" turn, or None when the
    turn is not one. "" is a match with no target (a bare
    "click there" — the raw point, which asks first). "click there
    on Details" and "click there Details" both yield "Details" —
    the target keeps the speaker's case (the ladder matches
    names case-insensitively, but the spoken confirmation must
    say "Details", not "details")."""
    normalized = _normalize(text)
    if normalized == "click there":
        return ""
    if not normalized.startswith("click there "):
        return None
    # Extract the target from the ORIGINAL text (case preserved):
    # the prefix is the wake word (if any) + "click there" + "on".
    # The normalized shape above is the gate; this regex only
    # slices, so a mismatch here degrades to a bare click, never
    # to a swallowed command.
    match = _CLICK_PREFIX_RE.match(str(text or "").strip())
    if match is None:
        return ""
    return (match.group(1) or "").strip(" .,!?")


def matches_mini_orb_answer(text):
    """``"yes"`` / ``"no"`` when the turn IS an answer to the
    orb's own ask, else None. A bare affirmation / negation
    counts, as does an affirmation / negation plus ONLY
    pointer/click restatement words ("yes, look here", "yes,
    click it", "no, don't click it"). A "yes" carrying any
    other content ("yes, open Chrome") is a real turn and
    returns None — it must never hijack the orb's ask, and
    never be hijacked by it."""
    normalized = _normalize(text)
    if not normalized:
        return None
    if normalized in _BARE_AFFIRMATIONS:
        return "yes"
    if normalized in _BARE_NEGATIONS:
        return "no"
    words = normalized.split(" ")
    first = words[0]
    rest = words[1:]
    if first in _BARE_AFFIRMATIONS:
        if rest and all(w in _ANSWER_RESTATEMENTS for w in rest):
            return "yes"
        return None
    # Negation: "don't" / "no don't" + optional restatement.
    tail = normalized
    if tail.startswith("no "):
        tail = tail[len("no "):]
    if tail == "don't":
        return "no"
    if tail.startswith("don't "):
        if all(w in _ANSWER_RESTATEMENTS
               for w in tail[len("don't "):].split(" ")):
            return "no"
    return None


def _message_from(outcome, fallback: str) -> str:
    said = []
    if isinstance(outcome, dict):
        for line in outcome.get("said") or []:
            line = str(line or "").strip()
            if line:
                said.append(line)
    if said:
        return " ".join(said)
    return fallback


def _consumed_from(outcome, fallback: str):
    """(consumed, message) for a point/click turn: handled means
    the window ran the action and spoke its outcome (including a
    refusal — an unpointable "there" is still consumed with its
    refusal, the phone-link unknown-contact precedent). Not
    handled (no dispatch, a failed GUI hop) falls through so the
    user still gets an answer from the normal turn."""
    if not isinstance(outcome, dict) or not outcome.get("handled"):
        return False, None
    return True, _message_from(outcome, fallback)


def try_mini_orb_voice_turn(text, voice=None):
    """The live voice-turn matcher (Wave 2b).

    Returns ``(consumed, message)``. Voice-only: outside a voice
    turn, or with no dispatch registered, nothing matches and the
    caller sends the turn normally. Inside a voice turn:

    * "there" / "look here" arms the window under the orb
      (``_mini_orb_point_here``, frame check first);
    * "click there [on <target>]" runs the click ladder inside
      the armed region (``_mini_orb_click_there``);
    * a "yes" / "no" answer while a pointer-ask or click-ask is
      pending answers it (``_mini_orb_answer_pointer_ask`` /
      ``_mini_orb_answer_click_ask``) — with NO ask pending the
      answer is NOT consumed and the turn falls through.

    ``voice`` is the voice-turn flag, evaluated by the CALLER in
    its own thread (the session hook passes
    ``voice_turn_active()`` from the event-loop thread). It is
    NOT read here when the matcher runs in an executor: worker
    threads start with fresh contextvars (GAPS-23 F-V7), so a
    ``voice_turn_active()`` read inside the executor is always
    False — the phone-link precedent has exactly this defect
    (its gate can never fire from the executor), and this
    matcher must not inherit it. ``voice=None`` (direct callers
    only) falls back to reading the flag in the caller's thread.

    Never raises: a failure here falls through to the normal
    turn, never breaks it.
    """
    try:
        if voice is None:
            from .voice_origin import voice_turn_active
            voice = voice_turn_active()
        if not voice:
            return False, None
    except Exception:  # noqa: BLE001 — no voice context, no match
        return False, None
    try:
        dispatch = _MINI_ORB_VOICE_INJECT.get("dispatch")
        if dispatch is None:
            return False, None
        if matches_mini_orb_point(text):
            return _consumed_from(dispatch("point"), _POINT_FALLBACK)
        target = matches_mini_orb_click(text)
        if target is not None:
            return _consumed_from(dispatch("click", target),
                                  _CLICK_FALLBACK)
        answer = matches_mini_orb_answer(text)
        if answer is not None:
            outcome = dispatch("answer", text)
            if not isinstance(outcome, dict) or not outcome.get("handled"):
                # No ask pending (or the dispatch failed): the
                # "yes"/"no" belongs to someone else's question.
                return False, None
            return True, _message_from(outcome, _ANSWER_FALLBACK)
        return False, None
    except Exception:  # noqa: BLE001 — fall through to the turn
        return False, None
