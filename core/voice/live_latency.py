"""P2 speed pass (2026-11-16): per-turn latency instrumentation for
the live voice loop.

The plan's budget is first sound within half a second, every time —
and a budget that is not measured is a wish. This module is the
measurement: a small, stdlib-only recorder the live session feeds
as a turn unfolds (user voice -> first model audio -> first
playback enqueue -> tool waits -> turn complete), plus a ring of
recent turns for the Doctor/status surface.

What it deliberately does NOT measure: the server side. The
model's own thinking time and its endpointing decision are not
visible locally — the first-audio stamp here is the arrival of
the server's first audio chunk, and `first_sound_ms` is measured
from the last locally-observed voice chunk, which is the closest
local proxy for "the user stopped speaking". The field test (ten
timed questions on his machine) is the only end-to-end proof;
this recorder is what makes that test report real stage numbers
instead of one stopwatch.

No tree imports (stdlib only) so the unit tests can drive it with
a fake clock and so it can never create an import cycle.
"""

from __future__ import annotations

import collections
import math
import time
from typing import Any


def _finite(value) -> float | None:
    if isinstance(value, bool) or isinstance(
            value, (str, bytes)):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _bounded_maxlen(value, default, cap):
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return min(cap, max(1, value))

# P2 budget (addictive_vyuk_plan.md, proposal 2): first sound
# within half a second of the user finishing.
FIRST_SOUND_BUDGET_S = 0.5
FIRST_SOUND_BUDGET_MS = 500.0

VOICE_LATENCY_BUDGETS_MS = {
    "wake_poll": 60.0,
    "mic_chunk": 64.0,
    "endpoint_trailing_silence": 800.0,
    "endpoint_short_utterance_silence": 2000.0,
    "barge_in_sustain": 150.0,
    "post_playback_guard": 250.0,
    "filler_gap": 600.0,
    "filler_tick": 100.0,
    "first_sound": FIRST_SOUND_BUDGET_MS,
    "play_hold_poll": 50.0,
}


