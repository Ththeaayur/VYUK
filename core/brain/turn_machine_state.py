from __future__ import annotations

# INTENTIONAL (skills split B20): turn-state family (VP-2.5/2.6 constants, TurnStateMachine, directedness gate) moved here verbatim;
# the facade re-exports every name below.
import re
import threading
import time

# ---------------------------------------------------------------------------
# VP-2.5 / VP-2.6 — turn state machine constants
# ---------------------------------------------------------------------------

#: False-interruption pause-and-resume window (seconds). When a
#: barge-in is judged FALSE, assistant playback pauses and the
#: user gets exactly this long to turn it into a real turn;
#: silence past the window resumes playback from the pause point.
FALSE_INTERRUPTION_RESUME_WINDOW_S = 2.0

#: Backchannel cooldown (seconds). A backchannel ("mm-hmm",
#: "yeah", "uh-huh") while she speaks is acknowledged at most
#: once per window; further backchannels inside it are ignored
#: rather than interrupting or re-triggering anything.
BACKCHANNEL_COOLDOWN_S = 3.0

#: Adaptive interruption floor: each false barge-in inside the
#: decay window raises the floor by this fraction of the base.
ADAPTIVE_FLOOR_PER_FALSE = 0.25

#: False barge-ins older than this stop raising the floor.
ADAPTIVE_FLOOR_DECAY_WINDOW_S = 60.0

#: Hard cap on the adaptive floor, as a multiple of the base.
ADAPTIVE_FLOOR_CAP_MULTIPLE = 2.0

#: Follow-up window (seconds) for the directedness gate: a turn
#: arriving within this long after a directed turn ended still
#: counts as directed (the user is continuing the conversation).
DIRECTED_FOLLOW_UP_WINDOW_S = 20.0

#: States of the turn machine. PAUSED_FALSE_INTERRUPTION is the
#: only state in which playback is paused but the turn is NOT
#: the user's yet — the 2 s window decides which way it goes.
STATE_IDLE = "idle"
STATE_USER_SPEAKING = "user_speaking"
STATE_ASSISTANT_SPEAKING = "assistant_speaking"
STATE_PAUSED_FALSE_INTERRUPTION = "paused_false_interruption"

_BACKCHANNEL_WORDS = frozenset({
    "mm-hmm", "mmhmm", "uh-huh", "uhhuh", "yeah", "yep", "mhm",
    "okay", "ok", "right", "hmm",
})


def is_backchannel_text(text: str) -> bool:
    """True when a short transcript looks like a backchannel
    rather than a turn: one or two words, all from the
    backchannel set. The detector owns audio classification;
    this is the text-side twin used by tests and by callers
    that already have a transcript."""
    try:
        words = re.findall(r"[a-z]+(?:-[a-z]+)?", str(text or "").lower())
    except Exception:  # noqa: BLE001 — never raise on text
        return False
    return bool(words) and len(words) <= 2 and all(
        w in _BACKCHANNEL_WORDS for w in words)


