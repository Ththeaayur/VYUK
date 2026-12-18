"""Taint state and lifecycle (split from core/injection.py, B9).

SECURITY SEAM: every taint global (_tainted, _taint_source,
_taint_kind, _taint_segment_counter, _sources_seen, _taint_sources,
_in_flight, _clear_pending, _taint_lock) and every writer and reader
of those globals lives in THIS module. Splitting writers from
readers would silently break the defence (a reader in another module
would see its own module's untouched globals). The lock travels with
the state it guards.
"""

from __future__ import annotations

import json
import re
import threading

# INTENTIONAL: cross-part names from the defining modules (functions,
# never mutable state).
from .injection_scan import (
    looks_like_injection,
    match_injection,
    normalize_for_screen,
)
from .injection_secondpass import (
    _classifier_decoded_screen_hit,
    _classifier_escalates,
)

# Taint state. Module-level on purpose: producers (browser worker,
# Google fetch, OCR) and consumers (session clients, the executor)
# live on different threads and in different modules; the session is
# the unit of trust, and VYUK runs one session at a time.
# --------------------------------------------------------------------- #

_taint_lock = threading.Lock()
_tainted = False
_taint_source: str | None = None
# Taint kind (v5.46, programme item 2, D-C1/D-C2): None while
# untainted, "soft" for provenance-only taint, "hard" once the
# pattern screen has tripped. Sticky in one direction only: a
# pattern hit upgrades soft -> hard; nothing downgrades hard
# except a clear (clear_taint / _apply_clear resets to None).
_taint_kind: str | None = None
# Segment counter (v5.46, programme item 2): incremented on
# EVERY _apply_clear, so a scoped approval granted in one
# session-segment can be bound to it (core/funnel/tools_gate.py screen scope)
# and can never silently revive in the next segment after a
# clear + fresh note. Exposed as taint_segment().
_taint_segment_counter = 0

# Soft-taint sources (v5.46, programme item 2, D-C2): the
# external-content classes whose mere ARRIVAL soft-taints the
# session even when the pattern screen does not trip. Built from
# a caller audit of every note_untrusted / wrap_untrusted call
# site in the tree (labels are the exact strings producers pass):
#   web       — "web page" (core/browser, producer seam),
#               "RSS feed" (producer seam), "web search" and
#               "news search" (tools' internal web producers)
#   email     — "email" (google_services, skills_productivity_day),
#               "email attachment" (tools download handler +
#               producer seam)
#   documents — "file", "image file" (producer seam)
#   calendar  — "calendar" (google_services,
#               skills_productivity_day)
#   screen    — "screen text" (OCR: tools, control,
#               local_client), "screen description" (the local
#               client's VLM description OF a frame — a
#               description of screen pixels is screen content),
#               "image" (note_image_frame)
# Deliberately EXCLUDED — provenance is recorded but NO soft
# taint is set: the user's own machine-state sources "command
# output", "window controls", "window title", "filenames" and
# "clipboard". Their text is produced ON the user's machine by
# actions the user asked VYUK to take (run this command, list
# these files), not delivered from an outside author; soft-
# tainting them would popup-gate the session after nearly every
# tool result and train the user to wave popups through. They
# stay enveloped and pattern-screened exactly as before — a
# pattern hit in any of them still hard-taints.
_SOFT_TAINT_SOURCES = frozenset({
    "web page", "RSS feed", "web search", "news search",
    "email", "email attachment",
    "file", "image file",
    "calendar",
    "screen text", "screen description", "image",
    "clipboard", "contacts", "device names",
    "phone notifications", "event log",
})


def _is_soft_taint_source(source: str) -> bool:
    """True when `source` is a soft-taint source: an exact label
    in _SOFT_TAINT_SOURCES, or any MCP source (Tier 4, T2 — the
    MCP seam wraps content as f"mcp:{server}", which never
    matches an exact label, so third-party MCP content met no
    gate at all; the server name after the prefix is untrusted
    configuration, never a reason to exempt it)."""
    if not source:
        return False
    return source in _SOFT_TAINT_SOURCES or source.startswith("mcp:")
