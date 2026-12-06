"""Phase 22 — Real-time mastery (build plan §4/§5).

The voice surface for practice mode (22.1), per-tell measurement
(22.2), the review cycle (22.3) and the distribution report
(22.4); the proofs (22.5) are runs of these machines, not code.

Reuse map (plan §3): the moveset table is a record type in the
playbook store (core/memory/playbook_store.py — no new store);
the attempt ledger is the live_latency recorder extension
(§4c); the review cycle is a live_chain turn (teach.py:428);
the distribution report is a summary() extension. This module
is the voice surface + the pure domain logic those machines
share, on the phase17/20/21 tools-file precedent — the one new
file this phase needs, justified the same way: the handlers
need a home that is not the engine (which never speaks) and
not the store (which never decides).

Test seam (the phase21 precedent): production leaves
_PHASE22_INJECT empty. Keys: "store" (a PlaybookStore),
"ledger" (an AttemptLedger), "timings" (a ReflexTimings
summary dict), "guard" (no-arg -> refusal string or None),
"preflight" (title -> (refusal, notes)), "capture_fns"
((start, latest, stop) triple), "clock" (monotonic callable),
"frame_source" (no-arg -> latest_frame-style dict, practice
watcher only; W-85: production builds one from the Phase 12
capture loop — _production_frame_source() — when the key is
absent, and start() refuses honestly when no frame at all
can be produced, instead of claiming to watch).
"""

from __future__ import annotations

import copy
import json
import math
import re
import threading
import time

from .config import DATA_DIR as _DATA_DIR
from .memory.playbook_store import (
    load_playbook,
    table_reliability,
)
from .voice.live_latency import (
    REACTION_BUDGET_MS,
    STEP_BUDGET_MS,
    TIGHTENING_STEP_MS,
    AttemptLedger,
    distribution_summary,
)

_PHASE22_INJECT: dict = {}

# Module state across voice turns (in-memory only, like the
# reflex run in skills_games): the live practice session, the
# ledger + timings of the last reflex run, and the last review.
# W-86 limb (b): the ledger + timings are ALSO persisted to
# disk (data/phase22-last-ledger.json) so a review survives a
# restart — the in-memory copies are the live ones, the file is
# the reload source when memory is empty.
_PRACTICE_SESSION = None
_LAST_LEDGER: AttemptLedger | None = None
_LAST_TIMINGS: dict | None = None
_LAST_REVIEW: dict | None = None
_LAST_LEDGER_PATH = "phase22-last-ledger.json"

# W-86 (D-86): the proof opponents — the games the mastery
# round can run beyond dino/clicker. Sekiro is the proof game
# (boss fights are the proof opponents); the anti-cheat
# boundary stands — no online game, no anti-cheat game, no
# FPS-level promise. An opponent names its app; the table for
# (app, opponent) must exist in the playbook store first
# (practise the opponent to build its moveset table).
MASTERY_OPPONENTS = {
    "sekiro": {"app": "sekiro.exe",
               "opponents": ("Genichiro", "Isshin")},
}


def _last_ledger_path():
    """The persisted last-ledger file under the shared DATA_DIR."""
    from pathlib import Path

    return Path(_DATA_DIR) / _LAST_LEDGER_PATH


def _save_last_ledger(game, ledger, timings) -> None:
    """Persist the last ledger + timings to disk (W-86 limb
    (b)). Best effort, off the hot path — a failed write never
    breaks the run's own reporting."""
    try:
        path = _last_ledger_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "game": str(game or ""),
            "ledger": ledger.to_dict() if ledger is not None else None,
            "timings": timings or {},
        }, indent=2), encoding="utf-8")
    except Exception:  # noqa: BLE001 — persistence never breaks a run
        pass


def _load_last_ledger():
    """Reload the persisted last ledger + timings (W-86 limb
    (b)): (ledger, timings) or (None, None) when nothing was
    persisted or the file is unreadable. Never raises."""
    global _LAST_LEDGER, _LAST_TIMINGS
    try:
        data = json.loads(_last_ledger_path().read_text(
            encoding="utf-8"))
    except Exception:  # noqa: BLE001 — no file, no reload
        return None, None
    if not isinstance(data, dict) or not data.get("ledger"):
        return None, None
    try:
        ledger = AttemptLedger.from_dict(data.get("ledger"))
    except Exception:  # noqa: BLE001 — an unreadable ledger is no ledger
        return None, None
    if len(ledger) == 0:
        return None, None
    _LAST_LEDGER = ledger
    _LAST_TIMINGS = data.get("timings") or {}
    return _LAST_LEDGER, _LAST_TIMINGS

#: The reliability bar (D-M3): a run starts only when every
#: tell the run needs is proven and the table's reliability
#: is at least this.
RELIABILITY_BAR = 0.80
#: Graduation (10e §3, at tell grain): verified rounds needed.
GRADUATION_ROUNDS = 2
#: The smallest sample the review reasons over (D-A1).
MIN_ATTEMPTS_PER_ROUND = 5
#: Tightening stop rule (D-T3): reviews with no p95 improvement.
STOP_NO_IMPROVEMENT_REVIEWS = 3
#: False-positive ceiling (D-T3/D-A1): above this, tightening
#: stops and the signature narrows.
FALSE_POSITIVE_CEILING = 0.05

#: Feature kinds a tell signature may carry (D-M1).
FEATURE_KINDS = ("probe", "template", "context", "diff")


def _error(reason: str) -> str:
    return json.dumps({"ok": False, "message": reason})


def _ok(message: str, **extra) -> str:
    out = {"ok": True, "message": message}
    out.update(extra)
    return json.dumps(out)


def _store():
    """The playbook store (injected in tests, loaded in prod)."""
    if "store" in _PHASE22_INJECT:
        return _PHASE22_INJECT["store"]
    _notes, book = load_playbook()
    return book


def _clock():
    if "clock" in _PHASE22_INJECT:
        return _PHASE22_INJECT["clock"]
    return time.monotonic


# ---------------------------------------------------------------------------
# Production frame source (W-85 / D-22-1)
# ---------------------------------------------------------------------------
# The Phase 12 fast-vision seam, reused: the screen_capture
# loop is the frame pump the reflex loop itself observes
# through (core/desktop/reflex_loop.py ReflexSession._capture
# passes screen_capture.start_capture / latest_frame /
# stop_capture). Practice mode observes through the same pump
# and never acts — it takes no actuator at all.
#
# _ProductionFrameSource is lazy: nothing captures until the
# first call, so constructing one never starts a loop. If a
# loop is already running (a reflex run owns it), the source
# reuses it and never stops it; only a loop this source
# started is stopped, by close(). A start failure is
# remembered and returned on every call, so the watcher can
# refuse honestly instead of spinning on nothing.

class _ProductionFrameSource:
    """A latest_frame-style callable over the Phase 12 capture loop."""

    def __init__(self):
        self._started = False
        self._owns_loop = False
        self._failure = None

    def __call__(self):
        if self._failure is not None:
            return {"ok": False, "reason": self._failure}
        try:
            from .desktop import screen_capture
        except Exception as exc:  # noqa: BLE001 — no capture, no watch
            self._failure = ("the screen capture engine is "
                             "unavailable (%s)" % exc)
            return {"ok": False, "reason": self._failure}
        if not self._started:
            self._started = True
            try:
                started = screen_capture.start_capture(
                    monitor=1, target_fps=30)
            except Exception as exc:  # noqa: BLE001 — refuse, never guess
                self._failure = ("could not start screen capture "
                                 "(%s)" % exc)
                return {"ok": False, "reason": self._failure}
            if started.get("ok"):
                self._owns_loop = True
            elif "already running" in str(started.get("reason") or ""):
                # A reflex run owns the loop — reuse its frames.
                self._owns_loop = False
            else:
                self._failure = str(started.get("reason")
                                    or "screen capture would not start")
                return {"ok": False, "reason": self._failure}
        try:
            return screen_capture.latest_frame()
        except Exception as exc:  # noqa: BLE001 — a bad read refuses
            return {"ok": False, "reason": str(exc)}

    def close(self) -> None:
        """Stop the capture loop, but only one this source started."""
        if not self._owns_loop:
            return
        self._owns_loop = False
        try:
            from .desktop import screen_capture

            screen_capture.stop_capture()
        except Exception:  # noqa: BLE001 — stopping never breaks stop()
            pass


