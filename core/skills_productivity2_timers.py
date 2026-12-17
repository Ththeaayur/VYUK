from .config import DATA_DIR
import datetime
import json
import math
import os
import tempfile
import threading
from pathlib import Path  # INTENTIONAL: _stopwatch_path's -> Path annotation
from .scheduler import scheduler
# INTENTIONAL: cross-part names imported from the helpers module
# (bare-name rule, §2 P3) — these resolve in the defining
# module's globals, not the facade's.
from .skills_productivity2_helpers import (
    _fmt_clock,
    _fmt_duration,
    _now,
)


# ---------------------------------------------------------------------------
# POMODORO — focus rounds on the scheduler's reminder list
# ---------------------------------------------------------------------------

_POMODORO_PREFIX = "Pomodoro"


def pomodoro(minutes: float = 25, break_minutes: float = 5,
             cycles: int = 1, action: str = "start") -> str:
    """Start a Pomodoro (scheduler reminders), or report what's running."""
    action = str(action or "start").strip().lower()
    if action == "status":
        try:
            active = [r for r in scheduler.get_all_reminders()
                      if str(r.get("label", "")).startswith(_POMODORO_PREFIX)
                      and not r.get("fired")]
        except Exception as e:  # noqa: BLE001
            return f"Couldn't read the Pomodoro schedule: {e}"
        if not active:
            return ("No Pomodoro is running — no Pomodoro reminders "
                    "are on the schedule. Start one with "
                    "pomodoro(minutes=25).")
        lines = [f"{len(active)} Pomodoro reminder(s) still to come:"]
        for record in active:
            lines.append(f"• {record['label']} at {record['fire_at']} "
                         f"— {record['message']}")
        lines.append("Reminders are saved — they survive a restart.")
        return "\n".join(lines)
    if action != "start":
        return (f"Unknown pomodoro action '{action}' — use 'start' "
                "or 'status'.")
    if isinstance(minutes, bool) or isinstance(break_minutes, bool):
        return "minutes and break_minutes must be numbers."
    try:
        focus = float(minutes)
        rest = float(break_minutes)
    except (TypeError, ValueError):
        return "minutes and break_minutes must be numbers."
    if isinstance(cycles, bool):
        return f"cycles must be a whole number (got {cycles!r})."
    try:
        rounds = int(cycles)
        if float(cycles) != rounds:
            return f"cycles must be a whole number (got {cycles!r})."
    except (TypeError, ValueError):
        return f"cycles must be a whole number (got {cycles!r})."
    try:
        active = [r for r in scheduler.get_all_reminders()
                  if str(r.get("label", "")).startswith(_POMODORO_PREFIX)
                  and not r.get("fired")]
    except Exception:
        active = []
    if active:
        return ("A Pomodoro is already running "
                f"({len(active)} reminder(s) still to come) — "
                "starting another would interleave two runs. "
                "Ask for its status, or cancel its reminders "
                "by name first.")
    if not 1 <= focus <= 240:
        return (f"A focus round should run 1 to 240 minutes "
                f"(got {focus:g}).")
    if not 0 <= rest <= 120:
        return (f"A break should run 0 to 120 minutes (got {rest:g}).")
    if not 1 <= rounds <= 12:
        return f"cycles must be between 1 and 12 (got {rounds})."
    now = datetime.datetime.now()
    cursor = now
    scheduled = []
    try:
        for cycle in range(1, rounds + 1):
            cursor += datetime.timedelta(minutes=focus)
            if cycle < rounds:
                focus_message = ("Pomodoro done — take a break. "
                                 f"Round {cycle} of {rounds} finished.")
            else:
                focus_message = (f"Pomodoro finished — all {rounds} "
                                 "round(s) done. Good work; take a "
                                 "proper rest.")
            label = scheduler.add_reminder(
                label=f"{_POMODORO_PREFIX} focus {cycle}",
                fire_at=cursor, message=focus_message, repeat=False)
            scheduled.append((label, cursor, focus_message))
            if cycle < rounds and rest > 0:
                cursor += datetime.timedelta(minutes=rest)
                break_message = (f"Break over — back to focus. "
                                 f"Round {cycle + 1} of {rounds} starts now.")
                label = scheduler.add_reminder(
                    label=f"{_POMODORO_PREFIX} break {cycle}",
                    fire_at=cursor, message=break_message, repeat=False)
                scheduled.append((label, cursor, break_message))
    except Exception as e:  # noqa: BLE001
        # D-10: roll the partial chain back — a Pomodoro that
        # reports failure must not leave half its reminders
        # scheduled.
        cancelled = 0
        for label, _fire, _message in scheduled:
            try:
                if scheduler.cancel_reminder(label):
                    cancelled += 1
            except Exception:  # noqa: BLE001
                pass
        return (f"The Pomodoro couldn't be scheduled: {e} — the "
                f"{cancelled} reminder(s) already scheduled were "
                "cancelled, so no partial Pomodoro is running.")
    first_end = now + datetime.timedelta(minutes=focus)
    last_end = scheduled[-1][1]
    lines = [
        f"Pomodoro started: {rounds} round(s) of {focus:g} minutes"
        + (f" with {rest:g}-minute breaks between them."
           if rounds > 1 and rest > 0 else ".")
        + f" Round 1 ends at {_fmt_clock(first_end)}"
        + (f"; the whole run finishes at {_fmt_clock(last_end)}."
           if rounds > 1 else ".")
    ]
    lines.append("I'll announce each change of pace as it fires. "
                 "One honesty note: these reminders are saved, so "
                 "they survive a restart.")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# STOPWATCH — start / lap / stop / status / reset, timestamp maths