class TurnLatency:
    """One live turn's latency record.

    Events are stamped with a monotonic clock (injectable for
    tests). A turn is the span from the user's voice to the
    model's first audio and the turn's completion:

      note_voice()            user voice heard (updates the
                              last-voice stamp; a voice note
                              after a finalized turn opens a
                              fresh turn)
      note_first_audio()      the server's first audio chunk
                              of the turn arrived
      note_first_enqueue()    that chunk left for the speakers
                              (enqueue returned)
      note_tool_batch_start() the model asked for tools
      note_tool_results()     the tool results were delivered
      note_filler(phrase)     the filler bridge spoke
      note_interrupted()      the server reported an interruption
      note_turn_complete()    the turn ended — finalizes the
                              record and returns the summary
                              (idempotent: a second call returns
                              None)

    `summary()` is always readable (unfinalized values read as
    the story so far); `audio_seen` tells a caller whether this
    turn's first audio has already been stamped, so the receive
    loop can stamp exactly once without keeping its own flag.
    """

    def __init__(self, clock=None):
        self._clock = clock or time.monotonic
        self._reset_state()

    def _reset_state(self) -> None:
        self._last_voice_at: float | None = None
        self._first_audio_at: float | None = None
        self._first_enqueue_at: float | None = None
        self._tool_batch_start_at: float | None = None
        self._tool_results_at: float | None = None
        self._first_audio_after_tools_at: float | None = None
        self._filler_phrase: str | None = None
        self._interrupted = False
        self._finalized = False
        self._summary: dict[str, Any] | None = None

    def _stamp(self, at):
        try:
            return _finite(self._clock() if at is None else at)
        except Exception:
            return None

    # -- events ------------------------------------------------------
    def note_voice(self, at: float | None = None) -> None:
        """User voice heard. A voice note after a finalized turn
        opens a fresh turn (the previous summary stays readable
        on the ledger, not here)."""
        if self._finalized:
            self._reset_state()
        if self._first_audio_at is not None:
            return
        stamp = self._stamp(at)
        if stamp is not None and (self._last_voice_at is None
                                  or stamp >= self._last_voice_at):
            self._last_voice_at = stamp

    def note_first_audio(self, at: float | None = None) -> None:
        """The server's first audio chunk of this turn arrived.
        The first call wins; later chunks are the same turn's
        audio, not a new first sound. Audio after finalize is a
        straggler from the closed turn, never a phantom turn
        whose stamp the next turn would inherit."""
        if self._finalized:
            return
        if self._first_audio_at is not None:
            return
        now = self._stamp(at)
        if now is None:
            return
        self._first_audio_at = now
        if self._tool_results_at is not None:
            self._first_audio_after_tools_at = now

    def note_first_enqueue(self, at: float | None = None) -> None:
        """The first audio chunk left for the speakers."""
        if self._finalized or self._first_audio_at is None:
            return
        if self._first_enqueue_at is not None:
            return
        stamp = self._stamp(at)
        if stamp is not None:
            self._first_enqueue_at = stamp

    def note_tool_batch_start(self, at: float | None = None) -> None:
        if self._finalized:
            return
        if self._tool_batch_start_at is None:
            stamp = self._stamp(at)
            if stamp is not None:
                self._tool_batch_start_at = stamp

    def note_tool_results(self, at: float | None = None) -> None:
        if self._finalized or self._tool_batch_start_at is None:
            return
        if self._tool_results_at is not None:
            return
        stamp = self._stamp(at)
        if stamp is not None:
            self._tool_results_at = stamp

    def note_filler(self, phrase: str, at: float | None = None) -> None:
        if not self._finalized:
            cleaned = " ".join(
                str(phrase or "").split())[:80]
            cleaned = "".join(
                ch for ch in cleaned if ch.isprintable()
                and ch not in "\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\u200b\ufeff")
            self._filler_phrase = cleaned or None

    def note_interrupted(self, at: float | None = None) -> None:
        if not self._finalized:
            self._interrupted = True

    def note_turn_complete(self, at: float | None = None) -> dict | None:
        """Finalize this turn and return its summary. A second
        call returns None — the turn is already on the ledger,
        and a straggler must not re-emit it."""
        if self._finalized:
            return None
        self._summary = self.summary()
        summary = self._summary
        self._reset_state()
        self._finalized = True
        self._summary = summary
        return summary

    # -- reads -------------------------------------------------------
    @property
    def audio_seen(self) -> bool:
        return self._first_audio_at is not None

    @property
    def finalized(self) -> bool:
        return self._finalized

    @property
    def last_voice_at(self) -> float | None:
        return self._last_voice_at

    def _ms(self, start: float | None, end: float | None) -> float | None:
        start = _finite(start)
        end = _finite(end)
        if start is None or end is None or end < start:
            return None
        return (end - start) * 1000.0

    def summary(self) -> dict[str, Any]:
        """The turn's numbers, as known so far. first_sound_ms
        is measured from the last locally-observed voice chunk —
        the server's endpointing instant is not visible locally,
        so this is the honest local proxy, labelled as such in
        `basis`."""
        if self._finalized and self._summary is not None:
            return dict(self._summary)
        first_sound = self._ms(self._last_voice_at, self._first_audio_at)
        return {
            "first_sound_ms": first_sound,
            "local_ms": self._ms(
                self._first_audio_at, self._first_enqueue_at),
            "tool_wait_ms": self._ms(
                self._tool_batch_start_at, self._tool_results_at),
            "first_sound_after_tools_ms": self._ms(
                self._tool_results_at,
                self._first_audio_after_tools_at),
            "filler": self._filler_phrase,
            "interrupted": bool(self._interrupted),
            "within_budget": (
                None if first_sound is None
                else first_sound <= FIRST_SOUND_BUDGET_MS),
            "basis": ("last locally-observed voice chunk to first "
                      "server audio chunk — server endpointing and "
                      "model thinking are not visible locally"),
        }

    def reset(self) -> None:
        self._reset_state()


