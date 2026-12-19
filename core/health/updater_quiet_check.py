"""The quiet daily update check (updates Phase 2, D-UPD-01/U-18).

One module owns the whole background-check story, so the cadence,
the gates and the offer state cannot drift apart between callers:

* **Cadence (U-18).** One clock in the data dir,
  ``data/update_last_check.json`` — ``{"checked_at": ..., "state":
  ..., "result": {...}}`` — shared by the quiet check and the
  manual check, so a manual tap resets the 24 h quiet cadence
  instead of causing a second fetch an hour later. The quiet
  check runs at most once a day after a completed (non-error)
  check; after a transport ``"error"`` it is due again after one
  hour, so an offline morning does not burn the day. The manual
  check is always allowed but debounced: a tap within 60 s of
  the last manual check returns the cached result without
  fetching again.
* **Gates.** The quiet check runs only when the policy gate
  allows (a positively detected metered connection refuses
  BEFORE any network use — the refusal is checked here, not
  left to ``check()`` to report, so a refused quiet check
  touches neither the feed nor the ledger), and never during a
  voice turn — ``voice_turn_active_anywhere()`` is the
  cross-thread read, because the check runs on the scheduler
  thread where the ContextVar is always False. A deferred check
  writes nothing, so the next daily fire — or the opportunistic
  boot check in ``ensure_quiet_check()`` — tries again.
* **Silence.** The quiet check itself never shows anything: it
  only writes the offer file (below). When up to date it writes
  no offer, shows no toast, plays no sound, sets no badge.
  The one privacy-ledger egress line is ``check()``'s own — it
  records exactly one line per fetch, and a quiet check that
  never fetches (not due / metered / mid-turn) records none.
* **Offer state.** ``data/update_offer.json`` is the single
  source the Home one-liner and the Settings card read:
  ``{"version", "notes", "min_version", "applies",
  "updated_at"}``, written only for an ``"available"`` result
  (including the stepping-stone case, ``applies: False`` — the
  Home line then says which version to install first), cleared
  for every other state. A staged update outranks the offer on
  Home (the pending marker, not this file, is that line's
  source).
* **Google auth (U-20).** This module never touches Google auth:
  the check fetches only the signed update feed. Nothing here
  imports any Google, Gemini or OAuth module, and no check ever
  re-validates a sign-in token. A test greps this file for those
  imports so a future edit cannot silently fuse the two.

The daily job lives on the same surface that owns every other
daily cadence in the app — ``core/desktop/job_scheduler.py``
(the APScheduler-backed engine; see ``core/scheduled_agents.py``
``ensure_nudge_job`` for the established shape): handler
``vyuk_update_quiet_check``, one cron a day (09:00 local time
by default), persisted in the job store so it survives a
restart. The engine starts lazily on the first schedule, and
the startup hook also runs one opportunistic due-check at boot
— a daily cron whose fire time falls while the app is closed
(or mid-turn) is caught at the next launch instead of waiting
another day. The handler never raises: a failure is a returned
dict, so the engine's missed log never mistakes a refused
check for an engine error.
"""

from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ..voice_origin import (
    voice_turn_active,
    voice_turn_active_anywhere,
)
from .. import store_base
from ..version import parse_version
from .updater_paths import _data_dir, _read_state_text
from .updater_policy import _policy_refusal

__all__ = [
    "QUIET_CHECK_JOB_ID",
    "QUIET_CHECK_HANDLER",
    "QUIET_CHECK_HOUR",
    "QUIET_CHECK_MINUTE",
    "maybe_quiet_check",
    "manual_check",
    "quiet_check_due",
    "quiet_check_handler",
    "ensure_quiet_check_job",
    "ensure_quiet_check",
    "read_offer",
    "read_last_check",
]

QUIET_CHECK_JOB_ID = "vyuk_update_quiet_check"
QUIET_CHECK_HANDLER = "vyuk_update_quiet_check"
QUIET_CHECK_HOUR = 9
QUIET_CHECK_MINUTE = 0
_MISFIRE_GRACE_SECONDS = 3600

