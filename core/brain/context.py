"""Wave 8 (v5.63) — context-discipline trio, in brief order BN-5-3 -> 5-1 -> 5-2.

(1) Per-stream token ledger + hard budgets + pre-flight check before
    every brain call. The ledger IS the INV-1 payload budget's
    runtime twin: it mirrors the fitted-payload constants already in
    the tree — it invents no numbers. Sources read from the tree:

    * ``ToolRegistry._GEMINI_DECL_BUDGET = 240_000`` bytes
      (``core/funnel/tools_registry.py``; measured Live-API cliff:
      250,023 B turn fine, 268,817 B fail every turn).
      At the codebase's own chars-per-token heuristic
      (``_est_tokens`` counts ``ceil(chars / 3.2)``, see
      ``core/voice/local_client.py``), 240,000 B ≈ 75,000 est. tokens.
    * ``_OLLAMA_TOOLS_BUDGET = 80_000`` bytes
      (``core/voice/local_client.py``) ≈ 25,000 est. tokens — the
      comment there states the conversion explicitly.
    * Memory block cap 6,000 chars (INV-8; ``core/memory/memory.py``,
      ``get_memory_context_prompt(max_chars=6000)``)
      ≈ 1,875 est. tokens at /3.2.
    * The actually-shipped fitted payload, 229,785 B
      (``core/funnel/tools_registry.py`` docstring), is the live
      tools-stream measurement the ledger checks against; the
      240,000 B budget is the hard ceiling above it.

    Budgets are HARD: a pre-flight violation is reported, never
    silently trimmed — trimming would hide headroom spend (the
    §8 S-5 fence: invisible headroom spend breaks fixtures).
    The caller decides (drop a stream, shorten history, refuse).

(2) Prompt-cache-first assembly. The stable prefix (system prompt
    + tool declarations + pinned memory) is assembled byte-identical
    every call: same parts in the same order produce the same bytes
    and the same cache key, so a prompt cache can hit. Any change
    to a stable part changes the key — the cache never serves a
    stale prefix silently.

(3) Shipped-agent compaction, GATED. Threshold
    summarise-and-restart plus per-step tool-output clearing inside
    run_goal ship behind an explicit flag (default OFF). Compaction
    enables ONLY after a session-replay eval harness run passes
    (see :func:`evaluate_compaction` and :func:`enable_compaction`):
    no eval pass, no enablement — the gate is code, not policy.

No new dependencies, no telemetry, stdlib only. The coordinator
wires :func:`preflight_check` in front of every brain call and the
compaction hooks into run_goal's step loop; this module itself
calls no brain and executes no tool.

Versioned strings introduced by this module (pre-pinned to 5.63):
``WAVE_VERSION = "5.63"`` (module marker only — NOT the product
version; ``core/version.py`` stays 5.62.0 until coordinator assembly).
"""

from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass, field
from typing import Any, Optional

WAVE_VERSION = "5.63"

# --- (1) Ledger: mirrored constants (sources in the module docstring) ---
CHARS_PER_TOKEN = 3.2  # the codebase's own heuristic (local_client)
GEMINI_DECL_BUDGET_BYTES = 240_000  # tools_registry._GEMINI_DECL_BUDGET
GEMINI_DECL_BUDGET_TOKENS = 75_000  # 240_000 / 3.2
OLLAMA_TOOLS_BUDGET_BYTES = 80_000  # local_client._OLLAMA_TOOLS_BUDGET
OLLAMA_TOOLS_BUDGET_TOKENS = 25_000  # stated in the local_client comment
FITTED_PAYLOAD_BYTES = 229_785  # shipped fitted payload (registry docstring)
MEMORY_BLOCK_CHARS = 6_000  # INV-8 memory cap (memory.py default)
MEMORY_BLOCK_TOKENS = 1_875  # 6_000 / 3.2

#: Hard per-stream token budgets, keyed by stream name. A stream
#: over budget fails pre-flight; it is never silently trimmed.
HARD_BUDGETS_TOKENS = {
    "tools_gemini": GEMINI_DECL_BUDGET_TOKENS,
    "tools_ollama": OLLAMA_TOOLS_BUDGET_TOKENS,
    "memory": MEMORY_BLOCK_TOKENS,
    "history": 8_000,   # standing history allowance; caller-settable
    "system": 4_000,    # standing system-prompt allowance; caller-settable
}