# ---------------------------------------------------------------------------

_STOPWATCH_FILE = "stopwatch_state.json"
_STOPWATCH_ACTIONS = ("start", "lap", "stop", "status", "reset")
_STOPWATCH_LOCK = threading.Lock()
_STOPWATCH_MAX_LAPS = 1000


def _stopwatch_path() -> Path:
    return DATA_DIR / _STOPWATCH_FILE


def _valid_stopwatch(state) -> dict | None:
    if not isinstance(state, dict):
        return None
    banked = state.get("banked")
    if isinstance(banked, bool) or not isinstance(banked, (int, float)) \
            or not math.isfinite(banked) or banked < 0:
        return None
    running = state.get("running")
    if not isinstance(running, bool):
        return None
    started_at = state.get("started_at")
    if running:
        if isinstance(started_at, bool) \
                or not isinstance(started_at, (int, float)) \
                or not math.isfinite(started_at):
            return None
    elif started_at is not None:
        return None
    laps = state.get("laps")
    if not isinstance(laps, list) or len(laps) > _STOPWATCH_MAX_LAPS:
        return None
    clean_laps = []
    for index, lap in enumerate(laps, start=1):
        if not isinstance(lap, dict):
            return None
        total = lap.get("total")
        split = lap.get("split")
        if isinstance(total, bool) or isinstance(split, bool) \
                or not isinstance(total, (int, float)) \
                or not isinstance(split, (int, float)) \
                or not math.isfinite(total) \
                or not math.isfinite(split) \
                or total < 0 or split < 0:
            return None
        clean_laps.append({"n": index, "total": float(total),
                           "split": float(split)})
    return {"running": running,
            "started_at": float(started_at) if running else None,
            "banked": float(banked), "laps": clean_laps}


def _load_stopwatch() -> dict | None:
    state, _damaged = _load_stopwatch_state()
    return state


def _load_stopwatch_state() -> tuple[dict | None, bool]:
    """(state, damaged): damaged means a state file exists but
    does not validate — never reported as no stopwatch."""
    try:
        raw = _stopwatch_path().read_text(encoding="utf-8")
    except FileNotFoundError:
        return None, False
    except OSError:
        return None, True
    try:
        state = json.loads(raw)
    except ValueError:
        return None, True
    clean = _valid_stopwatch(state)
    return clean, clean is None


def _save_stopwatch(state: dict) -> str | None:
    """Persist the state atomically (unique temp file + replace);
    an error string on failure, else None. A torn write used to
    silently reset the stopwatch (D-09)."""
    path = _stopwatch_path()
    tmp_path = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            dir=str(path.parent), prefix=path.name + ".",
            suffix=".tmp")
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(json.dumps(state))
            os.replace(tmp_path, path)
        except OSError:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        return None
    except OSError as e:
        return f"Couldn't save the stopwatch state: {e}"


def _elapsed(state: dict, at: float | None = None) -> float:
    """Total elapsed seconds: banked segments + the running segment."""
    total = float(state.get("banked", 0.0))
    if state.get("running") and state.get("started_at") is not None:
        segment = (at if at is not None else _now()) \
            - float(state["started_at"])
        total += max(0.0, segment)
    return total


def stopwatch(action: str) -> str:
    """A stopwatch with laps; state survives in the app data dir."""
    with _STOPWATCH_LOCK:
        return _stopwatch_locked(action)