_LAST_CHECK_NAME = "update_last_check.json"
_OFFER_NAME = "update_offer.json"
_QUIET_INTERVAL = timedelta(hours=24)
_ERROR_RETRY = timedelta(hours=1)
_MANUAL_DEBOUNCE = timedelta(seconds=60)
_CHECK_LOCK = threading.RLock()


# ---------------------------------------------------------------------------
# State files (data dir — NOVA_APP_ROOT seam respected via _data_dir)
# ---------------------------------------------------------------------------

def _root(data_dir: Path | None) -> Path:
    return Path(data_dir) if data_dir is not None else _data_dir()


def read_last_check(data_dir: Path | None = None) -> dict | None:
    """The last recorded check (quiet or manual), or None.

    Never raises; a missing or malformed file reads as "never
    checked", which is due."""
    try:
        data = json.loads(_read_state_text(
            _root(data_dir) / _LAST_CHECK_NAME))
    except Exception:  # noqa: BLE001 — no record: never checked
        return None
    return data if isinstance(data, dict) else None


def _parse_when(value) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _write_last_check(result: dict, when: datetime,
                      *, manual: bool,
                      data_dir: Path | None = None) -> None:
    """Record a completed check. Never raises."""
    root = _root(data_dir)
    try:
        previous = read_last_check(root) or {}
        record = {
            "checked_at": when.isoformat(timespec="seconds"),
            "state": str(result.get("state") or "error"),
            "version": result.get("version"),
            "result": result,
        }
        if manual:
            record["manual_at"] = when.isoformat(timespec="seconds")
        elif previous.get("manual_at"):
            # The manual debounce clock is separate from the
            # quiet cadence — a quiet check must not reset it.
            record["manual_at"] = previous["manual_at"]
        store_base.save_json_store(
            root / _LAST_CHECK_NAME, record,
            expect=dict, sort_keys=True)
    except Exception:  # noqa: BLE001 — a lost timestamp never breaks a check
        pass


def read_offer(data_dir: Path | None = None) -> dict | None:
    """The currently offered update (``"available"`` only), or
    None. Never raises; a missing or malformed file is no offer."""
    try:
        data = json.loads(_read_state_text(_root(data_dir) / _OFFER_NAME))
    except Exception:
        return None
    if not isinstance(data, dict) or parse_version(
            data.get("version")) is None:
        return None
    url = data.get("download_url")
    applies_raw = data.get("applies", True)
    applies = not (
        applies_raw is None or applies_raw is False
        or applies_raw == 0
        or (isinstance(applies_raw, str)
            and applies_raw.strip().lower() in ("false", "no", "0")))
    return {
        "version": data["version"],
        "notes": data["notes"][:4000]
        if isinstance(data.get("notes"), str) else "",
        "min_version": data.get("min_version")
        if parse_version(data.get("min_version")) is not None else None,
        "applies": applies,
        "manual_install": data.get("manual_install") is True,
        "download_url": url[:2048] if isinstance(url, str)
        and url.startswith("https://") else None,
        "message": data["message"][:1000]
        if isinstance(data.get("message"), str) else "",
        "updated_at": data.get("updated_at")
        if isinstance(data.get("updated_at"), str) else None,
    }


def _write_offer(result: dict, when: datetime,
                 data_dir: Path | None = None) -> None:
    root = _root(data_dir)
    try:
        store_base.save_json_store(root / _OFFER_NAME, {
            "version": str(result.get("version") or ""),
            "notes": str(result.get("notes") or ""),
            "min_version": result.get("min_version"),
            "applies": result.get("applies") is not False,
            "manual_install": bool(result.get("manual_install")),
            "download_url": result.get("download_url"),
            "message": str(result.get("message") or ""),
            "updated_at": when.isoformat(timespec="seconds"),
        }, expect=dict, sort_keys=True)
    except Exception:  # noqa: BLE001 — a lost offer never breaks a check
        pass


def _clear_offer(data_dir: Path | None = None) -> None:
    try:
        (_root(data_dir) / _OFFER_NAME).unlink()
    except FileNotFoundError:
        pass
    except Exception:  # noqa: BLE001 — clearing is best-effort
        pass