def estimate_tokens(text: str) -> int:
    """Estimated tokens for ``text`` under the codebase heuristic."""
    if not text:
        return 0
    return math.ceil(len(text) / CHARS_PER_TOKEN)


@dataclass
class StreamUsage:
    name: str
    chars: int = 0
    tokens: int = 0
    calls: int = 0

    def add(self, text: str) -> None:
        self.chars += len(text)
        self.tokens += estimate_tokens(text)
        self.calls += 1


class TokenLedger:
    """Per-stream token ledger with hard budgets.

    One ledger per brain session. ``record(stream, text)`` accounts
    a payload; :meth:`preflight` checks a proposed call's streams
    against :data:`HARD_BUDGETS_TOKENS` (plus any caller overrides)
    BEFORE the brain call is made. ``over_budget`` lists violations;
    an empty list means the call may proceed.
    """

    def __init__(self, budgets: Optional[dict[str, int]] = None):
        self.budgets = dict(HARD_BUDGETS_TOKENS)
        if budgets:
            self.budgets.update(budgets)
        self.streams: dict[str, StreamUsage] = {}

    def record(self, stream: str, text: str) -> StreamUsage:
        usage = self.streams.setdefault(stream, StreamUsage(name=stream))
        usage.add(text)
        return usage

    def preflight(self, payload: dict[str, str]) -> dict:
        """Pre-flight check before a brain call. ``payload`` maps
        stream name -> text that would be sent. Returns
        ``{"ok": bool, "violations": [...], "totals": {...}}`` where
        each violation names the stream, its tokens, and its budget.
        A violation blocks the call; the caller must shrink a stream
        or refuse — never trim silently."""
        violations = []
        totals = {}
        for stream, text in payload.items():
            tokens = estimate_tokens(text)
            totals[stream] = tokens
            budget = self.budgets.get(stream)
            if budget is not None and tokens > budget:
                violations.append({
                    "stream": stream, "tokens": tokens, "budget": budget,
                    "over_by": tokens - budget,
                })
        return {"ok": not violations, "violations": violations,
                "totals": totals}

    def check_and_record(self, payload: dict[str, str]) -> dict:
        """Pre-flight, then record only if the call is allowed."""
        report = self.preflight(payload)
        if report["ok"]:
            for stream, text in payload.items():
                self.record(stream, text)
        return report

    def summary(self) -> dict:
        return {name: {"chars": u.chars, "tokens": u.tokens,
                       "calls": u.calls}
                for name, u in sorted(self.streams.items())}


def preflight_check(payload: dict[str, str],
                    budgets: Optional[dict[str, int]] = None) -> dict:
    """Standalone pre-flight check (no ledger needed)."""
    return TokenLedger(budgets=budgets).preflight(payload)


# --- (2) Prompt-cache-first assembly -----------------------------------
@dataclass
class CachedPrompt:
    """An assembled prompt: byte-identical stable prefix + suffix."""
    prefix: bytes
    suffix: str
    cache_key: str

    @property
    def prefix_text(self) -> str:
        return self.prefix.decode("utf-8")


def assemble_prompt(stable_parts: list[str], suffix: str) -> CachedPrompt:
    """Assemble a prompt cache-first.

    ``stable_parts`` are joined in order with a single ``\\n`` and
    encoded as UTF-8; identical parts in identical order produce
    byte-identical prefixes and identical SHA-256 cache keys. The
    suffix (current turn, tool results) is never part of the prefix,
    so the cached prefix survives across turns unchanged.
    """
    prefix = "\n".join(stable_parts).encode("utf-8")
    key = hashlib.sha256(prefix).hexdigest()
    return CachedPrompt(prefix=prefix, suffix=suffix, cache_key=key)


def prefix_is_stable(previous: CachedPrompt,
                     stable_parts: list[str]) -> bool:
    """True iff re-assembling ``stable_parts`` reproduces the cached
    prefix byte-for-byte. Any drift invalidates the cache entry."""
    return assemble_prompt(stable_parts, "").cache_key == previous.cache_key


# --- (3) Gated compaction ----------------------------------------------
#: Compaction ships GATED: False until an eval pass enables it.
COMPACTION_ENABLED = False