class LatencyLedger:
    """Ring of recent finalized turn summaries (newest last),
    for the Doctor / status surface. Bounded; never grows."""

    def __init__(self, maxlen: int = 24):
        self._turns: collections.deque = collections.deque(
            maxlen=_bounded_maxlen(maxlen, 24, 1000))

    def add(self, summary: dict[str, Any] | None) -> None:
        if isinstance(summary, dict):
            self._turns.append(dict(summary))

    def recent(self) -> list[dict[str, Any]]:
        return list(self._turns)

    def worst_first_sound_ms(self) -> float | None:
        vals = [v for t in self._turns
                if (v := _finite(t.get("first_sound_ms"))) is not None
                and v >= 0]
        return max(vals) if vals else None

    def over_budget_count(self) -> int:
        return sum(1 for t in self._turns
                   if t.get("within_budget") is False)


# ----------------------------------------------------------------------
# Turn stage timer (Phase 10, 10g) — the cloud-text / lite / local
# turns' counterpart to TurnLatency above. The Live path measures
# server-audio timing (first sound, filler, interruption); a
# cloud-text or lite turn has different stages (STT -> memory
# refresh -> chat rounds -> tool calls -> reply ready -> speak),
# so it gets this small stage recorder instead of a shoehorned
# TurnLatency. Same rules: stdlib only, injectable clock, no
# tree imports at module level (the audit flush in
# finish_turn_timer is a function-level lazy import, so this
# module still cannot create an import cycle).
# ----------------------------------------------------------------------

class TurnStageTimer:
    """One turn's stage timer.

    Created at turn start; the turn's methods mark points and
    accumulate caller-measured spans on it; finish() closes the
    record. Total is the time from creation to the ``reply_ready``
    mark when one was marked (the reply text is computed and
    about to be spoken — TTS playback time is not turn latency),
    else the time to finish(). A finished timer is inert: marks
    after finish are ignored, and a second finish() returns the
    same summary — so a straggler finalizer cannot re-emit a
    turn, and a later turn can tell a stale stashed timer is
    done (see ``finished``).
    """

    def __init__(self, clock=None):
        self._clock = clock or time.monotonic
        self._start = self._now()
        self._marks: dict[str, float] = {}
        self._durations: dict[str, float] = {}
        self._counts: dict[str, int] = {}
        self._finished = False
        self._summary: dict[str, Any] | None = None

    @property
    def finished(self) -> bool:
        return self._finished

    def _now(self):
        try:
            value = _finite(self._clock())
        except Exception:
            value = None
        return value if value is not None else time.monotonic()

    def _elapsed_ms(self):
        elapsed = _finite((self._now() - self._start) * 1000.0)
        return max(0.0, elapsed) if elapsed is not None else 0.0

    @staticmethod
    def _clean_name(name):
        if not isinstance(name, str):
            return None
        cleaned = " ".join(name.split())[:64]
        return cleaned or None

    def mark(self, name: str) -> None:
        """Stamp one point (ms since turn start). First mark of a
        name wins — a stage's start is not re-stamped by its echo."""
        name = self._clean_name(name)
        if self._finished or name is None or name in self._marks:
            return
        self._marks[name] = self._elapsed_ms()

    def add(self, name: str, ms: float) -> None:
        """Accumulate a caller-measured span (e.g. one chat round's
        milliseconds) under ``name``."""
        name = self._clean_name(name)
        if self._finished or name is None:
            return
        value = _finite(ms)
        if value is None or value < 0 or value > 3600000:
            return
        self._durations[name] = min(
            3600000.0, self._durations.get(name, 0.0) + value)

    def count(self, name: str, n: int = 1) -> None:
        """Count occurrences (e.g. tool calls) under ``name``."""
        name = self._clean_name(name)
        if self._finished or name is None or isinstance(n, bool) \
                or not isinstance(n, int):
            return
        if n <= 0 or n > 100000:
            return
        self._counts[name] = min(
            100000, self._counts.get(name, 0) + n)

    def finish(self) -> dict[str, Any]:
        """Close the record and return its summary (idempotent)."""
        if self._finished:
            return dict(self._summary or {})
        self._finished = True
        reply_ready = self._marks.get("reply_ready")
        if reply_ready is not None:
            total = reply_ready
        else:
            total = self._elapsed_ms()
        self._summary = {
            "total_ms": total,
            "reply_ready_ms": reply_ready,
            "completed": reply_ready is not None,
            "marks": dict(self._marks),
            "durations": dict(self._durations),
            "counts": dict(self._counts),
        }
        return dict(self._summary)

    def summary(self) -> dict[str, Any]:
        """The record as known so far (unfinalized: total runs to
        now, or to the reply_ready mark when marked)."""
        if self._finished:
            return dict(self._summary or {})
        reply_ready = self._marks.get("reply_ready")
        if reply_ready is not None:
            total = reply_ready
        else:
            total = self._elapsed_ms()
        return {
            "total_ms": total,
            "reply_ready_ms": reply_ready,
            "completed": reply_ready is not None,
            "marks": dict(self._marks),
            "durations": dict(self._durations),
            "counts": dict(self._counts),
        }