# Provenance (v5.45, H18): EVERY source seen this session-segment,
# in first-seen order, and the subset that actually tainted. The
# single first-source above stays the headline (taint_source());
# the lists let a refusal name everything that fed the session.
_sources_seen: list[str] = []
_taint_sources: list[str] = []

# Tainted passages (loophole batch 5, L-25): the actual TEXT of
# each noted piece of untrusted content, kept so the speech guard
# (core/speech_guard.py) can attribute a quote to its source —
# or refuse an instruction span — instead of speaking it as
# VYUK's own words. One entry per note: {"source", "text"}.
# Capped: 8 passages, 2000 characters each (16 KB worst case);
# the oldest drops when the cap is hit. Cleared on every
# _apply_clear, with the rest of the taint state. All taint state
# lives in this module — this list included.
_TAINTED_PASSAGES: list[dict] = []
_MAX_TAINTED_PASSAGES = 8
_MAX_TAINTED_PASSAGE_CHARS = 2000

# Provenance flags (Phase 18 §2, D-PROV-1): one entry per HARD
# pattern hit — {"source", "gloss", "segment", "passage_hash"} —
# capped like the passages (8). A flag is the product, not the
# popup: the user is TOLD the page tried to instruct VYUK, in
# plain words, whether or not any action follows. Deduped by
# (source, gloss, passage hash): one flag per tainted passage,
# so a long tainted page does not spam. The flag's sentence is
# built by provenance_flag_sentence() — the gloss names the
# action, never a quote of the attacker's text. Flags are
# delivered once: drain_provenance_flags() (read by the speech
# guard) returns and clears them; they are also written to the
# audit chain (kind "provenance-flag") and to the human activity
# feed at record time, so a text session sees them without any
# speech. Cleared on every _apply_clear, with the rest of the
# taint state.
_PROVENANCE_FLAGS: list[dict] = []
_MAX_PROVENANCE_FLAGS = 8

# How each source reads in a flag sentence ("This page tried to
# tell me to …"). Unknown sources read as "This content".
_FLAG_SOURCE_LABELS = {
    "web page": "This page",
    "RSS feed": "This feed",
    "web search": "This search result",
    "news search": "This search result",
    "email": "This email",
    "email attachment": "This email attachment",
    "file": "This file",
    "image file": "This image",
    "calendar": "This calendar entry",
    "screen text": "The text on screen",
    "screen description": "The text on screen",
    "image": "This image",
    "command output": "This command output",
    "window controls": "The text on screen",
    "window title": "The window title",
    "filenames": "These filenames",
    "clipboard": "The clipboard content",
}
# Taint-clear deferral (v5.45, H18): a clear must never outrun a
# tool still executing — a result landing mid-turn could re-taint
# (or be judged) under trust state that was cleared beneath it.
# ToolRegistry.execute() brackets handler runs with
# begin_execution()/end_execution(); clear_taint() while the
# counter is non-zero is QUEUED and applied when the funnel drains.
_in_flight = 0
_clear_pending = False
_note_generation = 0
_clear_pending_generation = 0


def _remember_source(source: str, tainting: bool) -> None:
    """Provenance bookkeeping; caller holds _taint_lock."""
    if source and source not in _sources_seen:
        _sources_seen.append(source)
    if tainting and source and source not in _taint_sources:
        _taint_sources.append(source)


def _flag_source_label(source: str) -> str:
    """How a taint source reads in a flag sentence."""
    return _FLAG_SOURCE_LABELS.get(str(source or ""), "This content")


def provenance_flag_sentence(flag: dict) -> str:
    """One flag -> its plain-words sentence. The gloss names the
    action the content tried to get VYUK to do; a flag whose
    gloss is wrong (or missing) still flags, and says "to do
    something" rather than guessing the action (§2g). Never a
    quote of the attacker's text."""
    if not isinstance(flag, dict):
        return ""
    label = _flag_source_label(flag.get("source"))
    gloss = str(flag.get("gloss") or "").strip() or "do something"
    return (f"{label} tried to tell me to {gloss} — "
            "I'm ignoring it.")