class TurnStateMachine:
    """Behaviour layer above the turn detector (VP-2.5 + VP-2.6).

    Callers feed events; the machine returns plain action
    strings the caller maps onto real effects:

    - ``"pause_playback"`` — pause her audio, keep the position.
    - ``"resume_playback"`` — resume from the pause point.
    - ``"yield_to_user"`` — a genuine interruption: stop her
      audio and serve the user's turn.
    - ``"ignore"`` — backchannel inside cooldown, or an event
      with no effect in the current state.
    - ``"none"`` — state changed, no playback action needed.

    The machine never touches audio itself, so it cannot
    accidentally cut a sentence: the caller applies the action.
    """

    def __init__(self, *, base_interruption_rms: float = 0.008,
                 now_fn=None):
        try:
            self._base_rms = float(base_interruption_rms)
        except (TypeError, ValueError):
            self._base_rms = 0.008
        if not (self._base_rms > 0):
            self._base_rms = 0.008
        self._now = now_fn or time.monotonic
        self.state = STATE_IDLE
        self._pause_deadline: float | None = None
        self._last_backchannel_at: float | None = None
        self._false_barge_times: list[float] = []
        # RLock, not Lock: stats() holds it while calling
        # interruption_floor(), which also locks. A plain Lock
        # deadlocked there (caught by the v5.58 test suite).
        self._lock = threading.RLock()
        # Counters the §10 evaluation reads (T5/T6): cut-offs
        # are genuine interruptions that ended her sentence;
        # false barge-ins are the ones that paused and resumed.
        self.cut_off_count = 0
        self.false_barge_count = 0
        self.resumed_count = 0
        self.backchannels_ignored = 0

    # -- adaptive floor -------------------------------------------------
    def interruption_floor(self, now: float | None = None) -> float:
        """Current RMS floor a barge-in must clear. Rises with
        recent false barge-ins, decays as they age out, and is
        capped at 2x the base so adaptation can never deafen
        her to a real interruption."""
        at = self._now() if now is None else float(now)
        with self._lock:
            cutoff = at - ADAPTIVE_FLOOR_DECAY_WINDOW_S
            self._false_barge_times = [
                t for t in self._false_barge_times if t >= cutoff]
            recent = len(self._false_barge_times)
        multiple = min(1.0 + ADAPTIVE_FLOOR_PER_FALSE * recent,
                       ADAPTIVE_FLOOR_CAP_MULTIPLE)
        return self._base_rms * multiple

    # -- events ---------------------------------------------------------
    def on_assistant_started(self) -> str:
        with self._lock:
            self.state = STATE_ASSISTANT_SPEAKING
            self._pause_deadline = None
        return "none"

    def on_assistant_finished(self) -> str:
        with self._lock:
            self.state = STATE_IDLE
            self._pause_deadline = None
        return "none"

    def on_user_speech_start(self, now: float | None = None) -> str:
        """User speech began. From PAUSED_FALSE_INTERRUPTION
        this is the window converting into a real turn; from
        ASSISTANT_SPEAKING without a barge-in classification it
        is treated as a genuine turn (the detector, not this
        machine, classifies barge-ins — see on_barge_in)."""
        with self._lock:
            if self.state == STATE_PAUSED_FALSE_INTERRUPTION:
                self.state = STATE_USER_SPEAKING
                self._pause_deadline = None
                return "yield_to_user"
            was_speaking = self.state == STATE_ASSISTANT_SPEAKING
            self.state = STATE_USER_SPEAKING
            self._pause_deadline = None
            if was_speaking:
                # A genuine turn while she speaks: stop her audio
                # and serve the user's turn (the docstring's
                # contract — the old "none" here left her talking
                # over the user's turn).
                return "yield_to_user"
        return "none"

    def on_user_speech_end(self) -> str:
        with self._lock:
            if self.state == STATE_USER_SPEAKING:
                self.state = STATE_IDLE
        return "none"

    def on_barge_in(self, *, genuine: bool, rms: float = 0.0,
                    now: float | None = None) -> str:
        """A barge-in classified by the detector while she
        speaks. ``genuine=False`` is the false-interruption
        path: pause, do NOT cut her sentence off, and let the
        2 s window decide (see ``tick``). A genuine barge-in
        below the adaptive floor is also treated as false —
        a loud room alone must not cut her off (this is the
        adaptive floor doing its job, and it is counted as a
        false barge-in for the §10 T6 tally)."""
        at = self._now() if now is None else float(now)
        try:
            level = float(rms)
        except (TypeError, ValueError):
            level = 0.0
        with self._lock:
            if self.state not in (STATE_ASSISTANT_SPEAKING,
                                  STATE_PAUSED_FALSE_INTERRUPTION):
                return "ignore"
            if genuine and level >= self._current_floor_locked(at):
                self.state = STATE_USER_SPEAKING
                self._pause_deadline = None
                self.cut_off_count += 1
                return "yield_to_user"
            # False path (judged false, or too quiet to count).
            self.false_barge_count += 1
            self._false_barge_times.append(at)
            if self.state == STATE_PAUSED_FALSE_INTERRUPTION:
                # Already paused: refresh the window, do not
                # double-pause (a second pause is a no-op).
                self._pause_deadline = at + FALSE_INTERRUPTION_RESUME_WINDOW_S
                return "ignore"
            self.state = STATE_PAUSED_FALSE_INTERRUPTION
            self._pause_deadline = at + FALSE_INTERRUPTION_RESUME_WINDOW_S
            return "pause_playback"

    def _current_floor_locked(self, at: float) -> float:
        cutoff = at - ADAPTIVE_FLOOR_DECAY_WINDOW_S
        self._false_barge_times = [
            t for t in self._false_barge_times if t >= cutoff]
        multiple = min(
            1.0 + ADAPTIVE_FLOOR_PER_FALSE * len(self._false_barge_times),
            ADAPTIVE_FLOOR_CAP_MULTIPLE)
        return self._base_rms * multiple

    def on_backchannel(self, now: float | None = None) -> str:
        """A backchannel arrived while she speaks. Inside the
        cooldown it is ignored outright; outside it, it is
        noted (for the T5/T6 tally the caller reads) and her
        speech is untouched — a backchannel never pauses,
        resumes, or cuts anything off."""
        at = self._now() if now is None else float(now)
        with self._lock:
            if (self._last_backchannel_at is not None
                    and at - self._last_backchannel_at < BACKCHANNEL_COOLDOWN_S):
                self.backchannels_ignored += 1
                return "ignore"
            self._last_backchannel_at = at
        return "none"

    def tick(self, now: float | None = None) -> str:
        """Drive the 2 s pause window. Returns
        ``"resume_playback"`` exactly once when a paused false
        interruption expires in silence — the §10 T6 resume
        path. Callers should call this on a timer while
        paused; it is harmless in every other state."""
        at = self._now() if now is None else float(now)
        with self._lock:
            if (self.state == STATE_PAUSED_FALSE_INTERRUPTION
                    and self._pause_deadline is not None
                    and at >= self._pause_deadline):
                self.state = STATE_ASSISTANT_SPEAKING
                self._pause_deadline = None
                self.resumed_count += 1
                return "resume_playback"
        return "none"

    def pause_deadline(self) -> float | None:
        with self._lock:
            return self._pause_deadline

    def stats(self) -> dict:
        """§10 T5/T6 tallies, as plain numbers."""
        with self._lock:
            total_barges = self.cut_off_count + self.false_barge_count
            resume_rate = (self.resumed_count / self.false_barge_count
                           if self.false_barge_count else 1.0)
            return {
                "state": self.state,
                "cut_off_count": self.cut_off_count,
                "false_barge_count": self.false_barge_count,
                "resumed_count": self.resumed_count,
                "false_barge_in_resume_rate": resume_rate,
                "total_barge_ins": total_barges,
                "backchannels_ignored": self.backchannels_ignored,
                "interruption_floor_rms": self.interruption_floor(),
            }


