"""
Routine scheduler for VYUK (Presence pack, v2.1): fires scheduled
routines from core/brain/planner.py at their times.

A daemon thread ticks every 20 seconds. On each tick it re-reads
data/routines.json (via planner.get_routines(), so edits and new
routines are picked up live), and for every routine carrying a
"schedule" it asks planner.next_run() for the pending slot: if that
slot is at/before now, the routine fires — exactly once per slot.
Firing history lives in data/routine_state.json
({routine name: last_run ISO timestamp}), written atomically
(temp file + os.replace) BEFORE the callback runs, so a crash or a
restart can never re-fire a slot that already fired.

What "firing" does is the caller's business: the constructor takes
an on_fire(routine_dict) callback. The GUI wires it to "if a brain
session is connected, ask the brain to run it (so the user hears it
happen); otherwise run planner.run_routine() headlessly". Either
way the trust layer is untouched — scheduled routines run through
the same tools.execute() path and can never inject confirm=True.

All time logic delegates to planner.next_run(); this module only
adds the state file and the thread. `now_fn` is injectable so tests
can drive tick() deterministically without sleeping.

Standard library only; imports cleanly on any OS.
"""

import datetime
import json
import os
from pathlib import Path
import tempfile
import threading

from . import planner  # Phase 3 B2-remainder: planner now in core/brain/; B1b interim closed

try:
    from ..config import DATA_DIR as _CONFIG_DATA_DIR
except Exception:  # noqa: BLE001 — bare script / alternate package name
    try:
        from core.config import DATA_DIR as _CONFIG_DATA_DIR
    except Exception:  # noqa: BLE001 — bare script / alternate package name
        _CONFIG_DATA_DIR = None

def _initial_data_dir():
    if _CONFIG_DATA_DIR is None:
        return Path(__file__).resolve().parent.parent.parent / "data"
    try:
        from ..profiles import effective_data_dir

        return Path(effective_data_dir(_CONFIG_DATA_DIR))
    except Exception:
        return Path(_CONFIG_DATA_DIR)


_DATA_DIR = _initial_data_dir()  # Mac Phase 1: follows core.config.DATA_DIR; fallback is the tree-relative data/
_STATE_PATH = _DATA_DIR / "routine_state.json"
_STATE_LOCK = threading.RLock()

TICK_SECONDS = 20


class RoutineStateError(RuntimeError):
    """Routine firing state cannot be trusted or persisted."""


def _load_state() -> dict:
    """{name: last_run_iso}; a missing file is empty, corruption is an error."""
    try:
        raw = _STATE_PATH.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeError) as exc:
        raise RoutineStateError(
            f"could not read routine state {_STATE_PATH}: {exc}") from exc
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RoutineStateError(
            f"routine state {_STATE_PATH} is corrupt JSON") from exc
    if not isinstance(data, dict):
        raise RoutineStateError(
            f"routine state {_STATE_PATH} is not a JSON object")
    return data