def format_turn_summary(summary: dict[str, Any], label: str) -> str:
    """One log line for a finished turn summary."""
    def _ms(value: float | None) -> str:
        number = _finite(value)
        if number is None or number < 0:
            return "n/a"
        return f"{number:.0f} ms"

    if not isinstance(summary, dict):
        summary = {}
    label = " ".join(str(label or "").split())[:80]
    label = "".join(ch for ch in label if ch.isprintable()
                    and ch not in "\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\u200b\ufeff")
    parts = [f"{label} total {_ms(summary.get('total_ms'))}"]
    durations = summary.get("durations")
    if not isinstance(durations, dict):
        durations = {}
    for key, short in (("stt_ms", "stt"), ("memory_ms", "memory"),
                       ("chat_ms", "chat"), ("tools_ms", "tools"),
                       ("route_ms", "route"),
                       ("execute_ms", "execute")):
        if key in durations:
            parts.append(f"{short} {_ms(durations[key])}")
    counts = summary.get("counts")
    if not isinstance(counts, dict):
        counts = {}
    for key in ("tool_calls", "chat_rounds"):
        value = counts.get(key)
        if isinstance(value, int) and not isinstance(value, bool) \
                and 0 < value <= 100000:
            parts.append(f"{key} {value}")
    parts.append(f"reply_ready {_ms(summary.get('reply_ready_ms'))}")
    if summary.get("completed") is not True:
        parts.append("(turn did not reach reply_ready)")
    return " ".join(parts)


def finalize_stray_turn_timer(session, label):
    """Safety net for typed entries (10g): a brain turn that owned
    a timer and raised before finalizing it strands the timer on
    the session — the next turn would reuse it and mix two turns'
    numbers. Typed entries (send_text / send_image_frame) call
    this in a finally around the brain call so a stranded timer
    is closed here instead. A no-op when no timer is stashed or
    it is already finished (the normal path finalizes its own).
    Never raises."""
    try:
        timer = getattr(session, "_turn_timer", None)
        if timer is not None and not timer.finished:
            finish_turn_timer(session, timer, label)
    except Exception:  # noqa: BLE001 — timing never breaks a turn
        pass


def mark_turn_stage(session, name):
    """Best-effort stage mark on the session's stashed turn timer.

    For call sites (a backend's ``_speak``) that do not own the
    timer and must never raise: a missing, finished, or foreign
    timer is silently skipped.
    """
    try:
        timer = getattr(session, "_turn_timer", None)
        if timer is not None and not timer.finished:
            timer.mark(name)
    except Exception:  # noqa: BLE001 — timing never breaks a turn
        pass


def finish_turn_timer(session: Any, timer: "TurnStageTimer",
                      label: str) -> dict[str, Any] | None:
    """Finalize one turn's stage timer on its session: close the
    record, stash the summary as ``_last_turn_timings`` (the
    Doctor / status surface reads it), clear the session's
    ``_turn_timer`` when it is this timer, print one log line,
    and flush the audit chain — the turn-end durability point
    (10g F1: fsync at turn end, so a turn's audit records are
    durable at a natural boundary instead of per call). Never
    raises: timing and flushing must never break a turn."""
    try:
        summary = timer.finish()
    except Exception:  # noqa: BLE001 — timing never breaks a turn
        return None
    try:
        session._last_turn_timings = summary
        if getattr(session, "_turn_timer", None) is timer:
            session._turn_timer = None
    except Exception:  # noqa: BLE001 — stashing never breaks a turn
        pass
    try:
        print("[turn-timing] " + format_turn_summary(summary, label))
    except Exception:  # noqa: BLE001 — logging never breaks a turn
        pass
    try:
        # Function-level import: live_latency stays stdlib-only
        # at module level (no import cycle); the flush resolves
        # in the same package identity as the caller.
        from .. import audit_chain as _audit_chain

        _audit_chain.flush(force=True)
    except Exception:  # noqa: BLE001 — flushing never breaks a turn
        pass
    return summary