# ---------------------------------------------------------------------------
# VP-2.6 — directedness gate
# ---------------------------------------------------------------------------

#: Outcomes of the directedness gate. ``respond`` serves the
#: turn; ``stand_down`` means ambient speech that was never
#: addressed to her — she stays silent, always (ambient-never-
#: respond is unconditional, not a threshold).
DIRECTED_RESPOND = "respond"
DIRECTED_STAND_DOWN = "stand_down"


class DirectednessGate:
    """Was that speech FOR her? (VP-2.6, original VYUK pattern.)

    A turn is directed when ANY of these holds:
    - the wake word fired for it,
    - push-to-talk is held (the user physically driving),
    - it was typed (typing is always directed),
    - it explicitly addresses her (name / "hey VYUK" — the
      caller supplies ``addressed``; this gate does not parse
      audio),
    - it arrives inside the follow-up window after a directed
      turn ended (continuing the conversation needs no new
      wake word).

    Everything else is ambient and stands down — including
    loud, clear, perfectly transcribed ambient speech. There
    is no confidence threshold that lets ambient speech
    through: ambient-never-respond is the rule, not a tuning.
    """

    def __init__(self, *, follow_up_window_s: float = DIRECTED_FOLLOW_UP_WINDOW_S,
                 now_fn=None):
        try:
            self._window = float(follow_up_window_s)
        except (TypeError, ValueError):
            self._window = DIRECTED_FOLLOW_UP_WINDOW_S
        self._now = now_fn or time.monotonic
        self._last_directed_turn_end: float | None = None
        self._lock = threading.Lock()
        self.responded_count = 0
        self.stood_down_count = 0

    def note_directed_turn_ended(self, now: float | None = None) -> None:
        at = self._now() if now is None else float(now)
        with self._lock:
            self._last_directed_turn_end = at

    def decide(self, *, wake_word: bool = False, ptt_active: bool = False,
               typed: bool = False, addressed: bool = False,
               now: float | None = None) -> str:
        at = self._now() if now is None else float(now)
        with self._lock:
            in_window = (
                self._last_directed_turn_end is not None
                and 0 <= at - self._last_directed_turn_end <= self._window)
        directed = bool(wake_word or ptt_active or typed or addressed or in_window)
        with self._lock:
            if directed:
                self.responded_count += 1
            else:
                self.stood_down_count += 1
        return DIRECTED_RESPOND if directed else DIRECTED_STAND_DOWN

    def stats(self) -> dict:
        with self._lock:
            total = self.responded_count + self.stood_down_count
            return {
                "responded": self.responded_count,
                "stood_down": self.stood_down_count,
                "stood_down_rate": (self.stood_down_count / total
                                    if total else 0.0),
                "follow_up_window_s": self._window,
            }