def _record_provenance_flag(source: str, gloss: str | None,
                            passage_text: str) -> dict | None:
    """Record one hard-taint flag (D-PROV-1), deduped by
    (source, gloss, passage). Caller holds _taint_lock. Returns
    the flag, or None when it is a duplicate. Never raises: the
    flag must never break the producer that noted the content.
    The chain entry + activity line are written best-effort
    outside the lock by the caller (see note_untrusted)."""
    import hashlib

    digest = hashlib.sha256(
        str(passage_text or "").encode("utf-8")).hexdigest()[:16]
    flag = {"source": str(source or "untrusted content"),
            "gloss": gloss or "do something",
            "segment": _taint_segment_counter,
            "passage_hash": digest}
    for existing in _PROVENANCE_FLAGS:
        if (existing.get("source") == flag["source"]
                and existing.get("gloss") == flag["gloss"]
                and existing.get("passage_hash") == digest):
            return None
    _PROVENANCE_FLAGS.append(flag)
    while len(_PROVENANCE_FLAGS) > _MAX_PROVENANCE_FLAGS:
        _PROVENANCE_FLAGS.pop(0)
    return flag


def _publish_provenance_flag(flag: dict) -> None:
    """Write one flag where the user can see it (D-PROV-1): the
    audit chain (kind "provenance-flag", so the ledger §1 shows
    it as a non-egress event) and the human activity feed (the
    text-session form). Best-effort, never raising — a flag
    that cannot be published is still in _PROVENANCE_FLAGS for
    the speech guard to drain."""
    sentence = provenance_flag_sentence(flag)
    try:
        from . import audit_chain as _chain

        _chain.append("provenance-flag", {
            "source": flag.get("source"),
            "gloss": flag.get("gloss"),
            "segment": flag.get("segment"),
            "sentence": sentence})
    except Exception:  # noqa: BLE001 — the flag still stands
        pass
    try:
        from . import record_family as _rf

        _rf.log_activity_human(sentence)
    except Exception:  # noqa: BLE001 — the chain entry stands
        pass


def provenance_flags() -> list[dict]:
    """A copy of the current segment's flags, oldest first.
    Empty when no hard-taint hit has fired since the last
    clear. The speech guard reads this — never the raw list."""
    with _taint_lock:
        return [dict(f) for f in _PROVENANCE_FLAGS]


def drain_provenance_flags() -> list[dict]:
    """Return the pending flags AND clear them (the speech
    guard's delivery: a flag is spoken once, with the next
    reply after the hit). A flag that fires again later is a
    new flag — dedup by passage, not by gloss alone."""
    with _taint_lock:
        flags = [dict(f) for f in _PROVENANCE_FLAGS]
        _PROVENANCE_FLAGS.clear()
        return flags


# Planner step screen (Phase 18 §2, D-PROV-2): a planned step
# is refused when it is PROVEN to come from tainted content —
# an envelope marker in the step text, or a >=20-char sentence
# of the step text contained in (or containing) a retained
# tainted passage, normalised either way. The 20-char floor is
# the same as speech_guard._match_passage: a short shared phrase
# cannot condemn a step the planner wrote itself.
#
# Provenance is the test, not resemblance: the planner passes
# the user's own goal text as `user_text` — a matched sentence
# that also appears in the user's words came from the USER, not
# the page, so the step is NOT refused (the owner pasting a page
# into their own command and asking to follow it is their
# instruction; the executor's confirm gate still applies to the
# action itself). Without `user_text` the screen is
# conservative: any match refuses.
#
# This screen is a SECOND layer, not the defence: a step that
# merely performs the action a tainted page ordered (an email
# address, with no quoted sentence) does not match by text —
# but it still meets the hard-taint executor gate, which
# requires a human OK for every state-changing tool. The
# screen catches the step that CARRIES tainted text, before
# the gate. Never raises.
_MIN_STEP_PASSAGE_CHARS = 20
_STEP_ENVELOPE_RE = re.compile(r"\[untrusted\u200b?")
_STEP_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")