# ----------------------------------------------------------------------
# Reflex-loop per-iteration timings (Phase 12, §4h) — the
# TurnLatency module family's reflex record. A reflex iteration
# is not a voice turn, so it gets its own ring: one record per
# iteration (monotonic stamps, per-stage ms), bounded in memory
# (last 600 iterations ≈ 10 s at 60 Hz), never disk. The brain
# loop drains the ring each cycle and reports p50/p95 per stage.
# Same rules as the rest of this module: stdlib only, no tree
# imports, no I/O. The TurnLatency / TurnStageTimer records
# above are untouched.
# ----------------------------------------------------------------------

REFLEX_RING_LEN = 600
REFLEX_STAGES = ("capture_ms", "diff_ms", "read_ms", "match_ms",
                 "act_ms", "step_ms")


def _percentile(sorted_vals, pct: float):
    if not sorted_vals:
        return None
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    rank = (pct / 100.0) * (len(sorted_vals) - 1)
    lo = int(rank)
    hi = min(lo + 1, len(sorted_vals) - 1)
    frac = rank - lo
    return float(sorted_vals[lo] * (1.0 - frac)
                 + sorted_vals[hi] * frac)


class ReflexTimings:
    """Ring of per-iteration reflex records + p50/p95 summary.

    ``record(iteration)`` takes the engine's per-iteration dict
    (§4h shape: iter, capture_ms, diff_ms, read_ms, match_ms,
    act_ms, step_ms, rule_id, action, verified, reused,
    frame_ts, reaction_ms). ``summary()`` reports p50/p95 per
    stage, the iteration count, the reused-frame count, the
    action count and the reaction-latency p50/p95 (over the
    iterations that fired a rule with a measured stimulus).
    Reaction latencies are reported separately from step
    timings: a step is work done, a reaction is stimulus ->
    action landed, and blending them would hide either.
    """

    def __init__(self, maxlen: int = REFLEX_RING_LEN):
        self._ring: collections.deque = collections.deque(
            maxlen=_bounded_maxlen(maxlen, REFLEX_RING_LEN, 10000))

    def record(self, iteration: dict) -> None:
        if not isinstance(iteration, dict):
            return
        self._ring.append(dict(iteration))

    def update_verification(self, iter_no: int, verdict: str) -> None:
        """Async verify (§4g): a verdict lands on a later frame
        than the action. Update the stored record in place so
        the brain loop's drain sees the verdict, not "pending"."""
        for rec in reversed(self._ring):
            if rec.get("iter") == iter_no and not isinstance(
                    iter_no, bool):
                rec["verified"] = verdict
                return

    def __len__(self) -> int:
        return len(self._ring)

    def recent(self) -> list:
        return list(self._ring)

    def clear(self) -> None:
        self._ring.clear()

    def summary(self, step_budget_ms: float = 30.0,
                reaction_budget_ms: float = 100.0) -> dict:
        stages = {}
        for name in REFLEX_STAGES:
            vals = sorted(v for r in self._ring
                          if (v := _finite(r.get(name))) is not None
                          and v >= 0)
            stages[name] = distribution_summary(
                vals, step_budget_ms)
        reactions = sorted(v for r in self._ring
                           if (v := _finite(r.get("reaction_ms")))
                           is not None and v >= 0)
        return {
            "iterations": len(self._ring),
            "stages": stages,
            "actions": sum(1 for r in self._ring if r.get("rule_id")),
            "reused_frames": sum(
                1 for r in self._ring if r.get("reused") is True),
            "verified": sum(
                1 for r in self._ring if r.get("verified") == "yes"),
            "unverified": sum(
                1 for r in self._ring if r.get("verified") == "no"),
            "pending_verify": sum(
                1 for r in self._ring
                if r.get("verified") == "pending"),
            "reaction_ms": distribution_summary(
                reactions, reaction_budget_ms),
        }