def _record_check(result: dict, when: datetime, *, manual: bool,
                  data_dir: Path | None = None) -> None:
    """One completed check, recorded in both places: the shared
    cadence clock and the offer file (written only for
    ``"available"``, cleared for every other state)."""
    _write_last_check(result, when, manual=manual, data_dir=data_dir)
    state = result.get("state") if isinstance(result, dict) else None
    if state == "available":
        _write_offer(result, when, data_dir=data_dir)
    elif state in ("error", "untrusted"):
        # A transient failure (offline morning, signature file
        # published a moment after the manifest) says nothing
        # about the last known offer: keep it. Only a check that
        # actually read the feed can clear the offer.
        pass
    else:
        _clear_offer(data_dir=data_dir)


# ---------------------------------------------------------------------------
# Cadence (U-18)
# ---------------------------------------------------------------------------

def quiet_check_due(now: datetime | None = None,
                    data_dir: Path | None = None) -> tuple[bool, str]:
    """(due, reason) for the quiet check at ``now``.

    Due when never checked, or 24 h after a completed non-error
    check, or 1 h after an ``"error"`` check (an offline morning
    must not burn the day). Never raises."""
    moment = now or _now()
    last = read_last_check(data_dir)
    if not last:
        return True, "never checked"
    checked_at = _parse_when(last.get("checked_at"))
    if checked_at is None:
        return True, "last check timestamp unreadable"
    if checked_at > moment + timedelta(minutes=5):
        return True, "last check timestamp is in the future (clock moved)"
    age = moment - checked_at
    if str(last.get("state") or "") in ("error", "untrusted"):
        # Untrusted retries on the error cadence: the common cause
        # is publish order (manifest live, .sig a moment behind),
        # not an attack, and a day of silence would hide a real
        # update behind a transient.
        if age >= _ERROR_RETRY:
            return True, "last check did not complete over an hour ago"
        return False, "last check did not complete %s ago — retry in %s" % (
            _age_words(age), _age_words(_ERROR_RETRY - age))
    if age >= _QUIET_INTERVAL:
        return True, "last check was over a day ago"
    return False, "checked %s ago — next check in %s" % (
        _age_words(age), _age_words(_QUIET_INTERVAL - age))


def _age_words(delta: timedelta) -> str:
    seconds = max(0, int(delta.total_seconds()))
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m"
    return f"{seconds // 3600}h {(seconds % 3600) // 60}m"


# ---------------------------------------------------------------------------
# The checks
# ---------------------------------------------------------------------------

def _voice_turn_active(voice_active_fn=None) -> bool:
    """True while a voice turn is active anywhere.

    The caller may inject a predicate (tests); the default reads
    both the calling task's ContextVar and the process-wide
    counter — the scheduler thread needs the counter, because
    its ContextVar is always False."""
    if voice_active_fn is not None:
        try:
            return bool(voice_active_fn())
        except Exception:  # noqa: BLE001 — unknown reads as inactive
            return False
    try:
        return bool(voice_turn_active() or voice_turn_active_anywhere())
    except Exception:  # noqa: BLE001 — unknown reads as inactive
        return False


def maybe_quiet_check(*, now: datetime | None = None,
                      data_dir: Path | None = None,
                      check_fn=None,
                      voice_active_fn=None) -> dict:
    """The quiet daily check. Runs ``check()`` at most once a day
    (see quiet_check_due), only when the policy gate allows,
    never during a voice turn. Silent by construction: it writes
    the offer file and nothing else — no toast, no sound, no
    badge. Never raises.

    Returns {"checked": True, "state", "version", "offered"} on
    a fetch, or {"checked": False, "reason", ...} when nothing
    was fetched (not due / metered / mid-turn) — and a check
    that never fetches records no ledger line, because check()
    is never called."""
    with _CHECK_LOCK:
        return _maybe_quiet_check_locked(
            now=now, data_dir=data_dir, check_fn=check_fn,
            voice_active_fn=voice_active_fn)