def _save_state(state: dict) -> None:
    """Write state atomically; failures must prevent a routine from firing."""
    _STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=_STATE_PATH.name + ".", dir=str(_STATE_PATH.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(state, handle, indent=2, ensure_ascii=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, _STATE_PATH)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _parse_iso(value) -> datetime.datetime | None:
    if not value:
        return None
    try:
        return datetime.datetime.fromisoformat(str(value))
    except ValueError:
        return None


def _state_key(name) -> str:
    return str(name or "").strip().lower()


def forget_routine_state(name) -> bool:
    """Drop a routine's firing history (called when it is deleted,
    so a later routine recreated under the same name is not
    suppressed by its predecessor's last run). Never raises."""
    key = _state_key(name)
    if not key:
        return False
    try:
        with _STATE_LOCK:
            state = _load_state()
            removed = [k for k in state if _state_key(k) == key]
            if not removed:
                return False
            for k in removed:
                del state[k]
            _save_state(state)
            return True
    except Exception:  # noqa: BLE001 — deletion must not break on state
        return False


def _quarantine_state() -> Path | None:
    """Move a corrupt routine-state file aside, keeping its bytes.

    Same shape as planner_storage._quarantine_file:
    `<name>.corrupt-<YYYYMMDD-HHMMSS>` next to the file (counter
    suffix on a same-second repeat). Returns the quarantine path,
    or None (never raising) when the rename itself fails — the
    caller must then refuse to fire, not overwrite the file.
    """
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    target = _STATE_PATH.with_name(f"{_STATE_PATH.name}.corrupt-{stamp}")
    n = 2
    while target.exists():
        target = _STATE_PATH.with_name(
            f"{_STATE_PATH.name}.corrupt-{stamp}-{n}")
        n += 1
    try:
        os.replace(_STATE_PATH, target)
    except OSError as exc:
        print(f"[RoutineScheduler] could not set aside corrupt "
              f"routine state {_STATE_PATH} ({exc}); refusing to "
              f"overwrite it")
        return None
    return target


class RoutineScheduler:
    """Ticks on a daemon thread and fires due scheduled routines.

    on_fire(routine_dict) is called on the scheduler thread — it must
    be quick or hand off to another thread/queue itself. Exceptions
    inside on_fire are caught and printed; they never kill the loop.
    """

    def __init__(self, on_fire, now_fn=None, interval_seconds: int = TICK_SECONDS):
        self._on_fire = on_fire
        self._now_fn = now_fn or datetime.datetime.now
        self._interval = interval_seconds
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._lifecycle_lock = threading.Lock()
        # Interval routines that have never run anchor their first
        # fire one interval after the scheduler starts (see
        # planner.next_run's docstring) — tick() passes this as the
        # fallback last_run for them.
        self.started_at = self._now_fn()

    # -- lifecycle --------------------------------------------------------

    def start(self) -> None:
        with self._lifecycle_lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event = threading.Event()
            self.started_at = self._now_fn()
            self._thread = threading.Thread(
                target=self._loop, args=(self._stop_event,),
                name="RoutineScheduler", daemon=True
            )
            self._thread.start()

    def stop(self) -> None:
        with self._lifecycle_lock:
            self._stop_event.set()
            thread, self._thread = self._thread, None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2)

    def _loop(self, stop_event=None) -> None:
        stop_event = stop_event or self._stop_event
        while not stop_event.is_set():
            try:
                self.tick()
            except Exception as e:  # noqa: BLE001 — the loop must outlive any tick bug
                print(f"[RoutineScheduler] tick failed: {e}")
            stop_event.wait(self._interval)

    # -- one scheduling pass ----------------------------------------------

    def tick(self) -> list[str]:
        """Check every scheduled routine once; fire the due ones.

        Returns the names fired (handy for tests and logging). Public
        so tests can drive the scheduler deterministically with an
        injected now_fn instead of waiting for the thread.
        """
        now = self._now_fn()
        fired: list[str] = []
        to_fire: list[tuple[str, dict]] = []
        try:
            with _STATE_LOCK:
                try:
                    state = _load_state()
                except RoutineStateError as exc:
                    # Corrupt state used to disable scheduling
                    # forever (every tick failed the same way).
                    # Quarantine the file and start from empty —
                    # the same recovery as the plans/routines
                    # stores — so one bad file cannot silence
                    # every routine. If the file cannot even be
                    # set aside, fire nothing this tick rather
                    # than overwrite bytes we could not read.
                    quarantined = _quarantine_state()
                    if quarantined is None:
                        print(f"[RoutineScheduler] routine state "
                              f"corrupt and could not be set aside; "
                              f"no routines fired this tick: {exc}")
                        state = None
                    else:
                        print(f"[RoutineScheduler] corrupt routine "
                              f"state set aside as {quarantined}; "
                              f"starting from empty state")
                        state = {}
                if state is not None:
                    for routine in planner.get_routines():
                        schedule = routine.get("schedule")
                        if not isinstance(schedule, dict):
                            continue
                        name = str(routine.get("name", "")).strip()
                        if not name:
                            continue
                        key = _state_key(name)
                        stored_key = next(
                            (k for k in state if _state_key(k) == key),
                            None)
                        if stored_key is not None:
                            last_run = _parse_iso(state[stored_key])
                            if last_run is None:
                                # One bad timestamp must not block
                                # every other routine this tick:
                                # skip just this routine (its old
                                # entry is kept) and carry on.
                                print(f"[RoutineScheduler] routine "
                                      f"state has an invalid timestamp "
                                      f"for {name!r}; skipping it this "
                                      f"tick")
                                continue
                        else:
                            last_run = None
                        disabled = routine.get("enabled") is False
                        probe = dict(routine)
                        probe["enabled"] = True
                        if schedule.get("kind") == "interval":
                            anchor = last_run if last_run is not None else self.started_at
                            due = planner.next_run(probe, now, anchor)
                        else:
                            due = planner.next_run(probe, now, last_run)
                        if due is None:
                            continue
                        moment = now
                        if due.tzinfo is not None \
                                and moment.tzinfo is None:
                            moment = moment.astimezone()
                        elif due.tzinfo is None \
                                and moment.tzinfo is not None:
                            due = due.replace(tzinfo=moment.tzinfo)
                        if due > moment:
                            continue
                        # Record BEFORE firing: if on_fire crashes the process,
                        # this slot still counts as fired and won't repeat.
                        for stale in [k for k in state
                                      if _state_key(k) == key and k != key]:
                            del state[stale]
                        stamp = now if now.tzinfo is not None \
                            else now.astimezone()
                        state[key] = stamp.isoformat(timespec="seconds")
                        _save_state(state)
                        if disabled:
                            continue
                        fired.append(name)
                        payload = dict(routine)
                        payload["_due_at"] = due.isoformat(
                            timespec="seconds")
                        payload["_fired_at"] = stamp.isoformat(
                            timespec="seconds")
                        payload["_late_seconds"] = max(
                            0, int((moment - due).total_seconds()))
                        to_fire.append((name, payload))
        except (OSError, RoutineStateError) as e:
            print(f"[RoutineScheduler] routine state unavailable; no further routines fired: {e}")
        for fire_name, payload in to_fire:
            try:
                self._on_fire(payload)
            except Exception as e:  # noqa: BLE001
                print(f"[RoutineScheduler] on_fire for routine '{fire_name}' failed: {e}")
        # Conversion pass (Wave 7, PF-22): the daily-alarm tick
        # rides this live scheduler tick. The first tick in a
        # process runs the missed start-up pass (missed alarms
        # are REPORTED in w7_wiring.last_daily_tick_report(),
        # never dropped, never fired late); every tick fires due
        # alarms. With no daily store file present this is an
        # empty report — a default install pays one missing-file
        # read per tick and nothing else.
        try:
            try:
                from .. import w7_wiring as _w7  # Phase 3 B1b: moved to core/brain/
            except Exception:  # noqa: BLE001 — not a package import
                from voice_assistant.core import w7_wiring as _w7
            _w7.daily_tick(now)
        except Exception as e:  # noqa: BLE001 — an alarm tick must not kill routine scheduling
            # GAPS-26 (S-V3): a failed rider is REPORTED, never
            # swallowed — the tick carries on to the next rider
            # (and the routine firing above already ran).
            print(f"[RoutineScheduler] daily-alarm tick failed: {e}")
        # Conversion pass (Wave 6): the retention + overdue-promise
        # tick rides this live scheduler tick alongside the Wave 7
        # hook above (which is untouched). It surfaces stale
        # facts (flagged, never deleted/auto-confirmed) and overdue
        # promises in w6_wiring.last_w6_tick_report(). With no
        # file store present this is an empty report.
        try:
            try:
                from .. import w6_wiring as _w6  # Phase 3 B1b: moved to core/brain/
            except Exception:  # noqa: BLE001 — not a package import
                from voice_assistant.core import w6_wiring as _w6
            _w6.w6_tick(now)
        except Exception as e:  # noqa: BLE001 — a retention tick must not kill routine scheduling
            # GAPS-26 (S-V3): reported, never swallowed (see above).
            print(f"[RoutineScheduler] retention tick failed: {e}")
        # Wave 10 (PF-27): the scheduled-backup tick rides this
        # live scheduler tick alongside the hooks above (which are
        # untouched). Due -> a bundle lands in data/backups/ and
        # the schedule record advances; a failure is RECORDED on
        # the record (surfaced by backup_status), never swallowed.
        # With no data dir present this is a no-op report.
        try:
            try:
                from .. import w10_wiring as _w10  # Phase 3 B1b: moved to core/brain/
                from ..config import DATA_DIR as _DD  # Phase 3 B1b: moved to core/brain/
                from ..config import config as _cfg  # Phase 3 B1b: moved to core/brain/
            except Exception:  # noqa: BLE001 — not a package import
                from voice_assistant.core import w10_wiring as _w10
                from voice_assistant.core.config import DATA_DIR as _DD
                from voice_assistant.core.config import config as _cfg
            _settings = _w10.collect_portability_settings(_cfg)
            from ..profiles import effective_data_dir as _eff

            _w10.backup_tick(now, str(_eff(_DD)), _settings)
        except Exception as e:  # noqa: BLE001 — a backup tick must not kill routine scheduling
            # GAPS-26 (S-V3): reported, never swallowed (see above).
            print(f"[RoutineScheduler] scheduled-backup tick failed: {e}")
        # W-75 (timeline retention): the once-a-day compaction
        # tick rides this live scheduler tick alongside the hooks
        # above (which are untouched). maybe_compact_timeline
        # carries its own once-per-day guard, so a hot tick costs
        # one small state-file read and nothing else; the guard
        # also makes the startup call in main.py safe to repeat.
        try:
            try:
                from .. import senses_log as _sl  # Phase 3 B1b: moved to core/brain/
            except Exception:  # noqa: BLE001 — not a package import
                from voice_assistant.core import senses_log as _sl
            _sl.maybe_compact_timeline(now)
        except Exception as e:  # noqa: BLE001 — a compaction tick must not kill routine scheduling
            # GAPS-26 (S-V3): reported, never swallowed (see above).
            print(f"[RoutineScheduler] timeline-compact tick failed: {e}")
        return fired