@dataclass
class CompactionConfig:
    """Threshold summarise-and-restart + per-step tool-output clearing.

    ``threshold_tokens``: history above this triggers a summarise
    (the summary replaces all but the newest ``keep_turns`` turns).
    ``clear_tool_outputs``: when True, per-step tool outputs older
    than ``keep_turns`` are dropped from the restarted session
    (their step records still live in the run checkpoint).
    """
    threshold_tokens: int = 8_000
    keep_turns: int = 4
    clear_tool_outputs: bool = True


@dataclass
class Turn:
    role: str  # "user" | "assistant" | "tool"
    text: str


def compact_session(turns: list[Turn], config: CompactionConfig,
                    summarise: Any, enabled: bool | None = None) -> dict:
    """Summarise-and-restart a session. GATED: refuses while the flag
    is off (returns ``{"enabled": False}`` and the session untouched).
    ``summarise`` is an injected callable (turns -> summary text);
    this module never calls a brain to summarise. Tool-output
    clearing drops old ``role == "tool"`` turns beyond keep_turns;
    the summary preserves the dropped turns' gist, per the caller.
    ``enabled`` overrides the process-wide gate for this call only
    (the eval harness passes True so it never has to flip the
    global — a concurrent compact_session on another thread must
    never see the gate open without a passing eval)."""
    if not (COMPACTION_ENABLED if enabled is None else enabled):
        return {"enabled": False, "turns": turns,
                "detail": "compaction gated: enable only after a "
                          "passing session-replay eval"}
    if estimate_tokens("\n".join(t.text for t in turns)) \
            <= config.threshold_tokens:
        return {"enabled": True, "turns": turns, "compacted": False,
                "detail": "under threshold; session unchanged"}
    keep = turns[-config.keep_turns:] if config.keep_turns > 0 else []
    dropped = turns[:len(turns) - len(keep)] if keep else list(turns)
    summary = summarise(dropped)
    new_turns = [Turn(role="assistant", text=f"[session summary] {summary}")]
    if config.clear_tool_outputs:
        keep = [t for t in keep if t.role != "tool"]
    new_turns.extend(keep)
    return {"enabled": True, "turns": new_turns, "compacted": True,
            "dropped": len(dropped), "summary": summary}


def evaluate_compaction(session: list[Turn], config: CompactionConfig,
                        summarise: Any) -> dict:
    """Session-replay eval harness: proves compaction before enablement.

    Replays ``session`` through compaction (with the gate temporarily
    honoured via a direct code path — the harness does NOT flip the
    global flag) and checks: (a) the compacted session is shorter
    in tokens when over threshold; (b) the newest user turn survives
    verbatim; (c) no tool output survives beyond keep_turns when
    clearing is on; (d) summarise was deterministic (same input ->
    same summary twice). Returns ``{"passed": bool, "checks": {...}}``.
    """
    checks: dict[str, bool] = {}
    over = estimate_tokens("\n".join(t.text for t in session)) \
        > config.threshold_tokens
    # Run the compaction logic with the gate bypassed for eval only
    # (passed as a parameter — the global flag is never flipped,
    # so a concurrent compact_session on another thread cannot see
    # the gate open without a passing eval).
    result = compact_session(session, config, summarise, enabled=True)
    compacted = result["turns"]
    checks["shorter_when_over_threshold"] = (
        not over or estimate_tokens("\n".join(t.text for t in compacted))
        < estimate_tokens("\n".join(t.text for t in session)))
    last_user = [t for t in session if t.role == "user"]
    checks["newest_user_turn_survives"] = (
        not last_user or any(t.text == last_user[-1].text
                             for t in compacted))
    if config.clear_tool_outputs and result.get("compacted"):
        tail_tools = [t for t in compacted[1:] if t.role == "tool"]
        checks["old_tool_outputs_cleared"] = len(tail_tools) == 0
    else:
        checks["old_tool_outputs_cleared"] = True
    # Dropped turns are exactly the session head above keep_turns —
    # the same slice compact_session summarised (tool-output clearing
    # only affects the kept tail, never the summary input). The slice
    # is computed from the kept tail's length, never from
    # len(session) - keep_turns directly: when keep_turns exceeds
    # the session length the whole session is kept and nothing was
    # dropped, while the direct slice would go negative and disagree
    # with compact_session (spurious eval failure).
    if result.get("compacted") and config.keep_turns > 0:
        keep = session[-config.keep_turns:]
        dropped = session[:len(session) - len(keep)]
    elif result.get("compacted"):
        dropped = session
    else:
        dropped = []
    checks["summarise_deterministic"] = (
        summarise(dropped) == result.get("summary")
        if result.get("compacted") else True)
    return {"passed": all(checks.values()), "checks": checks,
            "compacted_tokens": estimate_tokens(
                "\n".join(t.text for t in compacted)),
            "original_tokens": estimate_tokens(
                "\n".join(t.text for t in session))}