# ---------------------------------------------------------------------------
# Phase 14 (14e) — per-session wiring helpers
# ---------------------------------------------------------------------------
#
# D-A53 (where the machine lives): ONE TurnStateMachine per live
# voice session, owned by the SESSION (the engine), not the
# window — the events (barge-in RMS, speech edges, tick) all live
# in the mic loop and the speech methods; the window has no audio
# events to feed it. The window's TurnSurfacesMixin only READS
# the stats (see gui/window_turns.py turn_voice_stats).
#
# D-A56 (the gate's seed): a voice session starts on wake /
# Connect / PTT — entry IS the directed event — so the gate is
# seeded at session start (``_session_started_at``, monotonic),
# and the first turn is directed. After every served turn the
# caller notes the turn ended, so the 20 s window rolls. A turn
# arriving more than 20 s after the last directed turn ended
# needs an explicit address ("hey VYUK …") or it stands down.

_LAZY_SINGLETON_LOCK = threading.Lock()


def machine_for(session) -> "TurnStateMachine":
    """The session's ONE TurnStateMachine, created on first use
    and stashed on the session (``_turn_state_machine``). Never
    raises — a session that cannot hold one gets a throwaway
    machine, so the loop's feeding never breaks a turn."""
    try:
        with _LAZY_SINGLETON_LOCK:
            machine = getattr(session, "_turn_state_machine", None)
            if machine is None:
                machine = TurnStateMachine()
                session._turn_state_machine = machine
            return machine
    except Exception:  # noqa: BLE001 — feeding never breaks a turn
        return TurnStateMachine()


def gate_for(session) -> DirectednessGate:
    """The session's ONE DirectednessGate, created on first use
    and stashed on the session (``_turn_directedness`` — the
    same attribute name the window's TurnSurfacesMixin uses, so
    the two layers read one gate). Seeded at the session's
    start time when the session records one, else at first use.
    Never raises."""
    try:
        with _LAZY_SINGLETON_LOCK:
            gate = getattr(session, "_turn_directedness", None)
            if gate is None:
                gate = DirectednessGate()
                try:
                    started = getattr(
                        session, "_session_started_at", None)
                    gate.note_directed_turn_ended(
                        now=float(started)
                        if started is not None else None)
                except Exception:  # noqa: BLE001 — an unseeded gate
                    pass  # still decides; first turn is directed
                session._turn_directedness = gate
            return gate
    except Exception:  # noqa: BLE001 — gating never breaks a turn
        return DirectednessGate()


def turn_addresses_her(text: str) -> bool:
    """True when a transcript explicitly addresses her — the
    assistant's name (or "hey <name>") on word boundaries,
    via the wake-phrase matcher (reuse, not a second parser).
    Never raises; a broken check reads as "not addressed"
    (the follow-up window may still direct the turn)."""
    try:
        from ..voice.wake_word import _match_wake_phrase
        from ..config import config
        name = str(getattr(config, "assistant_name", "VYUK") or "VYUK")
        lowered = str(text or "").lower()
        phrases = [name.lower(), "hey " + name.lower()]
        return _match_wake_phrase(lowered, phrases) is not None
    except Exception:  # noqa: BLE001
        return False


# ---------------------------------------------------------------------------
# Phase 17.5 — turn ids, re-read violations, turn timings (P4 + P6)
# ---------------------------------------------------------------------------
#
# P6 (TurnTimings) is the BRAIN-turn recorder: planner / dispatch /
# TTS stages of one builtin brain turn, with a module-level
# last-turn record the ``turn_timings`` tool reads without a live
# session. It is deliberately NOT the live-loop recorder:
# ``core/voice/live_latency.py`` already owns the live audio
# pipeline (TurnLatency / TurnStageTimer + the session's
# ``_turn_timer``), and the builtin turn marks BOTH — one
# ``_note_stage`` call stamps the session timer and this record,
# so the two agree by construction. A second, ~30-line recorder
# here is the price of a session-independent tool read; the
# alternative (a second lookup path into a live session the tool
# cannot reach) would be the hack.
#
# P4 (re-read violations) is the enforcement half of "skip
# re-reads": one turn collects one frame. The same frame hash
# collected twice inside one turn is a violation, recorded with
# the turn id so the field check's Proof 5E log can tell a
# planner re-read from a verify re-read (the caller passes a
# purpose; both still count — the plan's rule has no exception).

