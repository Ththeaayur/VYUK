"""Phase 10d — the unified input ladder (core/desktop/input_ladder.py).

Generalises the HA-1 typing ladder (core/desktop/uia_type.py,
uia_send.py) — which already works — into ONE ladder for every
injected input (type, click, hotkey, drag, hold). No new input
*mechanism* is invented: the ladder only composes mechanisms
that already exist (UIA patterns, the SendInput hub, the
clipboard-paste escape hatch inside the typing ladder). One thin
registry tool, ``input_attempt``, owns the ladder; the existing
tools do the work.

The ladder, per §4.1 of the 10d plan:

    attempt(input, target, expected_effect):
        1. PRE-FLIGHT (no input sent yet): failsafe, password
           gate (type only), UIPI integrity vs VYUK, anti-cheat
           wall, focus expectation.
        2. RUNG uia — UIA pattern (click: Invoke / click_input;
           type: the typing ladder, which climbs internally).
           Verify.
        3. RUNG vk — SendInput virtual-key / Unicode (the hub).
           Verify. On silent-drop, step up.
        4. RUNG scancode — SendInput scan-code (the hub; the
           ceiling of honest user-mode input). Verify. On
           silent-drop, step up.
        5. RUNG timing — SendInput + timing: held durations,
           stepped movement, one longer retry. Verify.
        6. RUNG paste — clipboard paste, TYPE ONLY, inside the
           typing ladder (HA-6 rule, unchanged).
        7. HALT — no rung verified an effect: report exactly
           which rungs were tried, what each verification
           showed, and the most likely reason. Nothing claimed.

Binding rules (carried over from the typing ladder):

* Try rung N, verify, step up ONLY on verified failure — the
  silent-drop signature, and only that signature, authorises
  stepping up: the hub accepted every event AND the
  verification channel shows no change. A hub refusal (or a
  tool reporting the input was not sent) is a DELIVERY
  failure — it stops the ladder, it does not step up.
* Never escalate speculatively; never send the same input twice
  because a rung "might" have failed. A verdict of
  "unverifiable" (no channel could judge) also stops the ladder
  — re-sending on "cannot tell" would double-press for no
  reason, and a hotkey with no read-back channel is reported
  unverified, exactly as press_hotkey already is.
* Never silently escalate: the result names the rung that
  landed ("as scan-code keystrokes — the target dropped
  virtual-key input", the typing ladder's wording).
* Never guess: ambiguity refuses or aborts, as before.

Per-app rung memory (the one genuinely new piece of state, and
it is DATA, not code): the rung that last verified per
(app, action) is recorded in a small JSON file under DATA_DIR
(``input_rungs.json``), so the next session starts at the rung
that worked instead of re-climbing from R0 — but always
verifies, and steps down again if the remembered rung stops
verifying (a remembered rung is a hint, never a claim).

Why a JSON file and not the action journal (the plan's first
choice): the journal (core/desktop/action_journal.py) is an
append-only receipt store keyed by receipt id, storing only
argument-signature hashes — it cannot answer "what rung worked
last for (app, action)" without a full scan and parsing
free-text outcomes, which is the wrong shape for a lookup
table. No teach-lesson store exists in this tree to reuse.
The JSON file follows the existing precedent for small JSON
state in DATA_DIR (browser_toggle.py's flag file,
control_files.py's JSON store). A corrupt file is renamed
aside (``input_rungs.json.corrupt`` — evidence preserved, the
journal's fail-loud spirit) and the memory starts fresh; input
never breaks because a hint cache broke.

Verification channels (§4.2), in order:

1. Control read-back — the typing ladder's own rung-5
   read-back for type (the "Typed " contract).
2. Expectation verdict — wait_for_effect + verify_expectation.
3. Screen diff — before/after screenshots, fraction changed.
4. No channel — reported unverified, never "done".

Windows-only: the rungs are UIA patterns and SendInput shapes.
On a non-Windows host input_attempt refuses outright instead
of pretending the rungs apply — the Mac backend has its own
single-rung shape (CGEventPost, TCC-gated) owned by the Mac
phases, and this module does not touch it. run_ladder itself
is platform-independent (pure orchestration over an injected
executor), so its logic is fully testable headless.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from .control_base import _DATA_DIR, _is_windows

# ---------------------------------------------------------------------------
# Rung vocabulary — shared with the typing ladder's wording.
# ---------------------------------------------------------------------------

#: R0 — UIA patterns (ValuePattern.SetValue, InvokePattern.Invoke,
#: click_input). The app is *told*, not *pressed*.
RUNG_UIA = "uia"
#: R1 — SendInput virtual-key / Unicode (the hub).
RUNG_VK = "vk"
#: R2 — SendInput scan-code (the hub). The ceiling of honest
#: user-mode input: everything above it needs a driver (out of
#: scope: admin, signing, $0 violated) or hardware.
RUNG_SCANCODE = "scancode"
#: R3 — SendInput + timing (R1/R2 done carefully: held
#: durations, stepped movement, one longer retry). Not a new
#: mechanism, only R1/R2 done carefully.
RUNG_TIMING = "timing"
#: R4 — clipboard paste, TYPE ONLY, inside the typing ladder
#: (HA-6 rule, unchanged). Never for clicks, holds, or game
#: input: paste cannot press a key.
RUNG_PASTE = "paste"
#: The typing ladder as a whole, for action=type: uia_type_text
#: climbs its own rungs internally (UIA value -> Unicode ->
#: scan-code -> paste, with read-back), so the unified ladder
#: calls it once instead of re-climbing. The rung recorded in
#: memory for type is this mechanism, not an inner rung.
RUNG_TYPING_LADDER = "typing-ladder"
#: M3 (Mac catch-up) — the Mac rung vocabulary. The Mac ladder
#: climbs the same shapes through the Mac engine: R0' is the
#: accessibility tree (AXUIElement patterns — the app is told,
#: not pressed, exactly like UIA), R1' is CGEventPost (the Mac
#: hub — the keycode IS the physical key, so there is no
#: separate scan-code rung to climb). The timing rung is the
#: same idea on both hosts (the mechanism done carefully:
#: held durations, stepped movement, one longer retry).
RUNG_A11Y = "a11y"
RUNG_CGEVENT = "cgevent"

RUNG_DISPLAY = {
    RUNG_UIA: "UIA pattern",
    RUNG_VK: "SendInput virtual-key",
    RUNG_SCANCODE: "SendInput scan-code",
    RUNG_TIMING: "SendInput + timing",
    RUNG_PASTE: "clipboard paste",
    RUNG_TYPING_LADDER: "typing ladder (UIA value / keystrokes / "
                        "scan-code / paste, with read-back)",
    RUNG_A11Y: "AXUIElement pattern",
    RUNG_CGEVENT: "CGEventPost",
}

#: Rungs each action climbs, weakest -> strongest. A rung an
#: action cannot use is absent, not faked: scan-code is a
#: keyboard shape (no scan-code click exists), paste is
#: type-only, and type delegates to the typing ladder.
RUNGS_FOR_ACTION = {
    "type": (RUNG_TYPING_LADDER,),
    "click": (RUNG_UIA, RUNG_VK, RUNG_TIMING),
    "hotkey": (RUNG_VK, RUNG_SCANCODE, RUNG_TIMING),
    "drag": (RUNG_VK, RUNG_TIMING),
    "hold": (RUNG_VK, RUNG_SCANCODE, RUNG_TIMING),
}

#: The Mac ladder's rungs (M3): same actions, the Mac
#: vocabulary. Type still delegates to the typing ladder
#: (uia_type_text climbs its own rungs through the backend);
#: the timing rung is shared (its "SendInput + timing"
#: display is the Windows name for the same careful-delivery
#: idea — on Mac the careful delivery is CGEventPost with
#: held durations and stepped movement).
MAC_RUNGS_FOR_ACTION = {
    "type": (RUNG_TYPING_LADDER,),
    "click": (RUNG_A11Y, RUNG_CGEVENT, RUNG_TIMING),
    "hotkey": (RUNG_CGEVENT, RUNG_TIMING),
    "drag": (RUNG_CGEVENT, RUNG_TIMING),
    "hold": (RUNG_CGEVENT, RUNG_TIMING),
}

ACTIONS = tuple(RUNGS_FOR_ACTION)

#: The timing rung's longer retry (hold): a hold retried once
#: at twice the duration, still capped by MAX_HOLD_S.
_HOLD_RETRY_FACTOR = 2.0
#: The timing rung for clicks: move, pause, then click — the
#: pause is the timing difference from the plain rung.
_CLICK_TIMING_PAUSE_S = 0.15
#: The timing rung for drags: more, slower steps than the
#: default 20 steps at 10 ms.
_DRAG_TIMING_STEPS = 40
_DRAG_TIMING_STEP_MS = 25.0
#: The timing rung for hotkeys: hold the keys this long before
#: releasing (first timing attempt), then retry once longer.
_HOTKEY_TIMING_HOLD_S = 0.15
_HOTKEY_TIMING_RETRY_S = 0.4

#: Screen-diff verdict threshold — the same _DIFF_QUIET the
#: probe suffix uses (0.005 of pixels); imported lazily in
#: _screen_changed so a missing import reads as the same value.
_DIFF_QUIET_FALLBACK = 0.005

#: How much of a rung tool's result text a halt message quotes
#: per attempt (the note, not the whole receipt).
_NOTE_TRUNC = 300


# ---------------------------------------------------------------------------
# Pure core: the silent-drop signature, attempt order, halt.
# ---------------------------------------------------------------------------

def is_silent_drop(delivered: bool, accepted: int, total: int,
                   changed: bool) -> bool:
    """The silent-drop signature (§4.2), defined once and reused:
    the hub accepted every event (SendInput return == count) AND
    the verification channel shows no change. That combination,
    and only that combination, authorises stepping up a rung.
    A hub refusal (accepted < total) is a delivery failure, not
    a silent drop — it stops the ladder, it does not step up."""
    try:
        return (bool(delivered) and int(accepted) == int(total)
                and not bool(changed))
    except (TypeError, ValueError):
        return False


def plan_attempt_order(action: str, params=None, remembered=None,
                       rungs=None):
    """The rungs an attempt climbs, in order.

    No remembered rung: weakest -> strongest. A remembered rung
    starts the climb (the speed win for repeat use), then the
    rungs ABOVE it in strength order, then the rungs BELOW it —
    an app that stopped answering its remembered rung may have
    gotten stricter (try stronger) or may have improved (try
    weaker, e.g. it now exposes UIA). A remembered rung is a
    hint, never a claim: the attempt still verifies, and a
    failed remembered rung clears the record (step down).
    A cross-call hold (duration None) drops the timing rung:
    there is no duration to lengthen. ``rungs`` (M3) overrides
    the vocabulary for this attempt — the Mac ladder passes
    MAC_RUNGS_FOR_ACTION[action]; None keeps the Windows
    vocabulary."""
    base = list(rungs if rungs is not None
                else RUNGS_FOR_ACTION.get(action, ()))
    if action == "hold" and isinstance(params, dict) \
            and params.get("duration_s") is None \
            and RUNG_TIMING in base:
        base.remove(RUNG_TIMING)
    if remembered is None or remembered not in base:
        return base
    i = base.index(remembered)
    return [remembered] + base[i + 1:] + base[:i]


def halt_message(app: str, action: str, attempts, reason_hint=None):
    """The halt (§4.1 step 7): the app, the rungs tried, what
    each one's verification showed, and the best-supported
    reason. A halt is a success of honesty, not a failure to
    hide — the chain stops, the user is told, and no later step
    runs on an assumed state."""
    lines = [
        f"Stopped: no input rung verified an effect on {app} "
        f"for {action}, so nothing is claimed as done.",
    ]
    for attempt in attempts:
        rung = attempt.get("rung", "?")
        display = RUNG_DISPLAY.get(rung, rung)
        delivered = attempt.get("delivered")
        verdict = attempt.get("verdict", "?")
        channel = attempt.get("channel", "none")
        if delivered:
            what = (f"sent, but the {channel} check showed "
                    f"{verdict}")
        else:
            what = "was not sent (delivery failed)"
        note = _truncate_note(attempt.get("note", ""), 200)
        lines.append(f"- {display}: {what} {note}".rstrip())
    if reason_hint:
        lines.append(reason_hint)
    else:
        lines.append(
            "Most likely reason, in order of checkability: the app "
            "reads raw input directly and ignores injected input "
            "(no user-mode rung reaches it — only a driver or "
            "hardware would, and neither is in scope); the app is "
            "elevated while VYUK is not (relaunch VYUK elevated, "
            "or the app non-elevated); or an unknown cause — the "
            "field check, not a guess, decides which.")
    lines.append(
        "What would change the answer: run VYUK elevated, use a "
        "different app, or wait for a driver that will not come — "
        "the ladder stops here instead of guessing.")
    return " ".join(lines)


# ---------------------------------------------------------------------------
# Pre-flight (no input sent yet).
# ---------------------------------------------------------------------------

def preflight(action: str, *, title: str = "",
              competitive: bool = False, anti_cheat: bool = False,
              pid=None, _probes=None):
    """Pre-flight (§4.1 step 1). Returns (refusal, notes):
    refusal is the refusal string when the attempt must not
    start (no input has been sent), else None; notes are
    informational lines for the result (e.g. a skipped check
    and why).

    Checks, in order: failsafe tripped; password field (type
    only); target integrity above VYUK's (UIPI — fail closed
    when the level cannot be read on Windows); anti-cheat wall
    (the caller's asserted classification — this function
    discovers nothing, per gaming_wall's design: a title with
    no asserted flags and no known foreground title skips the
    wall check with a note, it does not guess); recorded focus
    expectation mismatch.

    ``_probes`` injects the seams for tests: a dict with any of
    failsafe (()-> refusal|None), password (()-> refusal|None),
    expectation (()-> refusal|None), foreground
    (()-> {"pid":..,"title":..,"proc":..}), diagnose
    (pid -> diagnose_input_blocked dict), is_windows (()-> bool).
    Production leaves it None and uses the real probes."""
    notes = []
    probes = _probes or {}
    failsafe = probes.get("failsafe")
    if failsafe is None:
        from .control_base import _input_blocked

        failsafe = _input_blocked
    refusal = failsafe()
    if refusal:
        return (refusal, notes)
    if action == "type":
        password = probes.get("password")
        if password is None:
            from .control_input import _password_block

            password = _password_block
        refusal = password()
        if refusal:
            return (refusal, notes)
    is_windows = probes.get("is_windows")
    if is_windows is None:
        is_windows = _is_windows
    if is_windows():
        foreground = probes.get("foreground")
        if foreground is None:
            from .control_gesture import _foreground_identity

            foreground = _foreground_identity
        identity = foreground() or {}
        target_pid = pid if pid is not None else identity.get("pid")
        if target_pid is None:
            return ("Could not determine the target process, so the "
                    "input ladder refuses to send input blind: an "
                    "elevated target would silently drop every rung "
                    "while SendInput reported success.", notes)
        diagnose = probes.get("diagnose")
        if diagnose is None:
            from .control_system import diagnose_input_blocked

            diagnose = diagnose_input_blocked
        verdict = diagnose(target_pid)
        if verdict.get("blocked"):
            return (verdict.get("reason", "Input to this process is "
                                 "blocked."), notes)
    else:
        notes.append("UIPI pre-flight skipped: not Windows.")
    title = (title or "").strip()
    if not title:
        foreground_title = probes.get("foreground_title")
        if foreground_title is None:
            from .control_gesture import _foreground_title

            foreground_title = _foreground_title
        try:
            title = (foreground_title() or "").strip()
        except Exception:  # noqa: BLE001 — title is best-effort
            title = ""
    if title:
        from ..gaming_wall import classify_title, foreground_gate

        record = classify_title(title, competitive=competitive,
                                anti_cheat=anti_cheat)
        allowed, reason = foreground_gate(record)
        if not allowed:
            return (reason, notes)
    else:
        notes.append(
            "Anti-cheat check skipped: no title was supplied and "
            "the foreground title is unknown — the ladder cannot "
            "detect anti-cheat by itself; the caller asserts the "
            "classification.")
    expectation = probes.get("expectation")
    if expectation is None:
        from .control_gesture import _expectation_refusal

        expectation = _expectation_refusal
    refusal = expectation()
    if refusal:
        return (refusal, notes)
    return (None, notes)


# ---------------------------------------------------------------------------
# Per-app rung memory (data, not code).
# ---------------------------------------------------------------------------

def _default_memory_path() -> Path:
    return Path(_DATA_DIR) / "input_rungs.json"


class RungMemory:
    """The rung that last verified, per (app, action).

    A JSON object: {"<app>|<action>": {"rung": str,
    "updated": iso-timestamp, "fails": int}}. Bounded
    (MAX_ENTRIES, oldest-first eviction — a hint cache must
    never grow without bound). Loads tolerate a missing file
    (empty memory); a corrupt file is renamed aside to
    ``<name>.corrupt`` (evidence preserved) and the memory
    starts fresh, with ``corrupt_noted`` set so the caller can
    say so. Saves are atomic (temp file + rename) and never
    raise — a hint cache must never break input.
    """

    MAX_ENTRIES = 200

    def __init__(self, path=None):
        self.path = Path(path) if path is not None \
            else _default_memory_path()
        self.corrupt_noted = False
        self._data = self._load()

    def _load(self) -> dict:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        except OSError:
            return {}
        try:
            data = json.loads(raw)
        except (ValueError, TypeError):
            self._set_aside_corrupt()
            return {}
        if not isinstance(data, dict):
            self._set_aside_corrupt()
            return {}
        return {str(k): v for k, v in data.items()
                if isinstance(v, dict) and isinstance(
                    v.get("rung"), str)}

    def _set_aside_corrupt(self) -> None:
        try:
            self.path.rename(self.path.with_suffix(".json.corrupt"))
        except OSError:
            pass
        self.corrupt_noted = True

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self._data, indent=1,
                                      sort_keys=True),
                           encoding="utf-8")
            tmp.replace(self.path)
        except OSError:
            pass

    @staticmethod
    def _key(app: str, action: str) -> str:
        return "%s|%s" % (str(app or "").strip().lower(),
                          str(action or "").strip().lower())

    def remembered(self, app: str, action: str):
        """The rung that last verified for (app, action), or
        None. A hint, never a claim. A rung counts when it
        belongs to EITHER vocabulary for the action (Windows
        or Mac — M3: the same app key on a Mac remembers the
        Mac rung it verified with, and the memory must not
        discard it for not being a Windows rung)."""
        entry = self._data.get(self._key(app, action))
        if not entry:
            return None
        rung = entry.get("rung")
        return rung if rung in RUNGS_FOR_ACTION.get(action, ()) \
            or rung in MAC_RUNGS_FOR_ACTION.get(action, ()) \
            or rung == RUNG_TYPING_LADDER else None

    def record(self, app: str, action: str, rung, ok: bool) -> None:
        """Record a verified rung (ok=True), or clear the record
        (ok=False — the remembered rung stopped verifying, so
        the next attempt climbs from the bottom again)."""
        key = self._key(app, action)
        if not ok:
            if key in self._data:
                del self._data[key]
                self._save()
            return
        if rung is None:
            return
        import datetime

        self._data[key] = {
            "rung": rung,
            "updated": datetime.datetime.now(
                datetime.timezone.utc).isoformat(),
            "fails": 0,
        }
        while len(self._data) > self.MAX_ENTRIES:
            oldest = min(
                self._data,
                key=lambda k: str(self._data[k].get("updated", "")))
            del self._data[oldest]
        self._save()


# ---------------------------------------------------------------------------
# The ladder itself (pure orchestration over an executor).
# ---------------------------------------------------------------------------

class LadderOutcome:
    """What an attempt returned. ``outcome`` is one of:
    landed (a rung verified an effect), unverified (a rung sent
    the input but no channel could judge it), halted (every rung
    was tried and none verified), delivery_failed (a rung's
    delivery itself failed — the ladder stops, it does not step
    up). ``message`` is the plain-words result the brain speaks
    from; ``attempts`` is the per-rung record."""

    def __init__(self, outcome, rung, attempts, message, app="",
                 action=""):
        self.outcome = outcome
        self.rung = rung
        self.attempts = list(attempts)
        self.message = message
        self.app = app
        self.action = action

    def __str__(self) -> str:
        return self.message


def run_ladder(action: str, params, *, executor, memory=None,
               app: str = "", expect: str = "", rungs=None):
    """Climb the ladder for one input. ``executor`` is an object
    with ``attempt(rung, action, params, expect) -> dict``:
    {"rung", "delivered" (bool), "accepted" (int), "total"
    (int), "verdict" ("met" | "not-met" | "unverifiable"),
    "channel" ("control" | "expectation" | "screen-diff" |
    "none"), "note" (str)}. Pure orchestration — no OS calls,
    no input sent here; the executor sends it. Never raises:
    an executor failure reads as a delivery failure for that
    rung. ``rungs`` (M3) overrides the vocabulary — the Mac
    ladder passes MAC_RUNGS_FOR_ACTION[action]."""
    remembered = None
    if memory is not None:
        try:
            remembered = memory.remembered(app, action)
        except Exception:  # noqa: BLE001 — memory never breaks input
            remembered = None
    order = plan_attempt_order(action, params, remembered, rungs=rungs)
    attempts = []
    for rung in order:
        try:
            rec = executor.attempt(rung, action, params, expect)
        except Exception as exc:  # noqa: BLE001 — executor trouble
            # is a delivery failure for this rung.
            rec = {"rung": rung, "delivered": False, "accepted": 0,
                   "total": 1, "verdict": "not-met",
                   "channel": "none", "note": "executor error: %s"
                                              % exc}
        rec = dict(rec)
        rec.setdefault("rung", rung)
        attempts.append(rec)
        if not rec.get("delivered"):
            # Delivery failure: stop. Stepping up would spend a
            # stronger rung on an input that never left the
            # machine (or left it half-sent).
            return LadderOutcome(
                "delivery_failed", rung, attempts,
                "The %s rung could not deliver the input to %s: "
                "%s (delivery failed — the ladder stops here "
                "instead of stepping up to a stronger rung for an "
                "input that never left the machine)."
                % (RUNG_DISPLAY.get(rung, rung), app or "the app",
                   _truncate_note(rec.get("note", ""))),
                app, action)
        verdict = rec.get("verdict")
        if verdict == "met":
            if memory is not None:
                try:
                    memory.record(app, action, rung, True)
                except Exception:  # noqa: BLE001 — memory never breaks input
                    pass
            landed = (
                "Sent as %s — %s verified the effect"
                % (RUNG_DISPLAY.get(rung, rung),
                   rec.get("channel", "a check")))
            if rung != order[0]:
                landed += (" (the weaker rung(s) were tried first "
                           "and silently dropped — this app needs "
                           "%s)" % RUNG_DISPLAY.get(rung, rung))
            landed += ". " + _truncate_note(rec.get("note", ""))
            return LadderOutcome("landed", rung, attempts, landed,
                                 app, action)
        if verdict == "unverifiable":
            # No channel could judge: the input was sent, nothing
            # can say whether it landed. Stop — re-sending on
            # "cannot tell" would double-press for no reason.
            return LadderOutcome(
                "unverified", rung, attempts,
                "Sent as %s, but whether %s acted on it was not "
                "confirmed — no verification channel was available "
                "(no control read-back, no groundable expectation, "
                "no screen change to compare). Reported as "
                "unverified, never as done. %s"
                % (RUNG_DISPLAY.get(rung, rung), app or "the app",
                   _truncate_note(rec.get("note", ""))),
                app, action)
        # verdict == "not-met": delivered, but the verification
        # channel shows no change. Only the silent-drop signature
        # authorises stepping up.
        changed = rec.get("changed", False)
        if is_silent_drop(rec.get("delivered"), rec.get("accepted", 1),
                          rec.get("total", 1), changed):
            continue
        # Delivered, not-met, but NOT a silent drop: either a
        # partial delivery the executor still called delivered
        # (accepted < total — climbing would send it again), or a
        # partial landing the tool itself reported (a partial
        # type: changed=True). Either way the ladder halts; the
        # attempts' notes say what happened.
        accepted = rec.get("accepted", 1)
        total = rec.get("total", 1)
        hint = None
        try:
            if int(accepted) < int(total):
                hint = ("The %s rung half-delivered the input "
                        "(accepted %s of %s events) without a "
                        "verified effect — climbing would send it "
                        "again, so the ladder stops."
                        % (RUNG_DISPLAY.get(rung, rung),
                           accepted, total))
        except (TypeError, ValueError):
            hint = None
        return LadderOutcome(
            "halted", rung, attempts,
            halt_message(app or "the app", action, attempts, hint),
            app, action)
    # Climbed everything; nothing verified.
    if memory is not None:
        try:
            memory.record(app, action, None, False)
        except Exception:  # noqa: BLE001 — memory never breaks input
            pass
    return LadderOutcome(
        "halted", None, attempts,
        halt_message(app or "the app", action, attempts), app, action)


def _truncate_note(note, limit=_NOTE_TRUNC) -> str:
    text = str(note or "").strip()
    if len(text) <= limit:
        return text
    return text[:limit] + f" ... [truncated, {len(text) - limit} more chars]"


def _full_type_success(result_text) -> bool:
    """True when a typing result is a FULL success ("Typed N
    character(s) into ..."), the tree's own contract
    (_emit_overlay_type). A partial type ("Typed N of M ...")
    is not a full success: the remainder was not typed, so it
    must not read as met."""
    import re

    return bool(re.match(r"^Typed \d+ character\(s\) into ",
                         str(result_text or "")))


def _partial_type(result_text) -> bool:
    """True for the typing ladder's D-04/D-05 partial report
    ("Typed N of M character(s) into ... then stopped")."""
    import re

    return bool(re.match(r"^Typed \d+ of \d+ character\(s\) into ",
                         str(result_text or "")))


# ---------------------------------------------------------------------------
# Production executor: existing tools do the work.
#
# Delivery accounting reads the tools' own success contracts —
# the same prefixes the tree already relies on
# (_with_dispatch_trailer: "Clicked "/"Invoked ";
# _emit_overlay_type: "Typed "). A result not starting with its
# tool's success prefix is a delivery failure, not a silent
# drop: the tool said so itself.
# ---------------------------------------------------------------------------

_DELIVERED_PREFIXES = {
    ("click", RUNG_UIA): ("Clicked ", "Invoked "),
    ("click", RUNG_VK): ("Clicked ", "Double-clicked ",
                         "Right-clicked "),
    ("click", RUNG_TIMING): ("Clicked ", "Double-clicked ",
                             "Right-clicked "),
    ("hotkey", RUNG_VK): ("Pressed hotkey: ",),
    ("hotkey", RUNG_SCANCODE): ("Pressed hotkey: ",),
    ("hotkey", RUNG_TIMING): ("Held ", "Holding "),
    ("drag", RUNG_VK): ("Dragged ",),
    ("drag", RUNG_TIMING): ("Dragged ",),
    ("hold", RUNG_VK): ("Held ", "Holding "),
    ("hold", RUNG_SCANCODE): ("Held ", "Holding "),
    ("hold", RUNG_TIMING): ("Held ", "Holding "),
    # M3 (Mac catch-up): the same success receipts through
    # the Mac engine — uia_click_control's "Clicked 'name'"
    # for the a11y rung, the backend's "Clicked at (x, y)",
    # "Pressed hotkey: ", "Dragged from ...", "Held /
    # Holding " for the CGEventPost rungs. The timing rung's
    # prefixes are shared (its delivery is hold_key through
    # the backend on both hosts).
    ("click", RUNG_A11Y): ("Clicked ", "Invoked "),
    ("click", RUNG_CGEVENT): ("Clicked ", "Double-clicked ",
                              "Right-clicked "),
    ("hotkey", RUNG_CGEVENT): ("Pressed hotkey: ",),
    ("drag", RUNG_CGEVENT): ("Dragged ",),
    ("hold", RUNG_CGEVENT): ("Held ", "Holding "),
}


class ProductionExecutor:
    """The executor run_ladder drives in production. Each
    attempt captures before/after evidence, delivers one rung
    through the existing tools, then verifies through the §4.2
    channels. Never raises: a tool failure reads as
    delivered=False with the tool's own message."""

    def attempt(self, rung, action, params, expect):
        # The hotkey timing rung retries once with a longer hold —
        # but the verify runs BETWEEN the two holds, never after
        # both: sending the input twice because the first "might"
        # have failed is exactly what the ladder forbids.
        if rung == RUNG_TIMING and action == "hotkey":
            return self._attempt_hotkey_timing(params, expect)
        before_snap = self._snapshot()
        before_img = self._screen_image()
        try:
            result_text, delivered = self._deliver(
                rung, action, params)
        except Exception as exc:  # noqa: BLE001 — a tool raising
            # is a delivery failure with the exception as the note.
            result_text, delivered = ("delivery raised: %s" % exc,
                                      False)
        verdict, channel, changed, detail = self._verify(
            action, result_text, before_snap, before_img, expect)
        note = _truncate_note(result_text)
        if detail:
            note = (note + " " + detail) if note else detail
        return {"rung": rung, "delivered": delivered,
                "accepted": 1 if delivered else 0, "total": 1,
                "verdict": verdict, "channel": channel,
                "changed": changed, "note": note}

    def _attempt_hotkey_timing(self, params, expect):
        """The hotkey timing rung, in two phases with a verify
        between: hold briefly, verify; on silent drop, hold
        longer, verify again. The second hold only happens when
        the first verified nothing — never a blind re-send."""
        from .control_input import hold_key

        keys = params.get("keys", "")
        before_snap = self._snapshot()
        before_img = self._screen_image()
        first = hold_key(keys, _HOTKEY_TIMING_HOLD_S)
        delivered = self._delivered("hotkey", RUNG_TIMING, first)
        verdict, channel, changed, detail = self._verify(
            "hotkey", str(first), before_snap, before_img, expect)
        if delivered and verdict == "met":
            return {"rung": RUNG_TIMING, "delivered": True,
                    "accepted": 1, "total": 1, "verdict": verdict,
                    "channel": channel, "changed": changed,
                    "note": _truncate_note(str(first)) + " " + detail}
        if delivered and verdict == "not-met" \
                and is_silent_drop(True, 1, 1, changed):
            # Silent drop on the short hold: one longer retry.
            before_snap = self._snapshot()
            before_img = self._screen_image()
            second = hold_key(keys, _HOTKEY_TIMING_RETRY_S)
            delivered = self._delivered("hotkey", RUNG_TIMING, second)
            verdict, channel, changed, detail = self._verify(
                "hotkey", str(second), before_snap, before_img,
                expect)
            return {"rung": RUNG_TIMING, "delivered": delivered,
                    "accepted": 1 if delivered else 0, "total": 1,
                    "verdict": verdict, "channel": channel,
                    "changed": changed,
                    "note": ("Short hold (%ss) silently dropped; "
                             "retried once longer (%ss). "
                             % (_HOTKEY_TIMING_HOLD_S,
                                _HOTKEY_TIMING_RETRY_S))
                            + _truncate_note(str(second)) + " "
                            + detail}
        return {"rung": RUNG_TIMING, "delivered": delivered,
                "accepted": 1 if delivered else 0, "total": 1,
                "verdict": verdict, "channel": channel,
                "changed": changed,
                "note": _truncate_note(str(first)) + " " + detail}

    # -- evidence capture (best-effort, None when unavailable) --

    @staticmethod
    def _snapshot():
        try:
            from .uia_discover import _safe_snapshot

            return _safe_snapshot()
        except Exception:  # noqa: BLE001 — evidence is best-effort
            return None

    @staticmethod
    def _screen_image():
        try:
            from .uia_probe import _screen_image

            return _screen_image()
        except Exception:  # noqa: BLE001 — evidence is best-effort
            return None

    # -- delivery: one rung, through the existing tools --

    def _deliver(self, rung, action, params):
        if action == "type":
            return self._deliver_type(params)
        if action == "click":
            return self._deliver_click(rung, params)
        if action == "hotkey":
            return self._deliver_hotkey(rung, params)
        if action == "drag":
            return self._deliver_drag(rung, params)
        if action == "hold":
            return self._deliver_hold(rung, params)
        return (f"Unknown ladder action '{action}'.", False)

    def _delivered(self, action, rung, result_text) -> bool:
        prefixes = _DELIVERED_PREFIXES.get((action, rung), ())
        text = str(result_text or "")
        if not text.startswith(prefixes):
            return False
        # H23a: a click the tool reports as undeliverable to an
        # elevated window is a delivery failure, not a dispatch.
        if "could not be delivered" in text:
            return False
        return True

    def _deliver_type(self, params):
        from .control_input import type_text
        from .uia_type import uia_type_text

        text = params.get("text", "")
        control = (params.get("control") or "").strip()
        target = params.get("target", "")
        if control:
            result = uia_type_text(control, text,
                                   window_title=target)
        else:
            result = type_text(text)
        # The typing ladder's own read-back is the verification
        # for type (channel "control" in _verify): a result
        # starting "Typed " is its rung-5 verdict, not a
        # delivery claim. Delivery here means the tool ran its
        # ladder at all — a refusal ("Could not ...", "No
        # control ...") is the delivery failure.
        delivered = not str(result or "").startswith(
            ("Could not ", "No control", "No ", "Nothing",
             "Refused", "Unavailable", "Failed"))
        return (str(result), delivered)

    def _deliver_click(self, rung, params):
        from .control_input import mouse_control
        from .uia_click import uia_click_control

        target = params.get("target", "")
        control = (params.get("control") or "").strip()
        x = params.get("x")
        y = params.get("y")
        if rung == RUNG_UIA:
            if not control:
                return ("No control name given for the UIA click "
                        "rung.", False)
            result = uia_click_control(control, window_title=target)
            return (str(result),
                    self._delivered("click", rung, result))
        if x is None or y is None:
            return ("Click needs x and y coordinates (or a control "
                    "name for the UIA rung).", False)
        if rung == RUNG_TIMING:
            # Timing rung: move first, pause, then click — the
            # pause is what the plain rung lacks.
            mouse_control("move", x=int(x), y=int(y))
            time.sleep(_CLICK_TIMING_PAUSE_S)
        result = mouse_control("click", x=int(x), y=int(y))
        return (str(result), self._delivered("click", rung, result))

    def _deliver_hotkey(self, rung, params):
        from .control_input import press_hotkey

        keys = params.get("keys", "")
        if rung == RUNG_SCANCODE:
            result = press_hotkey(keys, mode="scancode")
            return (str(result),
                    self._delivered("hotkey", rung, result))
        # The timing rung is _attempt_hotkey_timing (verify runs
        # between its two holds); it never reaches _deliver.
        result = press_hotkey(keys)
        return (str(result), self._delivered("hotkey", rung, result))

    def _deliver_drag(self, rung, params):
        from .control_plus_files import drag_mouse

        x1, y1 = params.get("x1"), params.get("y1")
        x2, y2 = params.get("x2"), params.get("y2")
        if None in (x1, y1, x2, y2):
            return ("Drag needs x1, y1, x2, y2 coordinates.", False)
        if rung == RUNG_TIMING:
            result = drag_mouse(int(x1), int(y1), int(x2), int(y2),
                                steps=_DRAG_TIMING_STEPS,
                                step_ms=_DRAG_TIMING_STEP_MS)
        else:
            result = drag_mouse(int(x1), int(y1), int(x2), int(y2))
        return (str(result), self._delivered("drag", rung, result))

    def _deliver_hold(self, rung, params):
        from .control_input import hold_key

        keys = params.get("keys", "")
        duration = params.get("duration_s")
        if rung == RUNG_SCANCODE:
            result = hold_key(keys, duration, mode="scancode")
        elif rung == RUNG_TIMING:
            # Timing rung: the longer retry, capped by hold_key.
            longer = None
            if duration is not None:
                from .control_input import MAX_HOLD_S

                longer = min(float(duration) * _HOLD_RETRY_FACTOR,
                             MAX_HOLD_S)
            result = hold_key(keys, longer, mode="scancode")
        else:
            result = hold_key(keys, duration)
        return (str(result), self._delivered("hold", rung, result))

    # -- verification (§4.2 channels, in order) --

    def _verify(self, action, result_text, before_snap, before_img,
                expect):
        """Returns (verdict, channel, changed, detail)."""
        expect = (expect or "").strip()
        if expect:
            verdict, channel, changed, detail = \
                self._verify_expectation(expect, before_snap)
            if verdict in ("met", "not-met"):
                return (verdict, channel, changed, detail)
            # "unverifiable" expectation: fall through to the
            # next channel instead of guessing — but remember it.
            expect_detail = detail
        else:
            expect_detail = ""
        if action == "type" and _partial_type(result_text):
            # A partial type is a known partial landing, not a
            # silent drop and not "cannot tell": some characters
            # landed, the remainder did not. changed=True so the
            # silent-drop signature does not authorise a re-send
            # of the whole text (the typing ladder's D-05 already
            # owns remainder-only retries internally).
            return ("not-met", "control", True,
                    "Partial type — the remainder was not typed.")
        if action == "type" and _full_type_success(result_text):
            # Channel 1: the typing ladder's own rung-5 read-back
            # already re-read the field and matched it. A partial
            # type ("Typed N of M ...") is NOT a full success —
            # _full_type_success excludes it — so it falls through
            # to the screen-diff channel below instead of being
            # claimed as met.
            detail = "Verified by the field's read-back."
            if expect_detail:
                detail += " " + expect_detail
            return ("met", "control", True, detail)
        if before_img is not None:
            after_img = self._screen_image()
            fraction = self._screen_fraction(before_img, after_img)
            if fraction is not None:
                changed = fraction >= self._diff_quiet()
                if changed:
                    return ("met", "screen-diff", True,
                            "The screen changed after the input "
                            "(about %d%% of pixels differ) — a "
                            "picture change only, not proof the "
                            "right thing happened."
                            % round(fraction * 100))
                return ("not-met", "screen-diff", False,
                        "The screen did not change after the input.")
        return ("unverifiable", "none", False,
                "No verification channel was available for this "
                "input (no control read-back, no groundable "
                "expectation, no screen image to compare)."
                + ((" " + expect_detail) if expect_detail else ""))

    def _verify_expectation(self, expect, before_snap):
        """Channel 2: wait for the effect, then judge it. Mirrors
        uia_click_control's expect threading exactly."""
        try:
            from .uia_probe import wait_for_effect
            from .uia_verify import verify_expectation

            wait_for_effect(str(expect))
            verdict, reason = verify_expectation(
                str(expect), before_snap, self._snapshot())
        except Exception as exc:  # noqa: BLE001 — a broken verify
            # channel reads as unverifiable, never as a verdict.
            return ("unverifiable", "expectation", False,
                    "The expectation check could not run: %s" % exc)
        if verdict == "met":
            return ("met", "expectation", True,
                    f"Expectation '{expect}': met — {reason}")
        if verdict == "not-met":
            return ("not-met", "expectation", False,
                    f"Expectation '{expect}': not-met — {reason}")
        return ("unverifiable", "expectation", False,
                f"Expectation '{expect}': unverifiable — {reason}")

    @staticmethod
    def _screen_fraction(before, after):
        try:
            from .uia_probe import screen_change_fraction

            return screen_change_fraction(before, after)
        except Exception:  # noqa: BLE001 — best-effort channel
            return None

    @staticmethod
    def _diff_quiet() -> float:
        try:
            from ..skills_window_control import _DIFF_QUIET

            return float(_DIFF_QUIET)
        except Exception:  # noqa: BLE001 — same fallback as uia_probe
            return _DIFF_QUIET_FALLBACK


# ---------------------------------------------------------------------------
# The Mac executor (M3, Mac catch-up): the same ladder, the Mac
# rungs. The delivery tools are the SAME routed tools the
# Windows executor calls (uia_click_control, mouse_control,
# press_hotkey, drag_mouse, hold_key, uia_type_text /
# type_text) — on darwin each routes through the serving
# backend, so the executor only translates the rung names:
# a11y -> the UIA delivery shape (the app is told, via the
# AXUIElement tree), cgevent -> the vk delivery shape (the
# app is pressed, via CGEventPost). The timing rung is
# inherited unchanged (its hold_key calls route, and its
# "Held "/"Holding " prefixes are shared). Verification is
# inherited too: the expectation channel reads the AX tree
# through the same snapshot seam, and the screen-diff channel
# reads the platform capture loop. A scan-code rung never
# appears in the Mac vocabulary — there is no scan-code rung
# on macOS to translate it to.
# ---------------------------------------------------------------------------

class MacExecutor(ProductionExecutor):
    """The executor run_ladder drives on macOS."""

    def _deliver(self, rung, action, params):
        if rung == RUNG_A11Y:
            return super()._deliver(RUNG_UIA, action, params)
        if rung == RUNG_CGEVENT:
            return super()._deliver(RUNG_VK, action, params)
        return super()._deliver(rung, action, params)


def _darwin_backend():
    """The serving platform backend when it is the macOS one
    (a real Mac, or VYUK_PLATFORM=darwin under test), else
    None. Never raises."""
    try:
        from ..platform import get_backend as _get_backend

        backend = _get_backend()
    except Exception:  # noqa: BLE001 — no backend here
        return None
    if backend is None or getattr(backend, "name", "") != "darwin":
        return None
    return backend


# ---------------------------------------------------------------------------
# The thin registry tool.
# ---------------------------------------------------------------------------

def input_attempt(action: str = "", target: str = "", control: str = "",
                  text: str = "", keys: str = "", x=None, y=None,
                  x1=None, y1=None, x2=None, y2=None,
                  duration_s=None, expect: str = "", title: str = "",
                  competitive: bool = False,
                  anti_cheat: bool = False) -> str:
    """Send one input through the unified ladder: pre-flight,
    then the rungs weakest -> strongest, verifying after each,
    stepping up only on the silent-drop signature, halting with
    the reason when no rung verifies an effect.

    action: type | click | hotkey | drag | hold. target: window
    title substring (focuses the attempt's identity). control:
    UIA control name for the uia rung (click/type). text: text
    for type. keys: '+'-separated keys for hotkey/hold.
    x/y: click point. x1/y1/x2/y2: drag endpoints. duration_s:
    hold seconds (omit for hold-until-release_key). expect: the
    effect to verify ("a dialog titled Save As appears").
    title/competitive/anti_cheat: the anti-cheat wall's asserted
    classification for the target — a competitive or anti-cheat
    title refuses before any input is sent.

    Windows-only: the rungs are UIA patterns and SendInput
    shapes, so a non-Windows host refuses outright instead of
    pretending the rungs apply. M3 (Mac catch-up): on darwin
    the ladder runs with the Mac vocabulary instead —
    AXUIElement patterns and CGEventPost, through the serving
    backend (MacExecutor + MAC_RUNGS_FOR_ACTION). A Linux
    host with no darwin backend still gets the refusal below.
    """
    action = str(action or "").strip().lower()
    if action not in RUNGS_FOR_ACTION:
        return ("Unknown ladder action '%s'. Use one of: %s."
                % (action, ", ".join(ACTIONS)))
    params = {"target": target or "", "control": control or "",
              "text": text or "", "keys": keys or "", "x": x,
              "y": y, "x1": x1, "y1": y1, "x2": x2, "y2": y2,
              "duration_s": duration_s}
    missing = _missing_params(action, params)
    if missing:
        return missing
    if _is_windows():
        executor = ProductionExecutor()
        rungs = None
    elif _darwin_backend() is not None:
        executor = MacExecutor()
        rungs = MAC_RUNGS_FOR_ACTION.get(action, ())
    else:
        return ("The input ladder is Windows-only (UIA patterns "
                "and SendInput rungs) — this system is not "
                "Windows, so no rung applies. On a Mac, the Mac "
                "backend's own input path applies instead.")
    # The app identity for messages and rung memory: the
    # foreground process name, else the title, else the target.
    app = _app_identity(target, title)
    refusal, notes = preflight(
        action, title=title or app, competitive=bool(competitive),
        anti_cheat=bool(anti_cheat))
    if refusal:
        return refusal
    memory = RungMemory()
    outcome = run_ladder(action, params, executor=executor,
                         memory=memory, app=app, expect=expect or "",
                         rungs=rungs)
    message = str(outcome)
    if notes:
        message += " (" + "; ".join(notes) + ")"
    if memory.corrupt_noted:
        message += (" (The per-app rung memory file was corrupt, so "
                    "it was set aside and started fresh.)")
    from .. import tool_outcome as _outcome

    if outcome.outcome == "landed":
        return _outcome.verified(
            message, "rung %s verified by %s"
                     % (outcome.rung,
                        outcome.attempts[-1].get("channel", "?")))
    if outcome.outcome == "unverified":
        return _outcome.unverified(
            message, "no verification channel was available")
    if outcome.outcome in ("halted", "delivery_failed"):
        return _outcome.failed(message, outcome.outcome)
    return message


def _missing_params(action: str, params: dict):
    """Per-action required parameters, refused before any input
    is sent (and before the platform check — a missing argument
    is a caller error on any host)."""
    if action == "type" and not str(params.get("text") or ""):
        return "input_attempt needs text to type."
    if action == "click":
        if (params.get("x") is None or params.get("y") is None) \
                and not str(params.get("control") or "").strip():
            return ("input_attempt click needs x and y coordinates, "
                    "or a control name for the UIA rung.")
    if action == "hotkey" and not str(params.get("keys") or "").strip():
        return "input_attempt hotkey needs keys (e.g. 'ctrl+c')."
    if action == "drag" and None in (params.get("x1"),
                                     params.get("y1"),
                                     params.get("x2"),
                                     params.get("y2")):
        return "input_attempt drag needs x1, y1, x2 and y2."
    if action == "hold":
        if not str(params.get("keys") or "").strip():
            return "input_attempt hold needs keys (e.g. 'w')."
        duration = params.get("duration_s")
        if duration is not None:
            try:
                duration = float(duration)
            except (TypeError, ValueError):
                return ("Hold duration must be a number of seconds "
                        f"(got {duration!r}).")
            from .control_input import MAX_HOLD_S, MIN_HOLD_S

            if duration < MIN_HOLD_S or duration > MAX_HOLD_S:
                return (f"Hold duration must be between {MIN_HOLD_S} "
                        f"and {MAX_HOLD_S} seconds (got {duration}).")
    return None


def _app_identity(target: str, title: str) -> str:
    """Best-effort app display name for messages and the rung
    memory key: foreground process, else the title, else the
    target substring, else the focused app."""
    try:
        from .control_gesture import _foreground_identity

        identity = _foreground_identity() or {}
        proc = identity.get("proc")
        if proc:
            return str(proc)
        if identity.get("title"):
            return str(identity["title"])
    except Exception:  # noqa: BLE001 — identity is best-effort
        pass
    return (title or "").strip() or (target or "").strip() \
        or "the focused app"