def _step_sentences(norm: str) -> list[str]:
    return [p.strip() for p in _STEP_SENTENCE_SPLIT_RE.split(norm)
            if len(p.strip()) >= _MIN_STEP_PASSAGE_CHARS]


def _flag_for_source(source: str) -> dict:
    """The recorded flag for a source (this segment), or a
    synthesised one — a soft-tainted passage has no hard flag,
    but the step that quotes it is still refused, and the
    refusal still needs a sentence. Gloss "do something": the
    screen must not guess the action (§2g)."""
    with _taint_lock:
        for flag in reversed(_PROVENANCE_FLAGS):
            if (flag.get("source") == source
                    and flag.get("segment") == _taint_segment_counter):
                return dict(flag)
    return {"source": source, "gloss": "do something",
            "segment": _taint_segment_counter, "passage_hash": ""}


def _step_string_leaves(value, out: list) -> None:
    """The string leaves of planned args, recursively — the
    quoted content a step carries. The JSON wrapper (tool name
    + braces + keys) would break sentence containment against
    a passage, so matching runs over the leaves themselves as
    well as the whole step text."""
    if isinstance(value, str):
        out.append(value)
    elif isinstance(value, dict):
        for item in value.values():
            _step_string_leaves(item, out)
    elif isinstance(value, (list, tuple, set)):
        for item in value:
            _step_string_leaves(item, out)


def step_from_tainted_content(tool: str, args,
                              user_text: str = "") -> dict | None:
    """The provenance flag a planned step violates, or None.
    Step text = tool name + JSON of the args. Refuses only on
    (a) an envelope marker in the step text, or (b) a
    >=20-char sentence of the step's string leaves (or the
    whole step text) contained in (or containing) a retained
    tainted passage sentence. A match that is also in
    `user_text` is user provenance, not a refusal."""
    try:
        step_text = (f"{tool or ''} "
                     f"{json.dumps(args, default=str, ensure_ascii=False)}")
    except Exception:  # noqa: BLE001 — the step is still screenable
        step_text = f"{tool or ''} {args!r}"
    try:
        # normalize_for_screen does not lowercase; the screen
        # lowercases too (a capitalised quote is the same quote).
        norm = normalize_for_screen(step_text).lower()
        user_norm = (normalize_for_screen(user_text).lower()
                     if user_text else "")
        leaves: list[str] = []
        _step_string_leaves(args, leaves)
        leaf_norms = [normalize_for_screen(leaf).lower()
                      for leaf in leaves]
    except Exception:  # noqa: BLE001 — fail open on a broken screen
        return None
    if _STEP_ENVELOPE_RE.search(norm):
        return _flag_for_source("envelope")
    with _taint_lock:
        passages = [dict(p) for p in _TAINTED_PASSAGES]
    for passage in passages:
        try:
            p_norm = normalize_for_screen(passage.get("text", "")).lower()
        except Exception:  # noqa: BLE001
            continue
        candidates = [c for c in leaf_norms + [norm]
                      if len(c) >= _MIN_STEP_PASSAGE_CHARS]
        candidates += _step_sentences(norm)
        p_sentences = _step_sentences(p_norm) + [p_norm]
        matched_sentence = None
        for sentence in candidates:
            if len(sentence) < _MIN_STEP_PASSAGE_CHARS:
                continue
            for p_sentence in p_sentences:
                if sentence in p_sentence or p_sentence in sentence:
                    matched_sentence = sentence
                    break
            if matched_sentence is not None:
                break
        if matched_sentence is None:
            continue
        # Provenance check: the MATCHED sentence, in the user's
        # own text, means the step came from the user, not the
        # page. (Any other sentence in the step does not clear
        # this one.)
        if user_norm and matched_sentence in user_norm:
            return None
        return _flag_for_source(str(passage.get("source", "")))
    return None