def _production_frame_source():
    """The production frame source for practice mode (W-85)."""
    return _ProductionFrameSource()


def _frame_usable(got) -> bool:
    """True when one frame-source call produced a real frame."""
    if got is None:
        return False
    if isinstance(got, dict):
        if got.get("ok") is False:
            return False
        return got.get("frame") is not None
    return True  # a bare frame array


def _frame_failure(got):
    """The refusal reason one failed frame-source call carries."""
    if isinstance(got, dict):
        return str(got.get("reason") or "no frame")
    return "no frame"


# ---------------------------------------------------------------------------
# §4a — the moveset table (pure domain logic; storage is the store)
# ---------------------------------------------------------------------------

def new_moveset_table(app: str, opponent: str, *,
                      created_from: str = "practice") -> dict:
    """A fresh table: UNPROVEN, version 1, no tells. Practice
    alone never graduates a table (§5.1d)."""
    return {"opponent": str(opponent or "").strip(),
            "app": str(app or "").strip(),
            "version": 1,
            "status": "unproven",
            "created_from": str(created_from or "practice"),
            "tells": [],
            "meta": {"rounds": 0, "attempts": 0,
                     "last_review": None,
                     "last_review_changes": {}}}


def validate_tell(tell: dict) -> list:
    """Compile-time checks for one tell (the Phase 12 §4e shape,
    at tell grain). Returns error strings, empty when valid."""
    errors = []
    if not isinstance(tell, dict):
        return ["a tell must be a dict"]
    if not str(tell.get("id") or "").strip():
        errors.append("a tell needs an id")
    features = tell.get("features")
    if not isinstance(features, list) or len(features) < 2:
        # D-M1: a tell is a multi-feature signature, never a
        # single signal. One feature alone is a guess.
        errors.append("a tell needs at least 2 features "
                      "(probe + template + context agree; "
                      "one feature alone is a guess)")
    else:
        for feature in features:
            if not isinstance(feature, dict) or \
                    feature.get("kind") not in FEATURE_KINDS:
                errors.append(
                    "tell feature kind must be one of %s"
                    % (", ".join(FEATURE_KINDS),))
    timing = tell.get("timing") or {}
    if not isinstance(timing, dict):
        errors.append("a tell needs a timing dict")
    else:
        try:
            earliest = float(timing.get("earliest_ms", 0))
            latest = float(timing.get("latest_ms", 0))
            fire_at = float(timing.get("fire_at_ms", 0))
            window = float(timing.get("window_ms", 0))
        except (TypeError, ValueError):
            errors.append("tell timing values must be numbers")
        else:
            if window <= 0 or latest <= 0:
                errors.append("a tell needs a positive timing window")
            if not (earliest <= fire_at <= latest):
                errors.append(
                    "fire_at_ms must sit inside "
                    "[earliest_ms, latest_ms] — firing before the "
                    "tell has happened is a guess")
    response = tell.get("response") or {}
    if not isinstance(response, dict) or not response.get("action"):
        errors.append("a tell needs a response with an action")
    return errors