def enable_compaction(eval_report: dict) -> bool:
    """Enable compaction ONLY on a passing eval report. Returns the
    new flag state; a failing or missing report leaves it OFF."""
    global COMPACTION_ENABLED
    if isinstance(eval_report, dict) and eval_report.get("passed") is True:
        COMPACTION_ENABLED = True
    return COMPACTION_ENABLED


# ---------------------------------------------------------------------------
# Phase 14 (14e, C-14e-3) — the session's VYUK-owned turn list +
# referent resolution
# ---------------------------------------------------------------------------
#
# D-A58 (where the session lives): the live voice sessions keep
# ONE turn list each (``session._session_turns``, a list of
# context.Turn) — user turns fed at the turn-entry points
# (voice, after the directedness gate; typed, at send), assistant
# turns fed at the backend emission points (where the reply is
# appended to the backend's history + emitted + logged). The
# list is the referent resolver's evidence, and the brain's own
# history (local_client_builtin._history, the windowed model
# history) is a SEPARATE thing: this list is VYUK-owned, capped,
# and readable without a model call. The provider live session
# (Gemini) carries its own history server-side and is out of
# scope here — the local/lite/Groq sessions are the ones with a
# VYUK-owned list.
#
# D-A59 (the budget): the list is capped by COUNT (50 turns —
# ~2,000 tokens at most, far under the 8,000-token compaction
# threshold), so it cannot grow unbounded while compaction is
# gated off. compact_session_turns() wires the existing
# compact_session into the list — it runs only when compaction
# is enabled (a passing eval, see enable_compaction) AND the
# session supplies a summarise callable; in production both are
# absent, so it is a no-op. Compaction stays gated until a
# production summarise path exists + a real session-replay eval
# passes; the count cap is the enforcement until then.

#: Maximum turns kept in a session's list (count cap, D-A59).
SESSION_TURNS_CAP = 50


def note_session_turn(session, role: str, text: str):
    """Append one turn to the session's list (creating it on
    first use), capped at SESSION_TURNS_CAP. Never raises — a
    turn that cannot be recorded is dropped, never a broken
    turn. Returns the list."""
    try:
        turns = getattr(session, "_session_turns", None)
        if turns is None:
            turns = session._session_turns = []
        turns.append(Turn(role=str(role), text=str(text or "")))
        del turns[:-SESSION_TURNS_CAP]
        return turns
    except Exception:  # noqa: BLE001 — recording never breaks
        return []  # a turn


def session_turns(session) -> list[Turn]:
    """A copy of the session's turn list (never the live list)."""
    try:
        return list(getattr(session, "_session_turns", None) or [])
    except Exception:  # noqa: BLE001
        return []


def compact_session_turns(session, summarise) -> dict:
    """Run the existing compact_session over the session's list
    when the budget says so. A no-op (``{"enabled": False}``)
    while compaction is gated off or no summarise callable is
    supplied — the count cap (D-A59) is the enforcement until
    then. Returns compact_session's result dict."""
    try:
        turns = getattr(session, "_session_turns", None) or []
        if summarise is None:
            return {"enabled": False, "turns": turns,
                    "detail": "no summarise callable supplied"}
        result = compact_session(turns, CompactionConfig(), summarise)
        if result.get("compacted"):
            session._session_turns = result["turns"]
        return result
    except Exception:  # noqa: BLE001 — compaction never breaks
        return {"enabled": False, "turns": [],  # a session
                "detail": "compaction failed"}