def _maybe_quiet_check_locked(*, now=None, data_dir=None,
                              check_fn=None,
                              voice_active_fn=None) -> dict:
    moment = now or _now()
    due, reason = quiet_check_due(moment, data_dir)
    if not due:
        return {"checked": False, "reason": reason, "due": False}
    if _voice_turn_active(voice_active_fn):
        return {"checked": False, "due": True,
                "reason": "a voice turn is active — deferred, "
                          "nothing recorded"}
    refusal = _policy_refusal("update")
    if refusal is not None:
        return {"checked": False, "due": True,
                "reason": refusal, "policy_refused": True}
    if check_fn is None:
        from .updater_check import check as _check
        check_fn = _check
    try:
        result = check_fn()
    except Exception as exc:  # noqa: BLE001 — a failed check is a result
        result = {"state": "error",
                  "message": f"couldn't check for updates: {exc}"[:300]}
    if not isinstance(result, dict):
        result = {"state": "error",
                  "message": "update check gave no answer"}
    _record_check(result, moment, manual=False, data_dir=data_dir)
    return {"checked": True, "state": str(result.get("state") or "error"),
            "version": result.get("version"),
            "offered": result.get("state") == "available"}


def manual_check(*, now: datetime | None = None,
                 data_dir: Path | None = None,
                 check_fn=None) -> dict:
    """The manual check (Settings button / voice), debounced.

    Always allowed, but a tap within 60 s of the last manual
    check returns the cached result without fetching again — a
    burst of taps is one fetch, not one per tap. The result is
    recorded on the shared clock (so it also resets the quiet
    cadence) and in the offer file, exactly like a quiet check.
    The policy gate is NOT pre-checked here: a manual check on a
    metered connection must show the user the refusal, so
    check() runs and reports it. Never raises; the returned dict
    is the check() result, plus {"cached": True} on a debounce
    hit."""
    with _CHECK_LOCK:
        return _manual_check_locked(
            now=now, data_dir=data_dir, check_fn=check_fn)


def _manual_check_locked(*, now=None, data_dir=None,
                         check_fn=None) -> dict:
    moment = now or _now()
    last = read_last_check(data_dir)
    if last:
        manual_at = _parse_when(last.get("manual_at"))
        cached = last.get("result") if isinstance(
            last.get("result"), dict) else None
        if (manual_at is not None and cached is not None
                and timedelta(0) <= moment - manual_at < _MANUAL_DEBOUNCE):
            out = dict(cached)
            out["cached"] = True
            return out
    if check_fn is None:
        from .updater_check import check as _check
        check_fn = _check
    try:
        result = check_fn()
    except Exception as exc:  # noqa: BLE001 — a failed check is a result
        result = {"state": "error",
                  "message": f"couldn't check for updates: {exc}"[:300]}
    if not isinstance(result, dict):
        result = {"state": "error",
                  "message": "update check gave no answer"}
    _record_check(result, moment, manual=True, data_dir=data_dir)
    out = dict(result)
    out["cached"] = False
    return out


# ---------------------------------------------------------------------------
# The daily job (core/desktop/job_scheduler.py owns the cadence)
# ---------------------------------------------------------------------------

def quiet_check_handler(payload) -> dict:
    """The scheduler handler (registered under
    QUIET_CHECK_HANDLER): the function the engine calls when the
    daily job fires. Never raises — a failure is a returned
    dict, so the engine's missed log never mistakes a refused
    check for an engine error."""
    try:
        result = maybe_quiet_check()
    except Exception as exc:  # noqa: BLE001 — the handler never raises
        return {"ok": False, "reason": f"quiet check failed: {exc}"}
    out = {"ok": True}
    out.update(result)
    return out


def _local_timezone_name() -> str:
    """The local IANA zone name for the cron, or "UTC" when the
    local zone has no name (schedule_cron refuses a cron with no
    zone — it is never guessed from a naive offset)."""
    try:
        name = datetime.now().astimezone().tzinfo.key  # type: ignore[attr-defined]
        if isinstance(name, str) and name:
            return name
    except Exception:  # noqa: BLE001 — unnamed zone: UTC
        pass
    return "UTC"