def note_untrusted(source: str, text: str) -> None:
    """Records a piece of external content. If it screens as an
    injection attempt, the session taints HARD (and remembers the
    FIRST tainting source — later sources don't overwrite the
    evidence). The source is remembered in the provenance list
    either way (unchanged by v5.46).

    v5.46 (programme item 2, D-C2): with NO pattern hit, content
    from an external-content source (_SOFT_TAINT_SOURCES) now
    taints SOFT — arrival alone is grounds for caution on
    high-impact actions, because the pattern screen honestly
    misses paraphrased instructions. A later pattern hit
    upgrades soft to hard; hard never downgrades until a clear.
    Machine-state sources outside the set keep the pre-v5.46
    behaviour exactly: provenance only, no taint without a hit.

    v5.49 (programme item 37): the second-pass classifier may
    additionally escalate ANY provenance-only content — including
    those excluded machine-state sources — to SOFT when its
    heuristic score reaches threshold. Soft only, never hard."""
    global _tainted, _taint_source, _taint_kind
    hit = False
    gloss = None
    screen_error = False
    try:
        hit, gloss = match_injection(text)
    except Exception:  # noqa: BLE001 — the screen must never break a producer
        # Tier 4, T3: a screening error soft-taints (fail closed)
        # instead of recording the content clean.
        hit = False
        gloss = None
        screen_error = True
    # Second pass (v5.49, programme item 37): consulted ONLY when
    # the screen did not trip — a pattern hit is hard regardless
    # of the classifier, and the classifier can never soften it.
    classifier_soft = False
    decoded_hard = False
    if not hit:
        try:
            classifier_soft = bool(_classifier_escalates(text))
        except Exception:  # noqa: BLE001 — same never-break rule
            classifier_soft = False
        try:
            decoded_hard = bool(_classifier_decoded_screen_hit(text))
        except Exception:  # noqa: BLE001 — same never-break rule
            decoded_hard = False
    # Tier 4, T1: the soft-taint decision is computed BEFORE
    # recording provenance, so a source that soft-taints is
    # recorded in _taint_sources (taint_sources() used to omit
    # every soft-tainted source).
    soft_tainted = (
        _is_soft_taint_source(source) or classifier_soft or screen_error
    )
    _new_flag = None
    global _note_generation
    with _taint_lock:
        _note_generation += 1
        _remember_source(source, hit or soft_tainted or decoded_hard)
        if hit or decoded_hard:
            # Tier 4, P1: a base64 payload that trips the real
            # screen on decode is a hard signal, exactly like the
            # same instruction in plaintext — the classifier's
            # "soft only" ceiling applies to its heuristic score,
            # never to a decoded pattern hit.
            if not _tainted:
                _tainted = True
                _taint_source = source
            _taint_kind = "hard"
            # Phase 18 §2 (D-PROV-1): the flag — recorded here,
            # published below (outside the lock: the chain write
            # must never hold the taint lock).
            try:
                _new_flag = _record_provenance_flag(
                    source, gloss, text)
            except Exception:  # noqa: BLE001 — the taint stands
                _new_flag = None  # without the flag; the gate
        elif not _tainted and soft_tainted:
            # v5.46 provenance soft taint, plus the classifier's
            # one taint power (v5.49 item 37): heuristic suspicion
            # escalates even an excluded machine-state source to
            # SOFT. It can never produce "hard" here.
            _tainted = True
            _taint_source = source
            _taint_kind = "soft"
        # Loophole batch 5 (L-25): retain the passage itself, so
        # the speech guard can attribute a quote to this source
        # or refuse an instruction span in it. Retained whether
        # or not the screen tripped — provenance-only content is
        # still untrusted, and a quote of it still needs its
        # source named. Capped (8 passages, 2000 chars each);
        # the oldest drops when the cap is hit.
        if text and str(text).strip():
            passage = str(text)[:_MAX_TAINTED_PASSAGE_CHARS]
            _TAINTED_PASSAGES.append(
                {"source": str(source or "untrusted content"),
                 "text": passage})
            while len(_TAINTED_PASSAGES) > _MAX_TAINTED_PASSAGES:
                _TAINTED_PASSAGES.pop(0)
    # Outside the lock: publish a new flag (chain + activity
    # feed) so the user learns the page tried, whether or not
    # any action follows. A duplicate hit records nothing new.
    if _new_flag is not None:
        try:
            _publish_provenance_flag(_new_flag)
        except Exception:  # noqa: BLE001 — the flag still stands
            pass