# ---------------------------------------------------------------------------
# Phase 22 (real-time mastery) — the attempt ledger (§4c/§5.2) and the
# distribution report (§4e/§5.4). The per-iteration ring above records
# STAGES; the ledger records ATTEMPTS — one entry per reflex action,
# attributed to the tell that caused it, with one of five outcomes.
# Reaction time is dispatch minus stimulus, from monotonic stamps
# already in the ring (D-L1); a missing timestamp is a missing
# measurement, never an invented reaction (§0b).
# ---------------------------------------------------------------------------

#: Phase 22 §5.2d budgets (the Phase 12 §5 budgets, per tell).
REACTION_BUDGET_MS = 100.0
STEP_BUDGET_MS = 30.0
#: Default tightening step (§5.2c D-T2): one 20 ms shift per review.
TIGHTENING_STEP_MS = 20.0
#: The ledger is bounded and in-memory during a run (§4c D-L3).
ATTEMPT_LEDGER_MAXLEN = 1000
#: The five outcomes (§4c). "wrong-response" is decided by the
#: brain loop's slow-tier read of the outcome, never by the
#: reflex loop — the loop cannot judge its own response.
ATTEMPT_OUTCOMES = ("hit", "miss", "late", "early", "wrong-response",
                    "unverified")


def distribution_summary(values, budget_ms: float | None) -> dict:
    """p50/p95/p99 + worst frame + count over budget (D-B1).

    ``values`` is an already-sorted list of floats (or any
    iterable). A report that shows only p95 hides the frame
    that kills the run; this shape never reports a bare average
    or a bare single number. Empty input reports None
    percentiles and a worst of None — never a zero pretending
    to be a measurement.
    """
    if isinstance(values, (str, bytes, dict)):
        values = []
    try:
        items = list(values or [])[:10000]
    except TypeError:
        items = []
    vals = sorted(v for item in items
                  if (v := _finite(item)) is not None and v >= 0)
    if not vals:
        return {"p50": None, "p95": None, "p99": None, "worst": None,
                "count_over": 0, "n": 0}
    budget = _finite(budget_ms)
    if budget is not None and budget < 0:
        budget = None
    return {"p50": _percentile(vals, 50.0),
            "p95": _percentile(vals, 95.0),
            "p99": _percentile(vals, 99.0),
            "worst": float(vals[-1]),
            "count_over": (sum(1 for v in vals if v > budget)
                           if budget is not None else 0),
            "n": len(vals)}


def classify_attempt(reaction_ms, window, verified) -> str:
    """One attempt -> one of the five outcomes (§4c).

    ``verified`` is True (effect appeared), False (effect never
    appeared) or None (no verdict frame arrived). ``window`` is
    the tell's timing dict (``earliest_ms``/``latest_ms``) or
    None when the window is unknown — without a window an
    effect that appeared is a "hit" only in the weak sense, and
    the review reclassifies it once the window is known
    (AttemptLedger.apply_windows). A missing reaction is never
    invented: it is "unverified" (§0b, D-L1).
    """
    reaction = _finite(reaction_ms)
    if verified is None or reaction is None or reaction < 0:
        return "unverified"
    if verified is False:
        return "miss"
    if verified is not True:
        return "unverified"
    if isinstance(window, dict):
        earliest = _finite(window.get("earliest_ms"))
        latest = _finite(window.get("latest_ms"))
        if (earliest is not None and latest is not None
                and earliest > latest):
            return "unverified"
        if earliest is not None and reaction < earliest:
            return "early"
        if latest is not None and reaction > latest:
            return "late"
    return "hit"