_TURN_LOCK = threading.Lock()
_TURN_ID_COUNTER = 0
_CURRENT_TURN_ID: int | None = None
_LAST_TURN_ID: int | None = None
_TURN_SCREEN_HASHES: set[str] = set()
_RE_READ_VIOLATIONS: list[dict] = []
_RE_READ_VIOLATIONS_MAX = 200
_RE_READ_VIOLATION_TOTAL = 0
_CURRENT_TIMINGS: "TurnTimings | None" = None
_LAST_TIMINGS: "TurnTimings | None" = None


class TurnTimings:
    """One turn's per-stage timings.

    Stages are recorded in order with a monotonic clock
    (injectable for tests). ``summary()`` reports each stage's
    offset from the turn start and its duration (the gap to the
    next stage; the last stage runs to ``finish()`` or to now).
    Never raises: a broken clock reads as 0.0 offsets.
    """

    def __init__(self, *, now_fn=None):
        self._now = now_fn or time.monotonic
        try:
            self.started_at = float(self._now())
        except Exception:  # noqa: BLE001 — a broken clock still times
            self.started_at = 0.0
        self._stages: list[tuple[str, float]] = []
        self._lock = threading.Lock()
        self._ended_at: float | None = None

    def record_stage(self, name, *, at=None) -> float:
        """Stamp stage ``name`` now; returns its offset in ms."""
        try:
            at = self._now() if at is None else float(at)
        except Exception:  # noqa: BLE001
            at = self.started_at
        with self._lock:
            self._stages.append((str(name or ""), at))
        return round((at - self.started_at) * 1000.0, 1)

    def finish(self, *, at=None) -> None:
        """Close the turn: later summaries measure to this stamp,
        not to now. Idempotent — the first finish wins."""
        try:
            at = self._now() if at is None else float(at)
        except Exception:  # noqa: BLE001
            at = self.started_at
        with self._lock:
            if self._ended_at is None:
                self._ended_at = at

    def summary(self) -> dict:
        """{turn_ms, stages: [{stage, offset_ms, duration_ms}]}."""
        with self._lock:
            stages = list(self._stages)
            ended = self._ended_at
        try:
            now = float(self._now())
        except Exception:  # noqa: BLE001
            now = self.started_at
        end = ended if ended is not None else now
        total_ms = round(max(0.0, end - self.started_at) * 1000.0, 1)
        out = []
        for i, (name, at) in enumerate(stages):
            nxt = (stages[i + 1][1] if i + 1 < len(stages) else end)
            out.append({
                "stage": name,
                "offset_ms": round(
                    max(0.0, at - self.started_at) * 1000.0, 1),
                "duration_ms": round(
                    max(0.0, nxt - at) * 1000.0, 1),
            })
        return {"turn_ms": total_ms, "stages": out}


def new_turn_timings(*, now_fn=None) -> TurnTimings:
    """Create a TurnTimings and make it the current one."""
    global _CURRENT_TIMINGS
    timings = TurnTimings(now_fn=now_fn)
    with _TURN_LOCK:
        _CURRENT_TIMINGS = timings
    return timings


def current_turn_timings() -> "TurnTimings | None":
    """The turn in progress, or None outside a turn."""
    with _TURN_LOCK:
        return _CURRENT_TIMINGS


def last_turn_timings() -> "TurnTimings | None":
    """The last completed turn's timings, or None when no turn
    has completed yet."""
    with _TURN_LOCK:
        return _LAST_TIMINGS


def record_turn_stage(name, *, at=None) -> float | None:
    """Stamp stage ``name`` on the current turn's timings.
    Returns the offset in ms, or None outside a turn. Never
    raises — timing must never break a turn."""
    try:
        timings = current_turn_timings()
        if timings is None:
            return None
        return timings.record_stage(name, at=at)
    except Exception:  # noqa: BLE001
        return None


def summarize_turn_timings() -> dict:
    """The last completed turn's summary, else the turn in
    progress, else {} when no turn has ever been timed."""
    try:
        timings = last_turn_timings() or current_turn_timings()
        if timings is None:
            return {}
        summary = timings.summary()
        with _TURN_LOCK:
            summary["turn_id"] = (_LAST_TURN_ID if timings is _LAST_TIMINGS
                                  else _CURRENT_TURN_ID)
        return summary
    except Exception:  # noqa: BLE001 — a broken summary is empty
        return {}