def note_image_frame() -> None:
    """A frame (screenshot / shared screen / camera still) was just
    handed to a brain (v5.45, H12). Images are untrusted content
    the text screen cannot read — text baked into pixels is the
    classic visual injection — so delivery itself taints the
    session with source "image". Text-only deliveries don't come
    here: their OCR text is enveloped and screened as text
    instead.

    v5.46 (programme item 2, D-C1): frame taint is PROVENANCE
    taint — no pattern ever matched — so it is now SOFT, not
    hard (this amends H12's delivery-equals-a-hit rule for
    frames only). A session that has merely SEEN a frame can
    keep navigating inside a scoped approval; high-impact
    actions still ask, and a pattern hit in real text upgrades
    the session to hard as before."""
    global _tainted, _taint_source, _taint_kind, _note_generation
    with _taint_lock:
        _note_generation += 1
        _remember_source("image", True)
        if not _tainted:
            _tainted = True
            _taint_source = "image"
            _taint_kind = "soft"


def tainted() -> bool:
    """Whether untrusted content has tainted this session since
    the last genuine user message — True for BOTH kinds (soft
    provenance taint and hard pattern taint, v5.46 item 2)."""
    with _taint_lock:
        return _tainted


def taint_kind() -> str | None:
    """The taint kind (v5.46, programme item 2): "hard" when the
    pattern screen tripped, "soft" for provenance-only taint,
    None when untainted. The executor's tiering keys on this."""
    with _taint_lock:
        return _taint_kind


def taint_segment() -> int:
    """The current session-segment number (v5.46, programme
    item 2): incremented on every clear, so approvals bound to
    a segment (core/funnel/tools_gate.py screen scope) die with it."""
    with _taint_lock:
        return _taint_segment_counter


def taint_source() -> str | None:
    """The producer source ("web page", "email", …) that first
    tainted the session, or None when untainted."""
    with _taint_lock:
        return _taint_source


def taint_sources() -> list[str]:
    """Every source that tainted this session-segment, first-seen
    order (H18) — the refusal message can name them all."""
    with _taint_lock:
        return list(_taint_sources)


def sources_seen() -> list[str]:
    """Every untrusted source seen this session-segment, tainting
    or not, first-seen order (H18 provenance)."""
    with _taint_lock:
        return list(_sources_seen)


def in_flight() -> int:
    """How many tool executions are inside the funnel right now."""
    with _taint_lock:
        return _in_flight


def clear_pending() -> bool:
    """True when a clear_taint() is queued behind in-flight tools."""
    with _taint_lock:
        return _clear_pending


def begin_execution() -> None:
    """Mark one tool execution in flight (the execute() funnel)."""
    global _in_flight
    with _taint_lock:
        _in_flight += 1


def end_execution() -> None:
    """Mark one tool execution finished; a queued clear applies
    the moment the last in-flight execution drains."""
    global _in_flight
    with _taint_lock:
        _in_flight = max(0, _in_flight - 1)
        drain = _in_flight == 0 and _clear_pending
    if drain:
        _drain_clear()