class AttemptLedger:
    """Bounded in-memory ledger of reflex attempts (§4c D-L3).

    One entry per reflex action: attempt id, round id, rule id,
    tell id, table version, stimulus/dispatch/effect stamps,
    reaction (dispatch − stimulus), and one of the five
    outcomes. Writes ride the deferred-fsync audit shape — the
    ledger itself never touches disk during a run; at session
    end it is written to the session/journal store once, off
    the hot path (``to_dict``). Per-tell statistics are computed
    from the ledger and nowhere else (D-L2).
    """

    def __init__(self, maxlen: int = ATTEMPT_LEDGER_MAXLEN):
        self._entries: collections.deque = collections.deque(
            maxlen=_bounded_maxlen(
                maxlen, ATTEMPT_LEDGER_MAXLEN, 10000))

    def __len__(self) -> int:
        return len(self._entries)

    def record_attempt(self, *, attempt_id, round_id=None,
                       rule_id=None, tell_id=None,
                       table_version=None, t_stimulus_ms=None,
                       t_dispatch_ms=None, reaction_ms=None,
                       outcome: str = "unverified",
                       rule_version=None) -> dict:
        """Record one attempt. Never raises; a bad outcome
        degrades to "unverified" rather than inventing one."""
        if outcome not in ATTEMPT_OUTCOMES:
            outcome = "unverified"
        reaction_value = _finite(reaction_ms)
        if outcome in ("hit", "late", "early", "miss") and (
                reaction_value is None or reaction_value < 0):
            outcome = "unverified"
        entry = {"attempt_id": attempt_id,
                 "round_id": round_id,
                 "rule_id": rule_id,
                 "tell_id": tell_id,
                 "table_version": table_version,
                 "t_stimulus_ms": _finite(t_stimulus_ms),
                 "t_dispatch_ms": _finite(t_dispatch_ms),
                 "t_effect_ms": None,
                 "reaction_ms": (r if (r := _finite(reaction_ms))
                                 is not None and r >= 0 else None),
                 "effect_ms": None,
                 "outcome": outcome,
                 "rule_version": rule_version}
        self._entries.append(entry)
        return dict(entry)

    def update_verification(self, attempt_id, *, verified,
                            t_effect_ms=None, window=None) -> bool:
        """Async-verify verdict lands on a later frame (§4g):
        stamp the effect time and re-derive the outcome. A
        "wrong-response" verdict is never overwritten here —
        only the brain loop may set it (mark_outcome)."""
        for entry in reversed(self._entries):
            if entry.get("attempt_id") == attempt_id:
                if entry.get("outcome") == "wrong-response":
                    return True
                effect_at = _finite(t_effect_ms)
                if effect_at is not None:
                    entry["t_effect_ms"] = effect_at
                    dispatch_at = _finite(entry.get("t_dispatch_ms"))
                    if dispatch_at is not None:
                        effect_ms = effect_at - dispatch_at
                        entry["effect_ms"] = (
                            effect_ms if effect_ms >= 0 else None)
                entry["outcome"] = classify_attempt(
                    entry.get("reaction_ms"), window, verified)
                return True
        return False

    def mark_outcome(self, attempt_id, outcome: str,
                     reason: str = "") -> bool:
        """The brain loop's verdict (wrong-response / early /
        late from a slow-tier read). Any of the five outcomes;
        an unknown outcome is refused, never stored."""
        if outcome not in ATTEMPT_OUTCOMES:
            return False
        for entry in reversed(self._entries):
            if entry.get("attempt_id") == attempt_id:
                entry["outcome"] = outcome
                if reason:
                    entry["verdict_reason"] = " ".join(
                        str(reason).split())[:200]
                return True
        return False

    def apply_windows(self, windows: dict) -> int:
        """Re-derive hit/late/early for verified attempts once
        the tells' timing windows are known. Returns how many
        entries changed. Unverified, miss and wrong-response
        entries are never re-derived — their verdicts stand."""
        changed = 0
        for entry in self._entries:
            if entry.get("outcome") not in ("hit", "late", "early"):
                continue
            window = (windows or {}).get(entry.get("tell_id"))
            if not isinstance(window, dict):
                continue
            new = classify_attempt(entry.get("reaction_ms"),
                                   window, True)
            if new != entry.get("outcome"):
                entry["outcome"] = new
                changed += 1
        return changed

    def entries(self) -> list:
        return [dict(e) for e in self._entries]

    def per_tell_stats(self, tell_id: str) -> dict:
        """Per-tell statistics from the ledger only (D-L2):
        counts per outcome, hit rate, false-positive rate
        (early / n), and the reaction distribution."""
        rows = [e for e in self._entries
                if e.get("tell_id") == tell_id]
        counts = {name: sum(1 for e in rows
                            if e.get("outcome") == name)
                  for name in ATTEMPT_OUTCOMES}
        n = len(rows)
        reactions = sorted(v for e in rows
                           if (v := _finite(e.get("reaction_ms")))
                           is not None and v >= 0)
        return {"tell_id": tell_id, "n": n, "counts": counts,
                "hit_rate": (counts["hit"] / n) if n else None,
                "false_positive_rate": (
                    counts["early"] / n) if n else None,
                "reaction_ms": distribution_summary(
                    reactions, REACTION_BUDGET_MS)}

    def tell_ids(self) -> list:
        seen: list = []
        for entry in self._entries:
            tell = entry.get("tell_id")
            if tell is not None and tell not in seen:
                seen.append(tell)
        return seen

    def summary(self) -> dict:
        """Whole-ledger summary: counts per outcome + per-tell
        stats for every tell seen. The proof (§5.5) reads this,
        never a summary line."""
        return {"attempts": len(self._entries),
                "counts": {name: sum(
                    1 for e in self._entries
                    if e.get("outcome") == name)
                    for name in ATTEMPT_OUTCOMES},
                "per_tell": {
                    (tell if isinstance(tell, (str, int, float))
                     and not isinstance(tell, bool)
                     else repr(tell)[:80]):
                    self.per_tell_stats(tell)
                    for tell in self.tell_ids()}}

    def to_dict(self) -> dict:
        """Session-end persistence shape (written once, off the
        hot path): the entries plus the table version they
        belong to."""
        return {"attempts": self.entries(),
                "summary": self.summary()}

    @classmethod
    def from_dict(cls, data) -> "AttemptLedger":
        """Replay a persisted ledger (W-86): rebuild the entries
        from a ``to_dict`` shape, so a review survives a
        restart. Entries are re-recorded through record_attempt
        (bad outcomes degrade to "unverified", as ever) and
        their verification state is restored from the stored
        outcome — a stored hit/late/early/miss is a verified
        verdict, not a fresh guess. Never raises."""
        ledger = cls()
        attempts = data.get("attempts") if isinstance(
            data, dict) else []
        if not isinstance(attempts, (list, tuple)):
            attempts = []
        attempts = attempts[-ATTEMPT_LEDGER_MAXLEN:]
        for entry in attempts:
            if not isinstance(entry, dict):
                continue
            ledger.record_attempt(
                attempt_id=entry.get("attempt_id"),
                round_id=entry.get("round_id"),
                rule_id=entry.get("rule_id"),
                tell_id=entry.get("tell_id"),
                table_version=entry.get("table_version"),
                t_stimulus_ms=entry.get("t_stimulus_ms"),
                t_dispatch_ms=entry.get("t_dispatch_ms"),
                reaction_ms=entry.get("reaction_ms"),
                outcome=str(entry.get("outcome") or "unverified"),
                rule_version=entry.get("rule_version"))
            # Restore the verification state the entry had when
            # it was written: record_attempt stores the outcome
            # verbatim, so a stored hit/late/early/miss already
            # stands; only the effect stamp and verdict reason
            # need restoring, on the stored entry itself.
            for stored in reversed(ledger._entries):
                if stored.get("attempt_id") != entry.get("attempt_id"):
                    continue
                effect_at = _finite(entry.get("t_effect_ms"))
                if effect_at is not None:
                    stored["t_effect_ms"] = effect_at
                    dispatch_at = _finite(stored.get("t_dispatch_ms"))
                    if dispatch_at is not None:
                        effect_ms = effect_at - dispatch_at
                        stored["effect_ms"] = (
                            effect_ms if effect_ms >= 0 else None)
                if entry.get("verdict_reason"):
                    stored["verdict_reason"] = " ".join(
                        str(entry.get("verdict_reason")).split())[:200]
                break
        return ledger