def begin_turn(*, now_fn=None) -> int:
    """Open a new turn: a fresh id, a fresh timings record, and
    a cleared per-turn screen-read set. Returns the turn id.
    Never raises."""
    global _TURN_ID_COUNTER, _CURRENT_TURN_ID, _CURRENT_TIMINGS
    try:
        with _TURN_LOCK:
            _TURN_ID_COUNTER += 1
            _CURRENT_TURN_ID = _TURN_ID_COUNTER
            _TURN_SCREEN_HASHES.clear()
            _CURRENT_TIMINGS = TurnTimings(now_fn=now_fn)
            turn_id = _CURRENT_TURN_ID
        return turn_id
    except Exception:  # noqa: BLE001
        return _CURRENT_TURN_ID or 0


def end_turn() -> int | None:
    """Close the current turn: freeze its timings as the last
    turn and clear the id. Returns the closed turn id, or None
    outside a turn. Never raises."""
    global _CURRENT_TURN_ID, _CURRENT_TIMINGS, _LAST_TIMINGS
    global _LAST_TURN_ID
    try:
        with _TURN_LOCK:
            turn_id = _CURRENT_TURN_ID
            timings = _CURRENT_TIMINGS
            _CURRENT_TURN_ID = None
            _CURRENT_TIMINGS = None
            _TURN_SCREEN_HASHES.clear()
            if timings is not None:
                try:
                    timings.finish()
                except Exception:  # noqa: BLE001
                    pass
                _LAST_TIMINGS = timings
                _LAST_TURN_ID = turn_id
        return turn_id
    except Exception:  # noqa: BLE001
        return None


def current_turn_id() -> int | None:
    """The open turn's id, or None outside a turn."""
    with _TURN_LOCK:
        return _CURRENT_TURN_ID


def note_screen_read(frame_hash: str, *, purpose: str = "") -> bool:
    """Record one screen-frame collection in the current turn.

    Returns True when this IS a re-read violation — the same
    frame hash already collected in this turn — and records it
    (turn id, hash, purpose, monotonic stamp) plus one grep-able
    log line. Outside a turn there is nothing to violate, so
    the call records nothing and returns False. Never raises.
    """
    try:
        key = str(frame_hash or "")
        if not key:
            return False
        global _RE_READ_VIOLATION_TOTAL
        with _TURN_LOCK:
            turn_id = _CURRENT_TURN_ID
            if turn_id is None:
                return False
            if key in _TURN_SCREEN_HASHES:
                _RE_READ_VIOLATION_TOTAL += 1
                _RE_READ_VIOLATIONS.append({
                    "turn_id": turn_id,
                    "frame_hash": key,
                    "purpose": str(purpose or ""),
                    "at": time.monotonic(),
                })
                del _RE_READ_VIOLATIONS[:-_RE_READ_VIOLATIONS_MAX]
                print("[Turn] re-read violation: same frame "
                      "collected twice in turn %d (purpose %s)"
                      % (turn_id, purpose or "observe"))
                return True
            _TURN_SCREEN_HASHES.add(key)
            return False
    except Exception:  # noqa: BLE001 — the recorder never breaks a read
        return False


def re_read_violations() -> list[dict]:
    """A copy of every recorded re-read violation."""
    with _TURN_LOCK:
        return [dict(v) for v in _RE_READ_VIOLATIONS]


def re_read_violation_count() -> int:
    """How many re-read violations have been recorded."""
    with _TURN_LOCK:
        return _RE_READ_VIOLATION_TOTAL


def reset_turn_tracking() -> None:
    """Clear all turn tracking (tests only): ids, hashes,
    violations, current and last timings."""
    global _TURN_ID_COUNTER, _CURRENT_TURN_ID, _CURRENT_TIMINGS
    global _LAST_TIMINGS, _LAST_TURN_ID, _RE_READ_VIOLATION_TOTAL
    with _TURN_LOCK:
        _TURN_ID_COUNTER = 0
        _CURRENT_TURN_ID = None
        _LAST_TURN_ID = None
        _TURN_SCREEN_HASHES.clear()
        _RE_READ_VIOLATIONS.clear()
        _RE_READ_VIOLATION_TOTAL = 0
        _CURRENT_TIMINGS = None
        _LAST_TIMINGS = None