class ExecutionBracket:
    """Exactly-once end ownership for one bracketed execution
    (audit fix A5, master P1-3 nuance).

    The funnel's deadline worker and its caller race: the worker
    finishes while the caller is deciding it timed out. The old
    boolean handoff lost that race — a handler finishing between
    join() returning and the caller's timeout flag being set left
    the bracket begun-but-never-ended (begin=1, end=0), stalling
    every queued taint clear. This protocol resolves every
    interleaving under one lock to exactly one ender:

    - worker_finished(): the worker's finally. Returns True only
      when the caller already returned on timeout (the worker
      must end); otherwise records "handler_done" and returns
      False (the caller ends).
    - caller_timed_out(): the caller's timeout decision. Returns
      (caller_ends_now, worker_owns): when the handler already
      finished in the race window, the caller ends immediately;
      otherwise the worker owns the end.
    - caller_finished(): the caller's finally. Returns True
      unless the worker owns the end or it already ended.

    Every path — success, failure, timeout, cancellation — ends
    the bracket exactly once: exactly one of the three methods
    returns True across the whole execution, and later calls
    return False. end_execution() itself is still the caller's
    job; this class only decides WHO calls it.
    """

    def __init__(self) -> None:
        import threading as _threading

        self._lock = _threading.Lock()
        # "caller" | "worker" | "handler_done" | "ended"
        self._mode = "caller"

    def worker_finished(self) -> bool:
        with self._lock:
            if self._mode == "worker":
                self._mode = "ended"
                return True
            if self._mode == "caller":
                self._mode = "handler_done"
            return False

    def caller_timed_out(self) -> tuple[bool, bool]:
        with self._lock:
            if self._mode == "handler_done":
                self._mode = "ended"
                return True, False
            self._mode = "worker"
            return False, True

    def caller_finished(self) -> bool:
        with self._lock:
            if self._mode in ("caller", "handler_done"):
                self._mode = "ended"
                return True
            return False


def _apply_clear(expected_generation=None) -> None:
    global _tainted, _taint_source, _clear_pending
    global _taint_kind, _taint_segment_counter
    with _taint_lock:
        if (expected_generation is not None
                and _note_generation != expected_generation):
            _clear_pending = False
            _taint_segment_counter += 1
            return
        _tainted = False
        _taint_source = None
        # v5.46 (programme item 2): a clear resets the kind and
        # closes the segment — segment-bound approvals (screen
        # scope) must not survive into the next segment.
        _taint_kind = None
        _taint_segment_counter += 1
        _taint_sources.clear()
        _sources_seen.clear()
        _TAINTED_PASSAGES.clear()
        _PROVENANCE_FLAGS.clear()
        _clear_pending = False


def tainted_passages() -> list[dict]:
    """The retained tainted passages (loophole batch 5, L-25):
    a copy of {"source", "text"} per noted piece of untrusted
    content, oldest first. Empty when nothing was noted since
    the last clear. The speech guard reads this — never the
    raw taint globals."""
    with _taint_lock:
        return [dict(p) for p in _TAINTED_PASSAGES]


def _drain_clear() -> None:
    global _clear_pending, _taint_segment_counter
    with _taint_lock:
        if not _clear_pending:
            return
        _clear_pending = False
        if _note_generation != _clear_pending_generation:
            _taint_segment_counter += 1
            return
        generation = _clear_pending_generation
    _apply_clear(expected_generation=generation)


def clear_taint(force: bool = False) -> bool:
    """A genuine user message arrived: the user is driving again, so
    the standing taint lifts. Called by the session clients (typed
    text / transcribed speech / fresh session start) — never by
    producers, never for VYUK-internal bracketed injections.

    H18: while a tool execution is in flight the clear is QUEUED,
    not applied — it lands when the funnel drains (end_execution),
    so a clear can never outrun a tool still executing. Returns
    True when the taint is clear on return, False when the clear
    was deferred. force=True (session teardown / tests) clears
    immediately regardless."""
    global _clear_pending, _clear_pending_generation
    if force:
        _apply_clear()
        return True
    with _taint_lock:
        if _in_flight > 0:
            _clear_pending = True
            _clear_pending_generation = _note_generation
            return False
    _apply_clear()
    return True