def last_completed_chain() -> str | None:
    """The most recent COMPLETED task's turn text from the
    TaskLedger (the 10c resume record), or None when no task
    completed. The resolver's evidence for "do that again".
    Never raises; a broken ledger reads as no chain."""
    try:
        from .task_ledger import TaskLedger
        for record in reversed(TaskLedger().all_records() or []):
            if str((record or {}).get("state", "") or "") == "completed":
                text = str((record or {}).get("turn_text", "") or "")
                return text or None
        return None
    except Exception:  # noqa: BLE001
        return None


_ORDINALS = {
    "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5,
    "sixth": 6, "seventh": 7, "eighth": 8, "ninth": 9, "tenth": 10,
}
_REPEAT_PHRASES = (
    "do that again", "do it again", "run that again",
    "do that one more time", "do it one more time", "repeat that",
)
# NOTE: bare "do that" / "do it" are NOT repeat forms — "do that
# email" is a fresh command, not a repeat request. Only the
# "... again" / "repeat that" forms repeat.
_PERSON_VERBS = (
    "reply to", "message", "text", "call", "email", "write to",
    "phone",
)
# Person mentions come in two shapes: the name AFTER "from"
# ("from Mum", "email from Priya") and the name BEFORE a verb
# ("Mum emailed", "Dad called"). Capitalised non-people (days,
# months) are excluded — "from Monday" names no one.
_PERSON_AFTER = ("from",)
_PERSON_BEFORE_VERBS = (
    "emailed", "wrote", "called", "messaged", "texted",
)
_NON_PERSONS = frozenset({
    "Monday", "Tuesday", "Wednesday", "Thursday", "Friday",
    "Saturday", "Sunday", "January", "February", "March", "April",
    "May", "June", "July", "August", "September", "October",
    "November", "December", "Today", "Tomorrow", "Yesterday",
    "Christmas", "Easter",
})
_LIST_ITEM_RE = re.compile(r"^\s*(\d+)[.)]\s+(.+?)\s*$")
#: One person ("Mum", "Mary Smith") or a pair joined by "and"
#: ("Mum and Dad") — the resolver splits the pair, so a turn
#: naming two people reads as ambiguous, never as one of them.
_NAME_SPAN_RE = re.compile(
    r"([A-Z][a-z]+(?:\s+[A-Z][a-z]+)?"
    r"(?:\s+and\s+[A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)?)")


def _numbered_list_items(text: str) -> list[str]:
    """The items of a numbered list in `text` ("1. …" / "2) …"
    lines), in order. The assistant's spoken triage / list
    replies are the usual source."""
    items = []
    for line in str(text or "").splitlines():
        match = _LIST_ITEM_RE.match(line)
        if match:
            items.append(match.group(2))
    return items


def _person_mentions(text: str) -> list[str]:
    """Person names mentioned in `text`, in order, from the
    sender patterns the assistant's replies use ("from Mum",
    "Mum emailed", "call Priya"). A name is one or two
    capitalised words, never a day/month; the downstream tool
    resolves the name against contacts and asks on ambiguity —
    this function only names the referent, it never looks
    anyone up."""
    found: list[str] = []

    def _add(span):
        for part in str(span or "").split(" and "):
            name = part.strip()
            if name and name not in found \
                    and name not in _NON_PERSONS:
                found.append(name)

    lowered = str(text or "")
    for trigger in _PERSON_AFTER:
        for match in re.finditer(
                r"\b" + re.escape(trigger) + r"\s+"
                + _NAME_SPAN_RE.pattern, lowered):
            _add(match.group(1))
    for verb in _PERSON_BEFORE_VERBS:
        for match in re.finditer(
                _NAME_SPAN_RE.pattern + r"\s+"
                + re.escape(verb) + r"\b", lowered):
            _add(match.group(1))
    # A numbered list names its people too ("1. Mum — invoice
    # due Friday."): the leading name span of each item counts,
    # so "reply to him" after a three-person triage reads as
    # ambiguous, never as nobody mentioned.
    for line in lowered.splitlines():
        item = _LIST_ITEM_RE.match(line)
        if item:
            span = _NAME_SPAN_RE.match(item.group(2).strip())
            if span:
                _add(span.group(1))
    return found