def compute_window(intervals_ms: list) -> dict:
    """A timing window measured across repetitions (D-M2/D-P3),
    never asserted from one. window_ms is the longest observed
    tell-to-action interval; earliest/latest are the spread;
    fire_at_ms starts at the median interval. Fewer than 3
    repetitions is a thin window — recorded, never graduated."""
    intervals = sorted(float(v) for v in (intervals_ms or []))
    if not intervals:
        return {"window_ms": 0.0, "fire_at_ms": 0.0,
                "earliest_ms": 0.0, "latest_ms": 0.0,
                "repetitions": 0, "thin": True}
    n = len(intervals)
    median = intervals[n // 2] if n % 2 else \
        (intervals[n // 2 - 1] + intervals[n // 2]) / 2.0
    return {"window_ms": float(intervals[-1]),
            "fire_at_ms": float(median),
            "earliest_ms": float(intervals[0]),
            "latest_ms": float(intervals[-1]),
            "repetitions": n,
            "thin": n < 3}


def record_tell_observation(table: dict, tell_id: str, *,
                            features, intervals_ms,
                            response, rule_id: str | None = None) -> dict:
    """Add (or replace) one tell in a table from observed play.
    Returns {"ok", "tell"/"reason"}. A tell with fewer than 2
    features is refused at write time (D-M1); a tell with
    fewer than 3 repetitions is recorded thin + unproven (D-P3).
    The table version bumps — history is never silently edited."""
    if not isinstance(table, dict):
        return {"ok": False, "reason": "no moveset table to record into"}
    tell_id = str(tell_id or "").strip()
    if not tell_id:
        return {"ok": False, "reason": "a tell needs a name"}
    timing = compute_window(intervals_ms)
    tell = {"id": tell_id,
            "features": copy.deepcopy(list(features or [])),
            "response": {"rule_id": rule_id or ("rule-" + tell_id),
                         "action": copy.deepcopy(response or {}),
                         "rung": "scancode"},
            "timing": timing,
            "stats": {"n": 0, "hit": 0, "miss": 0, "late": 0,
                      "early": 0, "wrong": 0,
                      "reaction_p50_ms": None,
                      "reaction_p95_ms": None,
                      "reaction_p99_ms": None,
                      "false_positive_rate": None},
            "status": "unproven",
            "reliability": None,
            "verified_rounds": 0,
            "tightening": {"reviews_no_improvement": 0,
                           "floor_p95_ms": None,
                           "floor_hit_rate": None,
                           "history": []}}
    errors = validate_tell(tell)
    if errors:
        return {"ok": False, "reason": "; ".join(errors)}
    tells = [t for t in (table.get("tells") or [])
             if isinstance(t, dict) and t.get("id") != tell_id]
    tells.append(tell)
    table["tells"] = tells
    table["version"] = int(table.get("version") or 1) + 1
    return {"ok": True, "tell": copy.deepcopy(tell)}


def run_allowed(table: dict) -> tuple:
    """D-M3: may a live run start on this table? Every tell the
    run needs must be proven and reliability >= 0.80. Below the
    bar the refusal names the practice that would fix it."""
    if not isinstance(table, dict) or not table.get("tells"):
        return False, ("no moveset table — practise the opponent "
                       "first, so the loop has tells to read")
    unproven = [t.get("id") for t in table.get("tells") or []
                if isinstance(t, dict)
                and t.get("status") != "proven"]
    if unproven:
        return False, (
            "%d tell(s) unproven (%s) — practise first; a run "
            "never starts on an unproven table"
            % (len(unproven), ", ".join(unproven)))
    reliability = table_reliability(table)
    if reliability is None or reliability < RELIABILITY_BAR:
        return False, (
            "table reliability %s is below the %.2f bar — "
            "practise first"
            % ("unmeasured" if reliability is None
               else "%.2f" % reliability, RELIABILITY_BAR))
    return True, ""


# ---------------------------------------------------------------------------
# §4b — practice mode: watch and record, never act (D-P1/D-P4)
# ---------------------------------------------------------------------------

class PracticeSession:
    """A voice-started practice session (§5.1).

    The capture loop runs, the diff gate runs, and NO input is
    sent, by any path — the class takes no actuator at all, so
    a practice session that acted would need a second class,
    not a flag flip (D-P1). Only signatures are recorded
    (feature rects + pixel signatures + timings); no frame is
    saved, no screenshot is taken, no video is recorded (D-P4).

    How a window is measured: the watcher keeps a short ring
    of (time, changed fraction, changed rect); when the owner
    marks an onset by voice ("that was the overhead"), the
    session takes the most recent changed frame before the
    onset as the tell's first appearance, and the onset-to-
    appearance interval is one repetition's sample. The owner
    names the tell (D-P2) — an unnamed pattern is not recorded.
    """

    def __init__(self, app: str, opponent: str, *,
                 store=None, frame_source=None, guard=None,
                 preflight=None, clock=None, change_threshold=0.02):
        self.app = str(app or "").strip()
        self.opponent = str(opponent or "").strip()
        self._store = store if store is not None else _store()
        self._frame_source = frame_source
        self._guard = guard
        self._preflight = preflight
        self._clock = clock or _clock()
        self._change_threshold = float(change_threshold)
        self.started = False
        self.start_info: dict = {}
        self._prev_frame = None
        self._ring: list = []  # (t, fraction, rect) — last 60 frames
        self._onsets: dict = {}  # tell_id -> [interval samples]
        self._rects: dict = {}  # tell_id -> last changed rect
        self._stop = threading.Event()
        self._thread = None
        self.hub_calls = 0  # always 0: the session never acts

    # -- lifecycle -------------------------------------------------

    def start(self) -> dict:
        """Guard first, then pre-flight, then watch. Any refusal
        returns {"ok": False, "reason"} with nothing started."""
        guard = self._guard
        if guard is None:
            try:
                from .capture_guard import foreground_capture_block
                guard = foreground_capture_block
            except Exception:  # noqa: BLE001 — no guard, no watch
                guard = lambda: None  # noqa: E731
        try:
            blocked = guard()
        except Exception:  # noqa: BLE001 — guard failure refuses
            blocked = "the capture guard could not be read"
        if blocked:
            return {"ok": False, "reason": str(blocked)}
        preflight = self._preflight
        if preflight is None:
            try:
                from .desktop.reflex_loop import check_run_allowed
                preflight = check_run_allowed
            except Exception:  # noqa: BLE001 — no preflight, refuse
                return {"ok": False,
                        "reason": "the input pre-flight is unavailable"}
        try:
            refusal, _notes = preflight("")
        except Exception as exc:  # noqa: BLE001 — refuse, never guess
            refusal = "Pre-flight failed: %s" % exc
        if refusal:
            return {"ok": False, "reason": str(refusal)}
        # W-85 / D-22-1: no frame source, no claim of watching.
        # A false "I'm watching" is worse than a refusal — before
        # this fix start() returned ok with no thread at all
        # whenever frame_source was None, and every mark then
        # failed "I saw no change on screen".
        if self._frame_source is None:
            return {"ok": False,
                    "reason": ("no frame source is available — I "
                               "can't watch the screen, so I won't "
                               "claim to")}
        # Prove the source produces a frame before claiming to
        # watch: a source that only ever fails (no capture loop,
        # no engine) refuses here, with its own reason. The
        # loop needs a moment to warm (the first latest_frame
        # calls report "no frame buffered yet"), so the probe
        # retries briefly instead of failing on the first call.
        failure = None
        usable = False
        for _ in range(60):
            try:
                got = self._frame_source()
            except Exception as exc:  # noqa: BLE001 — a bad call is a miss
                failure = str(exc)
                got = None
            if _frame_usable(got):
                usable = True
                break
            failure = _frame_failure(got)
            time.sleep(0.05)
        if not usable:
            return {"ok": False,
                    "reason": ("the frame source produced no usable "
                               "frame (%s) — I can't watch the screen"
                               % (failure or "no frame"))}
        self.started = True
        self.start_info = {"app": self.app,
                           "opponent": self.opponent,
                           "at": self._clock()}
        self._thread = threading.Thread(
            target=self._watch_loop, daemon=True)
        self._thread.start()
        return {"ok": True, "reason": "",
                "message": ("Practising %s — I'm watching only, "
                            "not playing. Say \"that was the "
                            "<tell>\" when an attack lands."
                            % self.opponent)}

    def _watch_loop(self) -> None:
        """Pull frames, diff, remember — never act. The loop
        ends when stop() sets the event."""
        while not self._stop.is_set():
            try:
                got = self._frame_source()
            except Exception:  # noqa: BLE001 — a bad frame is skipped
                got = None
            if got is not None:
                self.observe_frame(got)
            self._stop.wait(1.0 / 30.0)

    def observe_frame(self, got) -> None:
        """One frame through the diff gate. Frames are diffed
        and dropped — only the changed rect + timestamp survive
        in the ring (D-P4: signatures, not video)."""
        try:
            from .desktop.reflex_loop import roi_diff
        except Exception:  # noqa: BLE001 — no differ, no observation
            return
        frame = got.get("frame") if isinstance(got, dict) else got
        if frame is None:
            return
        try:
            import numpy as np
            frame = np.asarray(frame)
        except Exception:  # noqa: BLE001 — not a frame
            return
        now = self._clock()
        if self._prev_frame is not None and \
                self._prev_frame.shape == frame.shape:
            try:
                fraction, rect, _mean = roi_diff(
                    self._prev_frame, frame)
            except Exception:  # noqa: BLE001 — diff failure skips
                fraction, rect = 0.0, None
            self._ring.append((now, float(fraction), rect))
            del self._ring[:-60]
        self._prev_frame = frame

    # -- marking + recording --------------------------------------

    def mark_onset(self, tell_id: str, response: str = "") -> dict:
        """The owner's voice marker: "that was the overhead".
        Takes the most recent changed frame before the onset as
        the tell's first appearance; the interval is one
        repetition's sample. An unnamed pattern is never
        recorded (D-P2)."""
        tell_id = str(tell_id or "").strip()
        if not self.started:
            return {"ok": False,
                    "reason": "no practice session is running — "
                              "start one first"}
        if not tell_id:
            return {"ok": False, "reason": "name the tell first"}
        now = self._clock()
        sample = None
        rect = None
        for t, fraction, changed_rect in reversed(self._ring):
            if fraction > self._change_threshold:
                sample = (now - t) * 1000.0
                rect = changed_rect
                break
        if sample is None:
            return {"ok": False,
                    "reason": ("I saw no change on screen before "
                               "that mark — say it again the moment "
                               "the attack lands")}
        # Rounded to 0.1 ms: the clock advances in float
        # seconds, and a 169.999... ms sample is not a
        # measurement anyone can read back.
        self._onsets.setdefault(tell_id, []).append(
            round(float(sample), 1))
        if rect is not None:
            self._rects[tell_id] = [int(v) for v in rect]
        return {"ok": True,
                "tell": tell_id,
                "repetitions": len(self._onsets[tell_id]),
                "interval_ms": round(float(sample), 1),
                "response": str(response or "")}

    def stop(self) -> dict:
        """End the session: build the table UNPROVEN from the
        recorded onsets, save it, speak the summary. A tell
        with fewer than 3 repetitions is thin and stays
        unproven (D-P3)."""
        self._stop.set()
        self.started = False
        # Release a capture loop this session's frame source
        # started (a loop another session owns is never stopped
        # here — the source's close() knows which it is).
        close = getattr(self._frame_source, "close", None)
        if callable(close):
            try:
                close()
            except Exception:  # noqa: BLE001 — stopping never breaks stop()
                pass
        table = new_moveset_table(self.app, self.opponent)
        recorded = []
        thin = []
        for tell_id, samples in sorted(self._onsets.items()):
            rect = self._rects.get(tell_id) or [0, 0, 0, 0]
            features = [
                {"kind": "probe", "rect": rect,
                 "op": "dark_pixels_gt", "value": 12},
                {"kind": "diff", "rect": rect, "value": 0.02},
                {"kind": "context", "state": "grounded",
                 "cooldown_ok": True},
            ]
            result = record_tell_observation(
                table, tell_id, features=features,
                intervals_ms=samples,
                response={"kind": "press", "key": "space"})
            if not result.get("ok"):
                continue
            recorded.append(tell_id)
            if len(samples) < 3:
                thin.append(tell_id)
        saved = self._store.save_moveset(table)
        summary = (
            "Practice done for %s: %d tell(s) recorded (%s). "
            % (self.opponent, len(recorded),
               ", ".join(recorded) if recorded else "none"))
        if thin:
            summary += ("Thin windows (fewer than 3 repetitions, "
                        "still unproven): %s. "
                        % ", ".join(thin))
        summary += ("The table is unproven — it graduates after "
                    "2 verified rounds, so practise again or run "
                    "a review round first.")
        return {"ok": bool(saved.get("saved")),
                "table": table,
                "recorded": recorded,
                "thin": thin,
                "hub_calls": self.hub_calls,
                "message": summary}


def note_reflex_run(game: str, report: dict, entries=None) -> dict:
    """The reflex run's results, kept for the review/report
    tools (wired from skills_games when a reflex run ends).
    ``report`` is the ReflexSession/ReflexEngine report dict;
    ``entries`` are the attempt ledger entries. Never raises."""
    global _LAST_LEDGER, _LAST_TIMINGS
    try:
        ledger = AttemptLedger()
        for entry in (entries or []):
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
                outcome=entry.get("outcome") or "unverified",
                rule_version=entry.get("rule_version"))
            outcome = entry.get("outcome") or "unverified"
            if outcome in ("hit", "late", "early"):
                ledger.update_verification(
                    entry.get("attempt_id"), verified=True,
                    t_effect_ms=entry.get("t_effect_ms"))
            elif outcome == "miss":
                ledger.update_verification(
                    entry.get("attempt_id"), verified=False,
                    t_effect_ms=entry.get("t_effect_ms"))
            elif outcome == "wrong-response":
                ledger.mark_outcome(entry.get("attempt_id"),
                                    "wrong-response")
            # "unverified" stays unverified — a missing verdict
            # is never rewritten as a miss (§0b).
        _LAST_LEDGER = ledger
        _LAST_TIMINGS = copy.deepcopy(
            (report or {}).get("timings") or {})
        # W-86 limb (b): persist, so the review survives a
        # restart — the file is reloaded lazily by last_ledger()
        # when memory is empty.
        _save_last_ledger(game, ledger, _LAST_TIMINGS)
        return {"ok": True, "attempts": len(ledger),
                "game": str(game or "")}
    except Exception as exc:  # noqa: BLE001 — noting never breaks
        return {"ok": False, "reason": str(exc)}


def last_ledger() -> AttemptLedger | None:
    if "ledger" in _PHASE22_INJECT:
        return _PHASE22_INJECT["ledger"]
    if _LAST_LEDGER is None:
        # W-86 limb (b): reload the persisted ledger when
        # memory is empty (a restart) instead of reporting
        # no_data for a round that really happened.
        _load_last_ledger()
    return _LAST_LEDGER


def last_timings() -> dict | None:
    if "timings" in _PHASE22_INJECT:
        return _PHASE22_INJECT["timings"]
    if _LAST_TIMINGS is None:
        _load_last_ledger()
    return _LAST_TIMINGS


# ---------------------------------------------------------------------------
# §4d/§5.3 — the review cycle: drain -> decide -> rewrite -> hand down
# ---------------------------------------------------------------------------

def _tell_stats_for_review(ledger, tell_id: str) -> dict | None:
    """Per-tell stats from the ledger (D-L2), or None when the
    ledger has no attempts for the tell."""
    if ledger is None:
        return None
    try:
        stats = ledger.per_tell_stats(tell_id)
    except Exception:  # noqa: BLE001 — no stats, no decision
        return None
    return stats if stats.get("n") else None


def _most_failures(stats: dict) -> str:
    """Which failure dominates this round's failures, or ""."""
    counts = (stats or {}).get("counts") or {}
    failures = {k: counts.get(k, 0)
                for k in ("late", "early", "wrong-response", "miss")}
    if not any(failures.values()):
        return ""
    return max(failures, key=failures.get)


def review_round(table: dict, ledger, *, loop_p99_ms=None,
                 corrections=None, tightening_step_ms=None) -> dict:
    """One review between rounds (§4d D-A1 + §5.3c D-A5/D-A6).

    Reads the ledger, decides exactly one thing per tell, and
    rewrites the table (version bump). Returns {"table",
    "decisions", "summary", "changed"}. Never raises; a review
    with nothing to reason over says so instead of deciding
    (P-3D: a review that says "no change" is still a review).

    Decision order per tell: reversion first (D-A5 — did the
    last review work?), then the D-A1 table, then the stop rule
    (D-T3 — 3 reviews with no p95 improvement, or a
    false-positive rate above 0.05, records the floor).
    """
    step = float(tightening_step_ms if tightening_step_ms is not None
                 else TIGHTENING_STEP_MS)
    decisions: list = []
    if not isinstance(table, dict):
        return {"table": table, "decisions": decisions,
                "changed": False,
                "summary": "No moveset table to review."}
    meta = table.setdefault("meta", {})
    last_changes = meta.get("last_review_changes") or {}
    new_changes: dict = {}
    tells = table.get("tells") or []
    for tell in tells:
        if not isinstance(tell, dict):
            continue
        tell_id = tell.get("id")
        stats = _tell_stats_for_review(ledger, tell_id)
        if stats is None:
            decisions.append({"tell": tell_id, "decision": "no_data",
                              "reason": "no attempts this round — "
                                        "kept as-is, stays unproven"})
            continue
        n = stats.get("n") or 0
        if n < MIN_ATTEMPTS_PER_ROUND:
            decisions.append({"tell": tell_id, "decision": "no_data",
                              "reason": "%d attempts — below the %d "
                                        "the review reasons over"
                                        % (n, MIN_ATTEMPTS_PER_ROUND)})
            continue
        hit_rate = stats.get("hit_rate") or 0.0
        reaction = stats.get("reaction_ms") or {}
        p95 = reaction.get("p95")
        fp_rate = stats.get("false_positive_rate") or 0.0
        timing = tell.setdefault("timing", {})
        tightening = tell.setdefault("tightening", {})
        # D-A5 first: did the last review's change work?
        prev = last_changes.get(tell_id) or {}
        if prev.get("change") and prev.get("hit_rate") is not None:
            if hit_rate < float(prev["hit_rate"]):
                # Revert: restore the pre-change timing/response.
                if prev.get("prev_fire_at_ms") is not None:
                    timing["fire_at_ms"] = prev["prev_fire_at_ms"]
                if prev.get("prev_response") is not None:
                    tell["response"] = copy.deepcopy(
                        prev["prev_response"])
                decisions.append({
                    "tell": tell_id, "decision": "revert",
                    "reason": ("last review moved %s and the hit "
                               "rate fell from %.2f to %.2f — "
                               "reverted" % (prev.get("change"),
                                            prev["hit_rate"],
                                            hit_rate))})
                continue
        # The stop rule (D-T3): track p95 improvement across
        # reviews; three reviews with none records the floor.
        prev_p95 = tightening.get("last_p95_ms")
        if p95 is not None and prev_p95 is not None and \
                p95 >= prev_p95:
            tightening["reviews_no_improvement"] = int(
                tightening.get("reviews_no_improvement") or 0) + 1
        elif p95 is not None:
            tightening["reviews_no_improvement"] = 0
        if p95 is not None:
            tightening["last_p95_ms"] = float(p95)
        if tightening.get("reviews_no_improvement", 0) >= \
                STOP_NO_IMPROVEMENT_REVIEWS:
            if tightening.get("floor_p95_ms") is None:
                tightening["floor_p95_ms"] = float(p95) \
                    if p95 is not None else None
                tightening["floor_hit_rate"] = float(hit_rate)
            decisions.append({
                "tell": tell_id, "decision": "floor",
                "reason": ("no p95 improvement across %d reviews — "
                           "tightening stopped, floor recorded "
                           "(p95 %s ms, hit rate %.2f)"
                           % (STOP_NO_IMPROVEMENT_REVIEWS,
                              tightening.get("floor_p95_ms"),
                              hit_rate))})
            continue
        if fp_rate > FALSE_POSITIVE_CEILING:
            # Narrow / raise threshold; retire if no feature
            # separates it (D-A1).
            narrowed = False
            for feature in (tell.get("features") or []):
                if not isinstance(feature, dict):
                    continue
                if feature.get("kind") == "template" and \
                        isinstance(feature.get("threshold"),
                                   (int, float)):
                    feature["threshold"] = min(
                        0.98, float(feature["threshold"]) + 0.05)
                    narrowed = True
                    break
                if feature.get("kind") == "probe" and \
                        isinstance(feature.get("value"),
                                   (int, float)):
                    feature["value"] = float(feature["value"]) * 1.1
                    narrowed = True
                    break
            decisions.append({
                "tell": tell_id,
                "decision": "narrow" if narrowed else "retire",
                "reason": ("false-positive rate %.2f is above the "
                           "%.2f ceiling — %s"
                           % (fp_rate, FALSE_POSITIVE_CEILING,
                              "signature narrowed"
                              if narrowed else
                              "no feature separates it; retired"))})
            if not narrowed:
                tell["status"] = "stale"
            new_changes[tell_id] = {
                "change": "narrow", "hit_rate": hit_rate,
                "prev_fire_at_ms": timing.get("fire_at_ms"),
                "prev_response": copy.deepcopy(tell.get("response"))}
            continue
        # D-A1: the window no longer fits the loop.
        latest = timing.get("latest_ms")
        if loop_p99_ms is not None and latest is not None and \
                float(latest) < float(loop_p99_ms):
            tell["status"] = "stale"
            decisions.append({
                "tell": tell_id, "decision": "stale",
                "reason": ("window latest %s ms is below the "
                           "loop's p99 reaction %s ms — the tell "
                           "no longer fits the loop"
                           % (latest, loop_p99_ms))})
            continue
        counts = stats.get("counts") or {}
        dominant = _most_failures(stats)
        # Graduation bookkeeping: a good round counts toward
        # the 2-verified-rounds bar.
        if hit_rate >= 0.90 and p95 is not None and \
                latest is not None and p95 <= float(latest):
            tell["verified_rounds"] = int(
                tell.get("verified_rounds") or 0) + 1
            if tell["verified_rounds"] >= GRADUATION_ROUNDS:
                tell["status"] = "proven"
            decisions.append({
                "tell": tell_id, "decision": "keep",
                "reason": ("hit rate %.2f, reaction p95 %s ms "
                           "inside the window — it works; do not "
                           "touch a working tell"
                           % (hit_rate, p95))})
            continue
        if 0.70 <= hit_rate < 0.90 and dominant == "late":
            # D-T2: one tightening step earlier, never past
            # earliest_ms (firing before the tell is a guess).
            prev_fire = float(timing.get("fire_at_ms") or 0)
            earliest = float(timing.get("earliest_ms") or 0)
            new_fire = max(earliest, prev_fire - step)
            timing["fire_at_ms"] = new_fire
            decisions.append({
                "tell": tell_id, "decision": "shift_earlier",
                "reason": ("hit rate %.2f, most failures late — "
                           "fire_at moved %.0f ms earlier "
                           "(%.0f -> %.0f ms)"
                           % (hit_rate, step, prev_fire, new_fire))})
            new_changes[tell_id] = {
                "change": "shift_earlier", "hit_rate": hit_rate,
                "prev_fire_at_ms": prev_fire,
                "prev_response": copy.deepcopy(tell.get("response"))}
            _record_tightening(tell, "shift_earlier", step)
            continue
        if 0.70 <= hit_rate < 0.90 and dominant == "early":
            # D-T4: early is a failure — shift later, never
            # tighten further.
            prev_fire = float(timing.get("fire_at_ms") or 0)
            latest_f = float(timing.get("latest_ms") or 0)
            new_fire = min(latest_f, prev_fire + step)
            timing["fire_at_ms"] = new_fire
            decisions.append({
                "tell": tell_id, "decision": "shift_later",
                "reason": ("hit rate %.2f, most failures early — "
                           "the loop fires before the tell; "
                           "fire_at moved %.0f ms later "
                           "(%.0f -> %.0f ms)"
                           % (hit_rate, step, prev_fire, new_fire))})
            new_changes[tell_id] = {
                "change": "shift_later", "hit_rate": hit_rate,
                "prev_fire_at_ms": prev_fire,
                "prev_response": copy.deepcopy(tell.get("response"))}
            _record_tightening(tell, "shift_later", step)
            continue
        if dominant == "wrong-response":
            applied = (corrections or {}).get(tell_id)
            if applied is not None:
                prev_response = copy.deepcopy(tell.get("response"))
                tell["response"] = copy.deepcopy(applied)
                decisions.append({
                    "tell": tell_id, "decision": "swap_response",
                    "reason": ("most failures are wrong-response — "
                               "swapped to the owner's correction")})
                new_changes[tell_id] = {
                    "change": "swap_response", "hit_rate": hit_rate,
                    "prev_fire_at_ms": timing.get("fire_at_ms"),
                    "prev_response": prev_response}
            else:
                decisions.append({
                    "tell": tell_id, "decision": "needs_correction",
                    "reason": ("most failures are wrong-response — "
                               "the tell is read correctly but the "
                               "response is wrong; no alternative "
                               "response recorded, so the owner "
                               "must correct it by voice")})
            continue
        if dominant == "miss":
            decisions.append({
                "tell": tell_id, "decision": "reclimb",
                "reason": ("most failures are miss — the action is "
                           "not landing; the brain loop re-climbs "
                           "the input ladder, the review does not "
                           "guess a rung")})
            continue
        decisions.append({
            "tell": tell_id, "decision": "keep",
            "reason": ("hit rate %.2f — no row of the decision "
                       "table fires; kept as-is"
                       % hit_rate)})
    # Refresh per-tell stats from the ledger (D-L2) and the
    # table's reliability; bump the version; stamp the review.
    if ledger is not None:
        for tell in tells:
            if not isinstance(tell, dict):
                continue
            stats = _tell_stats_for_review(ledger, tell.get("id"))
            if stats is None:
                continue
            reaction = stats.get("reaction_ms") or {}
            tell_stats = tell.setdefault("stats", {})
            tell_stats.update({
                "n": stats.get("n"),
                "hit": (stats.get("counts") or {}).get("hit", 0),
                "miss": (stats.get("counts") or {}).get("miss", 0),
                "late": (stats.get("counts") or {}).get("late", 0),
                "early": (stats.get("counts") or {}).get("early", 0),
                "wrong": (stats.get("counts") or {}).get(
                    "wrong-response", 0),
                "reaction_p50_ms": reaction.get("p50"),
                "reaction_p95_ms": reaction.get("p95"),
                "reaction_p99_ms": reaction.get("p99"),
                "false_positive_rate":
                    stats.get("false_positive_rate")})
            tell["reliability"] = stats.get("hit_rate")
    table["version"] = int(table.get("version") or 1) + 1
    meta["rounds"] = int(meta.get("rounds") or 0) + 1
    meta["last_review"] = "v%d" % table["version"]
    meta["last_review_changes"] = new_changes
    if table.get("tells") and all(
            isinstance(t, dict) and t.get("status") == "proven"
            for t in table["tells"]):
        table["status"] = "proven"
    changed = any(d.get("decision") not in ("keep", "no_data")
                  for d in decisions)
    parts = []
    for d in decisions:
        parts.append("%s: %s — %s"
                     % (d.get("tell"), d.get("decision"),
                        d.get("reason")))
    summary = ("Review %s: %s"
               % (meta.get("last_review"),
                  "; ".join(parts) if parts else "no tells to review"))
    return {"table": table, "decisions": decisions,
            "changed": changed, "summary": summary}


def _record_tightening(tell: dict, change: str, step_ms: float) -> None:
    """Append one tightening move to the tell's visible history
    (§4a D-M4): the review version that made it, and the step."""
    tightening = tell.setdefault("tightening", {})
    history = tightening.setdefault("history", [])
    history.append({"change": change, "step_ms": float(step_ms),
                    "fire_at_ms": (tell.get("timing") or {}).get(
                        "fire_at_ms")})
    del history[:-20]


def review_cycle_turn(store, table: dict, ledger, *,
                      loop_p99_ms=None, corrections=None,
                      executor=None, stop_check=None) -> dict:
    """The review as a live_chain turn (§4d/§3): drain the
    ledger -> decide -> rewrite -> hand down. The runner is
    unchanged (teach.py live_chain); the builder is the review.
    ``executor`` defaults to the local step functions; a caller
    may inject one (the funnel executor in production use).
    Returns the live_chain ReplayResult dict plus the review
    outcome under "review". A review attempted while a fight
    is in progress is refused by the caller — this function
    runs between rounds only (D-A2)."""
    from .brain.teach import live_chain

    state: dict = {"stage": "drain", "table": table,
                   "ledger": ledger, "review": None,
                   "store": store}

    def builder(chain_state):
        stage = chain_state.get("stage")
        if stage == "drain":
            chain_state["stage"] = "decide"
            return {"tool": "mastery_drain_ledger",
                    "args": {}, "verify": {"kind": "ok"}}
        if stage == "decide":
            chain_state["stage"] = "rewrite"
            return {"tool": "mastery_decide_review",
                    "args": {}, "verify": {"kind": "ok"}}
        if stage == "rewrite":
            chain_state["stage"] = "hand_down"
            return {"tool": "mastery_rewrite_table",
                    "args": {}, "verify": {"kind": "ok"}}
        if stage == "hand_down":
            chain_state["stage"] = "done"
            return {"tool": "mastery_hand_down_rules",
                    "args": {}, "verify": {"kind": "ok"}}
        return None

    def _executor(name, args):
        if name == "mastery_drain_ledger":
            state["stats"] = (
                ledger.summary() if ledger is not None else
                {"attempts": 0, "counts": {}, "per_tell": {}})
            return {"ok": True,
                    "attempts": state["stats"].get("attempts")}
        if name == "mastery_decide_review":
            state["review"] = review_round(
                table, ledger, loop_p99_ms=loop_p99_ms,
                corrections=corrections)
            return {"ok": True,
                    "decisions": state["review"]["decisions"]}
        if name == "mastery_rewrite_table":
            saved = store.save_moveset(table) \
                if store is not None and hasattr(store, "save_moveset") \
                else {"saved": False}
            return {"ok": bool(saved.get("saved")),
                    "version": table.get("version")}
        if name == "mastery_hand_down_rules":
            # The hand-down itself is the engine's atomic
            # hand_down() between iterations (Phase 12 §4d) —
            # the review records the version the next round
            # runs; the engine call happens at run start.
            return {"ok": True,
                    "rules_version": table.get("version")}
        raise ValueError("unknown review step %r" % name)

    run_executor = executor or _executor
    result = live_chain(builder, run_executor, state,
                        available_tools=(
                            "mastery_drain_ledger",
                            "mastery_decide_review",
                            "mastery_rewrite_table",
                            "mastery_hand_down_rules"),
                        stop_check=stop_check, max_steps=5)
    global _LAST_REVIEW
    review = state.get("review") or {}
    if review:
        _LAST_REVIEW = review
    return {"status": result.status,
            "steps_completed": result.steps_completed,
            "reason": result.reason,
            "review": review}


# ---------------------------------------------------------------------------
# §4e/§5.4 — the distribution report + the fit table (D-B1..D-B5)
# ---------------------------------------------------------------------------

def format_reaction(tell_id: str, stats: dict) -> str:
    """One reaction, always as its distribution (D-B5): no
    single-number reaction claim appears anywhere in this
    phase — not in a report, not in a spoken summary."""
    reaction = (stats or {}).get("reaction_ms") or {}
    n = reaction.get("n") or (stats or {}).get("n") or 0

    def _ms(value):
        return "unmeasured" if value is None else "%.0f ms" % value

    return ("%s: p50 %s, p95 %s, p99 %s, worst %s, "
            "%d over the %.0f ms budget in %d attempts"
            % (tell_id, _ms(reaction.get("p50")),
               _ms(reaction.get("p95")), _ms(reaction.get("p99")),
               _ms(reaction.get("worst")),
               reaction.get("count_over") or 0,
               REACTION_BUDGET_MS, n))


def distribution_report(timings_summary=None,
                        ledger_summary=None) -> dict:
    """The distribution report (§4e): per stage and per
    reaction, p50/p95/p99 + worst + count-over. Computed from
    the timing ring + the ledger and nowhere else (D-L2)."""
    stages = {}
    if isinstance(timings_summary, dict):
        for name, dist in (timings_summary.get("stages") or {}).items():
            if not isinstance(dist, dict):
                continue
            stages[name] = {
                "p50": dist.get("p50"), "p95": dist.get("p95"),
                "p99": dist.get("p99"), "worst": dist.get("worst"),
                "count_over": dist.get("count_over", 0),
                "n": dist.get("n", 0),
                "budget_ms": STEP_BUDGET_MS}
        reaction = timings_summary.get("reaction_ms") or {}
        stages["reaction_ms"] = {
            "p50": reaction.get("p50"), "p95": reaction.get("p95"),
            "p99": reaction.get("p99"),
            "worst": reaction.get("worst"),
            "count_over": reaction.get("count_over", 0),
            "n": reaction.get("n", 0),
            "budget_ms": REACTION_BUDGET_MS}
    per_tell = {}
    if isinstance(ledger_summary, dict):
        for tell_id, stats in \
                (ledger_summary.get("per_tell") or {}).items():
            per_tell[tell_id] = {
                "reaction": (stats or {}).get("reaction_ms") or {},
                "hit_rate": stats.get("hit_rate"),
                "false_positive_rate":
                    stats.get("false_positive_rate"),
                "counts": stats.get("counts") or {}}
    return {"stages": stages, "per_tell": per_tell,
            "iterations": (timings_summary or {}).get("iterations"),
            "attempts": (ledger_summary or {}).get("attempts")}


def fit_table(tasks: list) -> list:
    """The three-verdict fit table (§4e D-B2). Each task is
    {"name", "budget_ms", "p99_ms", "worst_ms"}. Verdicts:
    FITS (p99 and worst inside), FITS AT p99, NOT AT WORST
    (p99 inside, worst outside), DOES NOT FIT (p99 outside).
    A missing p99 is unmeasured — never a fit."""
    rows = []
    for task in (tasks or []):
        if not isinstance(task, dict):
            continue
        name = str(task.get("name") or "unnamed")
        budget = task.get("budget_ms")
        p99 = task.get("p99_ms")
        worst = task.get("worst_ms")
        if budget is None or p99 is None:
            verdict = "UNMEASURED"
            reason = "no measured p99 — unmeasured, never a fit"
        elif float(p99) > float(budget):
            verdict = "DOES NOT FIT"
            reason = ("p99 %.1f ms is outside the %.1f ms budget"
                      % (p99, budget))
        elif worst is not None and float(worst) > float(budget):
            verdict = "FITS AT p99, NOT AT WORST"
            reason = ("p99 %.1f ms fits, but the worst frame "
                      "%.1f ms does not — the task usually fits; "
                      "the proof may claim p99, never \"always\""
                      % (p99, worst))
        else:
            verdict = "FITS"
            reason = ("p99 %.1f ms and worst %s ms are inside the "
                      "%.1f ms budget"
                      % (p99, "%.1f" % worst if worst is not None
                         else "unmeasured", budget))
        rows.append({"task": name, "budget_ms": budget,
                     "p99_ms": p99, "worst_ms": worst,
                     "verdict": verdict, "reason": reason})
    return rows


# ---------------------------------------------------------------------------
# §4d D-A3 — owner corrections: two new classifier kinds
# ---------------------------------------------------------------------------

_RESPONSE_WORDS = ("parry", "dodge", "jump", "block", "duck",
                   "click", "roll", "attack")
_TIMING_WORDS = ("earlier", "later", "too soon", "too late",
                 "sooner", "quicker", "faster")


def classify_mastery_utterance(text: str):
    """A mid-fight utterance about a tell -> "tell_correction" |
    "timing_correction" | None. Pure, never raises. Timing wins
    when the utterance names a timing ("parry earlier", "you're
    jumping too soon"); a tell correction names the tell
    ("that's the sweep, not the thrust"). Anything else is not
    a mastery correction — the generic hook owns it."""
    try:
        low = re.sub(r"\s+", " ", str(text or "").strip().lower())
        if not low:
            return None
        if any(word in low for word in _TIMING_WORDS) and \
                any(word in low for word in _RESPONSE_WORDS):
            return "timing_correction"
        if re.search(r"that'?s the \w+|that was the \w+|"
                     r"that is the \w+", low) and \
                (" not " in " %s " % low or " instead of " in low):
            return "tell_correction"
        if low.startswith(("that is ", "that was ", "that's ")) and \
                any(word in low for word in _RESPONSE_WORDS):
            return "tell_correction"
        return None
    except Exception:  # noqa: BLE001 — classification never breaks
        return None


def apply_mastery_correction(store, *, app, opponent, text):
    """Route a mastery correction through the correction hook
    (D-A3): the contract is unchanged — a correction is a note
    until its run verifies; dangerous corrections are refused
    at record time. Returns {"kind", "recorded", "reason"}."""
    kind = classify_mastery_utterance(text)
    if kind is None:
        return {"kind": None, "recorded": False,
                "reason": "not a tell or timing correction"}
    try:
        from .brain.task_correction import record_correction
        task_name = "moveset:%s:%s" % (app, opponent)
        result = record_correction(
            store, task_name=task_name, correction_text=text)
        return {"kind": kind,
                "recorded": bool(result.get("recorded")),
                "reason": result.get("reason", "")}
    except Exception as exc:  # noqa: BLE001 — recording never breaks
        return {"kind": kind, "recorded": False,
                "reason": f"correction failed: {exc}"}


# ---------------------------------------------------------------------------
# Voice handlers (JSON, the phase21 precedent) + registration
# ---------------------------------------------------------------------------

def mastery_practice_handler(action: str = "status",
                             opponent: str = "",
                             app: str = "",
                             tell: str = "",
                             response: str = "") -> str:
    """Practice mode (22.1): start / mark / stop / status.
    Start watches only — it never acts. Mark records one
    onset for a named tell. Stop writes the table UNPROVEN
    and speaks the summary."""
    global _PRACTICE_SESSION
    verb = (action or "").strip().lower()
    if verb == "start":
        if _PRACTICE_SESSION is not None and \
                _PRACTICE_SESSION.started:
            return _error("A practice session is already running "
                          "for %s — stop it first."
                          % _PRACTICE_SESSION.opponent)
        opponent = str(opponent or "").strip()
        if not opponent:
            return _error("Name the opponent or task to practise "
                          "(e.g. Genichiro).")
        session = PracticeSession(
            app or "unknown", opponent, store=_store(),
            frame_source=_PHASE22_INJECT.get("frame_source")
            or _production_frame_source(),
            guard=_PHASE22_INJECT.get("guard"),
            preflight=_PHASE22_INJECT.get("preflight"),
            clock=_PHASE22_INJECT.get("clock"))
        started = session.start()
        if not started.get("ok"):
            return _error("I can't start practice — %s"
                          % started.get("reason"))
        _PRACTICE_SESSION = session
        return _ok(started.get("message", ""), opponent=opponent,
                   app=app or "unknown")
    if verb == "mark":
        if _PRACTICE_SESSION is None or \
                not _PRACTICE_SESSION.started:
            return _error("No practice session is running — "
                          "start one first.")
        marked = _PRACTICE_SESSION.mark_onset(tell, response)
        if not marked.get("ok"):
            return _error(marked.get("reason", "could not mark that"))
        return _ok("Marked %s — repetition %d, about %.0f ms from "
                   "the tell's first change."
                   % (marked["tell"], marked["repetitions"],
                      marked["interval_ms"]),
                   tell=marked["tell"],
                   repetitions=marked["repetitions"])
    if verb == "stop":
        if _PRACTICE_SESSION is None:
            return _error("No practice session to stop.")
        stopped = _PRACTICE_SESSION.stop()
        _PRACTICE_SESSION = None
        return _ok(stopped.get("message", ""),
                   recorded=stopped.get("recorded"),
                   thin=stopped.get("thin"),
                   hub_calls=stopped.get("hub_calls"))
    if verb == "status":
        if _PRACTICE_SESSION is None or \
                not _PRACTICE_SESSION.started:
            return _ok("No practice session is running.")
        session = _PRACTICE_SESSION
        return _ok("Practising %s — %d tell(s) marked so far, "
                   "watching only, no input sent."
                   % (session.opponent, len(session._onsets)),
                   opponent=session.opponent,
                   tells=sorted(session._onsets))
    return _error("Unknown practice action %r — start, mark, stop "
                  "or status." % verb)


def mastery_round_handler(opponent: str = "", app: str = "",
                          max_seconds: int = 300) -> str:
    """Fight one mastery round (W-86): the voice path to a
    boss-fight table. The opponent resolves to its app through
    MASTERY_OPPONENTS (Sekiro's Genichiro / Isshin are the
    proof opponents); an explicit app overrides the registry.
    The round runs in skills_games (start_mastery_round) and
    the ledger it leaves behind carries the table's tell ids,
    so the review after it has per-tell data. T2: starting a
    round asks first."""
    name = str(opponent or "").strip()
    if not name:
        return _error("Name the opponent to fight — Genichiro or "
                      "Isshin.")
    resolved_app = str(app or "").strip()
    if not resolved_app:
        for _game, spec in MASTERY_OPPONENTS.items():
            if name.lower() in [o.lower()
                                for o in spec.get("opponents") or ()]:
                resolved_app = spec.get("app") or ""
                break
    if not resolved_app:
        known = ", ".join(
            o for spec in MASTERY_OPPONENTS.values()
            for o in spec.get("opponents") or ())
        return _error(f"I don't know an opponent called {name!r} — "
                      f"the proof opponents are {known}.")
    try:
        seconds = int(max_seconds or 300)
    except (TypeError, ValueError):
        seconds = 300
    from . import skills_games as _games

    message = _games.start_mastery_round(
        resolved_app, name, max_seconds=seconds)
    return _ok(message, opponent=name, app=resolved_app)


def mastery_review_handler(action: str = "status",
                           opponent: str = "",
                           app: str = "") -> str:
    """The review cycle (22.3): review / status / history.
    Review runs between rounds only — it never runs while a
    fight is in progress."""
    verb = (action or "").strip().lower()
    if verb == "status":
        if _LAST_REVIEW is None:
            return _ok("No review has run yet — fight a round "
                       "first, then review it.")
        return _ok(_LAST_REVIEW.get("summary", ""),
                   decisions=_LAST_REVIEW.get("decisions"))
    if verb == "history":
        table = _store().get_moveset(app, opponent) \
            if opponent else None
        if table is None:
            return _error("No moveset table for %r — practise it "
                          "first." % opponent)
        history = []
        for tell in (table.get("tells") or []):
            history.append({
                "tell": tell.get("id"),
                "status": tell.get("status"),
                "tightening": (tell.get("tightening") or {}).get(
                    "history", []),
                "floor_p95_ms": (tell.get("tightening") or {}).get(
                    "floor_p95_ms")})
        return _ok("Tightening history for %s." % opponent,
                   history=history, version=table.get("version"))
    if verb == "review":
        opponent = str(opponent or "").strip()
        if not opponent:
            return _error("Name the opponent or task to review.")
        store = _store()
        table = store.get_moveset(app or "unknown", opponent)
        if table is None:
            return _error("No moveset table for %r — practise it "
                          "first." % opponent)
        ledger = last_ledger()
        if ledger is None or len(ledger) == 0:
            return _error("No attempts in the ledger to review — "
                          "fight a round first.")
        turned = review_cycle_turn(store, table, ledger)
        if turned.get("status") != "completed":
            return _error("The review halted: %s"
                          % turned.get("reason"))
        review = turned.get("review") or {}
        return _ok(review.get("summary", "Review done."),
                   decisions=review.get("decisions"),
                   version=table.get("version"))
    return _error("Unknown review action %r — review, status or "
                  "history." % verb)


def mastery_ledger_handler(opponent: str = "",
                           app: str = "",
                           tell: str = "") -> str:
    """The attempt ledger, read (22.2): per-tell stats with the
    full reaction distribution — never a bare number (D-B5)."""
    ledger = last_ledger()
    if ledger is None or len(ledger) == 0:
        return _ok("The attempt ledger is empty — no reflex "
                   "actions recorded yet.")
    if tell:
        stats = ledger.per_tell_stats(tell)
        if not stats.get("n"):
            return _ok("No attempts recorded for tell %r yet."
                       % tell, tell=tell)
        return _ok(format_reaction(tell, stats),
                   tell=tell, stats=stats)
    summary = ledger.summary()
    lines = []
    for tell_id, stats in summary.get("per_tell", {}).items():
        lines.append(format_reaction(tell_id, stats))
    return _ok("Attempt ledger: %d attempts. %s"
               % (summary.get("attempts"),
                  " ".join(lines) if lines else "no tells yet."),
               summary=summary)


def mastery_report_handler(opponent: str = "",
                           app: str = "") -> str:
    """The distribution report + fit table, read (22.4)."""
    timings = last_timings()
    ledger = last_ledger()
    ledger_summary = ledger.summary() if ledger is not None else None
    report = distribution_report(timings, ledger_summary)
    tasks = []
    for tell_id, per in (report.get("per_tell") or {}).items():
        reaction = per.get("reaction") or {}
        tasks.append({"name": tell_id,
                      "budget_ms": REACTION_BUDGET_MS,
                      "p99_ms": reaction.get("p99"),
                      "worst_ms": reaction.get("worst")})
    for name, dist in (report.get("stages") or {}).items():
        if name == "reaction_ms":
            # Per-tell reactions already cover this; listing it
            # again would double-count one distribution.
            continue
        tasks.append({"name": "stage:" + name,
                      "budget_ms": dist.get("budget_ms"),
                      "p99_ms": dist.get("p99"),
                      "worst_ms": dist.get("worst")})
    fits = fit_table(tasks)
    counts = {}
    for row in fits:
        counts[row["verdict"]] = counts.get(row["verdict"], 0) + 1
    lines = ["%s: %s" % (row["task"], row["verdict"])
             for row in fits]
    return _ok("Distribution report: %s"
               % ("; ".join(lines) if lines else "nothing measured "
                  "yet — run a reflex round first."),
               report=report, fit_table=fits, fit_counts=counts)


def mastery_table_handler(action: str = "show",
                          opponent: str = "",
                          app: str = "",
                          tell: str = "") -> str:
    """Moveset tables, visible + forgettable (22.1 D-M4):
    show / list / forget. Forget is the owner's control over a
    bad table — it asks first (confirm-gated)."""
    verb = (action or "").strip().lower()
    store = _store()
    if verb == "list":
        rows = store.list_movesets()
        if not rows:
            return _ok("No moveset tables recorded yet — practise "
                       "an opponent first.")
        lines = ["%s in %s — v%s, %s, %d tell(s), reliability %s"
                 % (r["opponent"], r["app"], r["version"],
                    r["status"], r["tells"],
                    ("%.2f" % r["reliability"])
                    if r["reliability"] is not None else "unmeasured")
                 for r in rows]
        return _ok("Moveset tables: " + "; ".join(lines) + ".",
                   tables=rows)
    if verb == "show":
        opponent = str(opponent or "").strip()
        if not opponent:
            return _error("Name the opponent or task to show.")
        table = store.get_moveset(app or "unknown", opponent)
        if table is None:
            return _error("No moveset table for %r." % opponent)
        lines = []
        for tell in (table.get("tells") or []):
            stats = tell.get("stats") or {}
            lines.append(
                "%s (%s): window %s ms, fire at %s ms, %d attempts, "
                "hit rate %s"
                % (tell.get("id"), tell.get("status"),
                   (tell.get("timing") or {}).get("window_ms"),
                   (tell.get("timing") or {}).get("fire_at_ms"),
                   stats.get("n") or 0,
                   ("%.2f" % tell.get("reliability"))
                   if tell.get("reliability") is not None
                   else "unmeasured"))
        return _ok("Moveset table for %s (v%s, %s): %s"
                   % (opponent, table.get("version"),
                      table.get("status"),
                      "; ".join(lines) if lines else "no tells yet."),
                   table=table)
    if verb == "forget":
        opponent = str(opponent or "").strip()
        if not opponent:
            return _error("Name the opponent or task to forget.")
        forgotten = store.forget_moveset(app or "unknown", opponent,
                                         tell_id=(tell or None))
        if not forgotten:
            return _error("Nothing to forget for %r." % opponent)
        if tell:
            return _ok("Forgot tell %r from %s's table."
                       % (tell, opponent))
        return _ok("Forgot the whole moveset table for %s."
                   % opponent)
    return _error("Unknown table action %r — show, list or forget."
                  % verb)


def register_all(registry) -> None:
    """Register the Phase 22 tools. Practice/review/table are
    T2 (confirm-gated — they start sessions, rewrite rules, or
    forget tables); ledger/report are T0 reads."""
    registry.register(
        name="mastery_practice",
        description="Practise a fast opponent or task so VYUK can learn its tells — VYUK watches only and never plays during practice. action 'start' begins watching (name the opponent, e.g. Genichiro); 'mark' records the moment an attack lands (name the tell, e.g. overhead); 'stop' ends the session, writes the moveset table as unproven, and speaks what was recorded; 'status' says what is being practised. A tell needs at least 3 repetitions for a measured timing window. This asks first.",
        parameters={"type": "object", "properties": {
            "action": {"type": "string",
                       "description": "start, mark, stop or status"},
            "opponent": {"type": "string",
                         "description": "The opponent or fast task to practise, e.g. Genichiro"},
            "app": {"type": "string",
                    "description": "The app the opponent is in (default: unknown)"},
            "tell": {"type": "string",
                     "description": "For action 'mark': the tell's name, e.g. overhead"},
            "response": {"type": "string",
                         "description": "For action 'mark': the response that follows the tell, e.g. parry"},
        }, "required": ["action"]},
        handler=mastery_practice_handler,
    )
    registry.register(
        name="mastery_review",
        description="Review the last round and rewrite the reflex rules between rounds — never during a fight. action 'review' reads the attempt ledger, decides one change per tell (shift timing, swap response, narrow, retire, or stop tightening at the floor), bumps the table version and speaks the summary; 'status' repeats the last review; 'history' shows the tightening history per tell. This asks first.",
        parameters={"type": "object", "properties": {
            "action": {"type": "string",
                       "description": "review, status or history"},
            "opponent": {"type": "string",
                         "description": "The opponent or fast task to review"},
            "app": {"type": "string",
                    "description": "The app the opponent is in (default: unknown)"},
        }, "required": ["action"]},
        handler=mastery_review_handler,
    )
    registry.register(
        name="mastery_round",
        description="Fight one mastery round against a proof opponent — Sekiro's Genichiro or Isshin. The round runs the opponent's moveset table through the reflex loop (one rule per tell, rule id = tell id), so the attempt ledger carries the table's tell ids and the review after it has per-tell data. A round needs the opponent's moveset table first (practise the opponent to build it). This asks first.",
        parameters={"type": "object", "properties": {
            "opponent": {"type": "string",
                         "description": "The opponent to fight, e.g. Genichiro or Isshin (required)"},
            "app": {"type": "string",
                    "description": "The app the opponent is in (default: the proof game's app)"},
            "max_seconds": {"type": "integer",
                            "description": "How long the round runs at most, in seconds (default 300)"},
        }, "required": ["opponent"]},
        handler=mastery_round_handler,
    )
    registry.register(
        name="mastery_ledger",
        description="How did each tell do? The attempt ledger, read-only: per-tell hit rate, false-positive rate, and the full reaction distribution (p50, p95, p99, worst frame, count over budget) — never a single number. Name a tell for its numbers, or leave it blank for every tell. Read-only.",
        parameters={"type": "object", "properties": {
            "opponent": {"type": "string",
                         "description": "The opponent or fast task (not needed — the ledger is the last run's)"},
            "app": {"type": "string",
                    "description": "The app the opponent is in"},
            "tell": {"type": "string",
                     "description": "One tell's numbers, e.g. overhead (default: every tell)"},
        }, "required": []},
        handler=mastery_ledger_handler,
    )
    registry.register(
        name="mastery_report",
        description="Does this task fit the reflex loop? The distribution report, read-only: p50, p95, p99, worst frame and count over budget for every stage and every reaction, plus the fit table — FITS, FITS AT p99 NOT AT WORST, or DOES NOT FIT — with the numbers behind each verdict. Read-only.",
        parameters={"type": "object", "properties": {
            "opponent": {"type": "string",
                         "description": "The opponent or fast task (not needed — the report is the last run's)"},
            "app": {"type": "string",
                    "description": "The app the opponent is in"},
        }, "required": []},
        handler=mastery_report_handler,
    )
    registry.register(
        name="mastery_table",
        description="Show or forget a moveset table: what VYUK knows about an opponent — its tells, timing windows, hit rates and tightening history. action 'show' reads one table, 'list' lists every table, 'forget' deletes a whole table (or one tell, named) — forgetting asks first. This asks first when forgetting.",
        parameters={"type": "object", "properties": {
            "action": {"type": "string",
                       "description": "show, list or forget"},
            "opponent": {"type": "string",
                         "description": "The opponent or fast task"},
            "app": {"type": "string",
                    "description": "The app the opponent is in (default: unknown)"},
            "tell": {"type": "string",
                     "description": "For action 'forget': one tell to forget instead of the whole table"},
        }, "required": ["action"]},
        handler=mastery_table_handler,
    )