def _stopwatch_locked(action: str) -> str:
    action = str(action or "").strip().lower()
    if action not in _STOPWATCH_ACTIONS:
        return (f"Unknown stopwatch action '{action}' — use one of: "
                + ", ".join(_STOPWATCH_ACTIONS) + ".")
    state, damaged = _load_stopwatch_state()
    if damaged and action != "reset":
        return ("The saved stopwatch state is damaged, so I "
                "can't read its time or laps honestly. Reset "
                "clears it and starts clean.")
    if action == "reset":
        try:
            _stopwatch_path().unlink(missing_ok=True)
        except OSError as e:
            return f"Couldn't clear the stopwatch: {e}"
        return ("Stopwatch cleared — no time banked, no laps kept. "
                "Start a new one whenever you're ready.")
    if action == "start":
        if state and state.get("running"):
            return (f"The stopwatch is already running — it's at "
                    f"{_fmt_duration(_elapsed(state))}. Stop or reset "
                    "it before starting again.")
        if state and (float(state.get("banked", 0.0)) > 0
                      or state.get("laps")):
            # Resume: keep the banked time and the laps.
            state["running"] = True
            state["started_at"] = _now()
            err = _save_stopwatch(state)
            if err:
                return err
            return (f"Stopwatch resumed from "
                    f"{_fmt_duration(float(state['banked']))} — "
                    "the earlier laps are still on record.")
        fresh = {"running": True, "started_at": _now(),
                 "banked": 0.0, "laps": []}
        err = _save_stopwatch(fresh)
        if err:
            return err
        return "Stopwatch started. Say 'lap' at each split and 'stop' when you're done."
    if state is None:
        return ("No stopwatch exists yet — start one with "
                "stopwatch('start').")
    if action == "status":
        elapsed = _elapsed(state)
        laps = state.get("laps") or []
        if state.get("running"):
            line = f"Stopwatch is running: {_fmt_duration(elapsed)} so far"
        else:
            line = f"Stopwatch is stopped at {_fmt_duration(elapsed)}"
        if laps:
            line += f", with {len(laps)} lap(s) recorded (latest: lap " \
                    f"{laps[-1]['n']} was {_fmt_duration(laps[-1]['split'])})."
            if len(laps) > 1:
                shown = laps[-20:]
                splits = ", ".join(
                    f"lap {lap['n']} was {_fmt_duration(lap['split'])}"
                    for lap in shown)
                if len(laps) > len(shown):
                    line += (f" Latest splits: {splits} "
                             f"(and {len(laps) - len(shown)} earlier).")
                else:
                    line += f" Splits: {splits}."
        else:
            line += ", no laps yet."
        if state.get("running") and float(state["started_at"]) > _now():
            line += (" Note: its start stamp is in the future "
                     "(clock moved back), so the running segment "
                     "counts from now.")
        return line
    if action == "lap":
        if not state.get("running"):
            return ("The stopwatch isn't running — a lap needs it "
                    "going. Start it first.")
        laps = state.get("laps") or []
        if len(laps) >= _STOPWATCH_MAX_LAPS:
            return (f"The stopwatch already holds "
                    f"{_STOPWATCH_MAX_LAPS} laps — stop or reset "
                    "it before recording more.")
        now = _now()
        elapsed = _elapsed(state, at=now)
        previous_total = laps[-1]["total"] if laps else 0.0
        lap = {"n": len(laps) + 1, "total": elapsed,
               "split": elapsed - previous_total}
        laps.append(lap)
        state["laps"] = laps
        err = _save_stopwatch(state)
        if err:
            return err
        return (f"Lap {lap['n']}: {_fmt_duration(lap['split'])} "
                f"(total {_fmt_duration(elapsed)}).")
    # action == "stop"
    if not state.get("running"):
        return (f"The stopwatch is already stopped at "
                f"{_fmt_duration(_elapsed(state))}. Reset it to clear, "
                "or start to resume.")
    state["banked"] = _elapsed(state)
    state["running"] = False
    state["started_at"] = None
    err = _save_stopwatch(state)
    if err:
        return err
    laps = state.get("laps") or []
    line = f"Stopwatch stopped: {_fmt_duration(float(state['banked']))}."
    if laps:
        shown = laps[-20:]
        splits = ", ".join(
            f"lap {lap['n']} was {_fmt_duration(lap['split'])}"
            for lap in shown)
        if len(laps) > len(shown):
            line += (f" Latest splits: {splits} "
                     f"(and {len(laps) - len(shown)} earlier).")
        else:
            line += f" Splits: {splits}."
    return line


# ---------------------------------------------------------------------------
# COUNTDOWN — one reminder, minutes from now
# ---------------------------------------------------------------------------


def countdown(minutes: float, label: str = "") -> str:
    """Set a countdown that announces itself when it finishes."""
    if isinstance(minutes, bool):
        return f"minutes must be a number (got {minutes!r})."
    try:
        mins = float(minutes)
    except (TypeError, ValueError):
        return f"minutes must be a number (got {minutes!r})."
    if not math.isfinite(mins) or mins <= 0 or mins > 1440:
        return ("A countdown runs from just above 0 up to 1440 "
                f"minutes (24 hours) — got {minutes!r}.")
    label = " ".join(str(label or "").split())[:120]
    fire_at = datetime.datetime.now() + datetime.timedelta(minutes=mins)
    name = f"Countdown: {label}" if label else "Countdown"
    message = (f"Countdown finished — {label}." if label
               else "Countdown finished.")
    try:
        stored_label = scheduler.add_reminder(
            label=name, fire_at=fire_at, message=message, repeat=False)
    except Exception as e:  # noqa: BLE001
        return f"The countdown couldn't be set: {e}"
    return (f"Countdown set for {_fmt_duration(mins * 60)}"
            + (f" ('{label}')" if label else "")
            + f" — it finishes at {_fmt_clock(fire_at)} and I'll "
            f"announce it then (reminder '{stored_label}'). It's "
            "saved, so it survives a restart.")