def resolve_referent(turns: list[Turn], text: str, *,
                     last_chain=None) -> dict:
    """Resolve a referent in `text` against the session's turn
    list (C-14e-3). Deterministic, ask-don't-guess:

    - ``{"kind": "none"}`` — no referent form in the text; the
      turn proceeds untouched.
    - ``{"kind": "person", "name", "resolved_text"}`` — "reply
      to him/her/them" (or message/call/email + pronoun) with
      exactly ONE person mentioned in the most recent turn
      that names anyone; the pronoun is replaced by the name.
    - ``{"kind": "list_item", "index", "item", "resolved_text"}``
      — "the second one" (etc.) against the most recent
      numbered list in an assistant/tool turn; the phrase is
      replaced by the item's text.
    - ``{"kind": "repeat", "chain", "resolved_text"}`` — "do
      that again" against the last completed chain; the text
      becomes the chain's original command.
    - ``{"kind": "unresolved", "reason", "ask"}`` — a referent
      form IS present but cannot be resolved (no list, no
      person, an ambiguous person, no completed chain): the
      caller speaks `ask` and does NOT run the brain turn.
      Never guesses.

    `last_chain` is a callable returning the last completed
    chain's turn text (or None), or a plain string/None; the
    default reads the TaskLedger (last_completed_chain).
    Never raises — a broken resolution reads as "none".
    """
    try:
        spoken = str(text or "")
        lowered = " " + " ".join(spoken.lower().split()) + " "
        # -- repeat: "do that again" --------------------------------
        for phrase in _REPEAT_PHRASES:
            if f" {phrase} " in lowered or lowered.strip() == phrase:
                chain = (last_chain() if callable(last_chain)
                         else last_chain if last_chain is not None
                         else last_completed_chain())
                if chain:
                    return {"kind": "repeat", "chain": chain,
                            "resolved_text": str(chain)}
                return {"kind": "unresolved",
                        "reason": "no completed chain to repeat",
                        "ask": ("I don't have a finished task to "
                                "repeat — what should I do?")}
        # -- ordinal: "the second one" ------------------------------
        ordinal = None
        for word, number in _ORDINALS.items():
            if re.search(r"\bthe %s one\b" % word, lowered):
                ordinal = number
                break
        if ordinal is not None:
            for turn in reversed(turns or []):
                if turn.role not in ("assistant", "tool"):
                    continue
                items = _numbered_list_items(turn.text)
                if not items:
                    continue
                if ordinal <= len(items):
                    item = items[ordinal - 1]
                    return {"kind": "list_item", "index": ordinal,
                            "item": item,
                            "resolved_text": re.sub(
                                r"\bthe \w+ one\b", item, spoken,
                                count=1, flags=re.IGNORECASE)}
                return {"kind": "unresolved",
                        "reason": ("there are only %d in the list"
                                   % len(items)),
                        "ask": ("There are only %d in that list — "
                                "which one do you mean?"
                                % len(items))}
            return {"kind": "unresolved",
                    "reason": "no list to pick from",
                    "ask": ("I don't see a list to pick from — "
                            "which one do you mean?")}
        # -- person pronoun: "reply to him" --------------------------
        pronoun = None
        for verb in _PERSON_VERBS:
            match = re.search(
                r"\b%s\s+(him|her|them)\b" % re.escape(verb), lowered)
            if match:
                pronoun = (verb, match.group(1))
                break
        if pronoun is not None:
            verb, _word = pronoun
            for turn in reversed(turns or []):
                names = _person_mentions(turn.text)
                if not names:
                    continue
                if len(names) == 1:
                    name = names[0]
                    return {"kind": "person", "name": name,
                            "resolved_text": re.sub(
                                r"\b%s\s+(him|her|them)\b"
                                % re.escape(verb),
                                "%s %s" % (verb, name), spoken,
                                count=1, flags=re.IGNORECASE)}
                return {"kind": "unresolved",
                        "reason": ("more than one person mentioned "
                                   "(%s)" % ", ".join(names)),
                        "ask": ("More than one person was mentioned "
                                "— who do you mean?")}
            return {"kind": "unresolved",
                    "reason": "no person mentioned recently",
                    "ask": ("Who do you mean? Nobody was mentioned "
                            "just now.")}
        return {"kind": "none"}
    except Exception:  # noqa: BLE001 — resolution never breaks
        return {"kind": "none"}  # a turn