def _engine(job_scheduler=None):
    if job_scheduler is not None:
        return job_scheduler
    from ..desktop import job_scheduler as _engine_mod
    return _engine_mod


def _find_job(engine, job_id: str):
    listed = engine.list_jobs()
    if not isinstance(listed, dict) or not listed.get("ok"):
        return None, listed
    for job in listed.get("jobs", []):
        if isinstance(job, dict) and job.get("job_id") == job_id:
            return job, listed
    return None, listed


def ensure_quiet_check_job(*, timezone: str | None = None,
                           hour: int = QUIET_CHECK_HOUR,
                           minute: int = QUIET_CHECK_MINUTE,
                           job_scheduler=None) -> dict:
    """Schedule the daily quiet check (mirror of
    scheduled_agents.ensure_nudge_job). Refuses when the job
    already exists — cancel it first, then re-schedule on a time
    change. Starts the engine (schedule_cron starts it lazily)
    so the job fires after a restart. The job is persisted in
    the engine's store; the handler is registered here, so a
    restart that never calls this again still fires through the
    persisted job + the startup hook's registration."""
    engine = _engine(job_scheduler)
    try:
        engine.register_handler(QUIET_CHECK_HANDLER, quiet_check_handler)
    except Exception as exc:  # noqa: BLE001 — registration failure is honest
        return {"ok": False, "reason": "handler registration failed",
                "detail": str(exc)}
    existing, listed = _find_job(engine, QUIET_CHECK_JOB_ID)
    if isinstance(listed, dict) and not listed.get("ok"):
        return {"ok": False,
                "reason": "could not check existing jobs: %s"
                          % listed.get("reason", "unknown")}
    if existing is not None:
        return {"ok": False,
                "reason": ("daily update check is already set up "
                           "(next fire %s) — cancel it first"
                           % existing.get("next_fire"))}
    scheduled = engine.schedule_cron(
        job_id=QUIET_CHECK_JOB_ID, handler=QUIET_CHECK_HANDLER,
        timezone=timezone or _local_timezone_name(),
        payload={"job_id": QUIET_CHECK_JOB_ID, "kind": "update_quiet_check"},
        misfire_grace_time=_MISFIRE_GRACE_SECONDS,
        name="Daily update check", hour=hour, minute=minute)
    if not isinstance(scheduled, dict) or not scheduled.get("ok"):
        return {"ok": False,
                "reason": "could not schedule the daily update "
                          "check: %s" % (scheduled.get("reason")
                                        if isinstance(scheduled, dict)
                                        else "unexpected result")}
    return {"ok": True, "job_id": QUIET_CHECK_JOB_ID,
            "timezone": timezone or _local_timezone_name(),
            "hour": hour, "minute": minute,
            "next_fire": scheduled.get("next_fire"),
            "engine_running": scheduled.get("engine_running", False)}


def ensure_quiet_check(*, timezone: str | None = None,
                       hour: int = QUIET_CHECK_HOUR,
                       minute: int = QUIET_CHECK_MINUTE,
                       job_scheduler=None,
                       now: datetime | None = None,
                       data_dir: Path | None = None,
                       check_fn=None) -> dict:
    """The app-startup hook: schedule the daily job (idempotent —
    an already-scheduled job is not an error here, it is the
    normal restart path) and run one opportunistic due-check
    now. The boot check is what catches a daily fire that fell
    while the app was closed or mid-turn: at boot no voice turn
    can be active yet, and the due/metered gates still apply.
    Never raises."""
    job = ensure_quiet_check_job(timezone=timezone, hour=hour,
                                 minute=minute,
                                 job_scheduler=job_scheduler)
    if not job.get("ok") and "already set up" not in str(
            job.get("reason") or ""):
        return {"ok": False, "job": job, "boot_check": None}
    try:
        boot = maybe_quiet_check(now=now, data_dir=data_dir,
                                 check_fn=check_fn)
    except Exception as exc:  # noqa: BLE001 — boot never breaks on this
        boot = {"checked": False, "reason": f"boot check failed: {exc}"}
    return {"ok": True, "job": job, "boot_check": boot}
