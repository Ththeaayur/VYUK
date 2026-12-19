import json
import threading
import time
from datetime import date
from pathlib import Path

from .. import store_base
from ..config import DATA_DIR

# INTENTIONAL (batch 3): cross-module constants for _ASSET_FLOORS.
from .local_assets_kokoro import MIN_KOKORO_MODEL_BYTES, MIN_KOKORO_VOICES_BYTES
from .local_assets_model import MIN_MODEL_BYTES
from .local_assets_piperwake import MIN_PIPER_VOICE_BYTES, MIN_WAKE_MODEL_BYTES


_ASSET_STAGE = {
    "whisper": "ears",
    "kokoro_model": "voice",
    "kokoro_voices": "voice",
    "wake_model": "voice",
    "piper_voice": "voice",
    "piper_config": "voice",
    "brain": "brain",
}


_STAGE_ASSETS = {
    "ears": ("whisper",),
    "voice": ("kokoro_model", "kokoro_voices", "wake_model",
              "piper_voice", "piper_config"),
    "brain": ("brain",),
}


_STAGE_ORDER = ("ears", "voice", "brain")


# A final file only counts as its own total once it clears the same
# sanity floor its *_ready() check uses.
_ASSET_FLOORS = {
    "kokoro_model": MIN_KOKORO_MODEL_BYTES,
    "kokoro_voices": MIN_KOKORO_VOICES_BYTES,
    "wake_model": MIN_WAKE_MODEL_BYTES,
    "piper_voice": MIN_PIPER_VOICE_BYTES,
    "brain": MIN_MODEL_BYTES,
}


_progress_lock = threading.Lock()


_progress_assets: dict[str, dict] = {}


_progress_run_state = "idle"   # idle | downloading | paused | complete | failed


def _progress_begin(asset: str, total: int | None = None, done: int = 0):
    with _progress_lock:
        _progress_assets[asset] = {
            "total": int(total) if total else None,
            "done": max(0, int(done)),
            "state": "downloading",
        }


_KEEP = object()  # sentinel for _progress_update: leave the value alone


def _trim_error(text: str) -> str:
    """Errors recorded for humans and support reports: single line,
    capped at 200 chars."""
    return " ".join(str(text).split())[:200]


def _progress_update(asset: str, done: int | None = None,
                     total: int | None = None, state: str | None = None,
                     error=_KEEP, via: str | None = None):
    """Tracker update. v3.3: a record also carries "error" (the
    asset's last failure, trimmed — cleared when the asset lands) and
    "via" (the host that served or last attempted the asset), which
    pack_progress() surfaces per stage."""
    with _progress_lock:
        rec = _progress_assets.get(asset)
        if rec is None:
            rec = {"total": None, "done": 0, "state": "waiting"}
            _progress_assets[asset] = rec
        if done is not None:
            rec["done"] = max(0, int(done))
        if total:
            rec["total"] = int(total)
        if state is not None:
            rec["state"] = state
            if state == "done":
                rec["error"] = None  # a landed file has no live error
        if error is not _KEEP:
            rec["error"] = _trim_error(error) if error else None
        if via:
            rec["via"] = via


def _progress_set_run_state(state: str):
    global _progress_run_state
    with _progress_lock:
        _progress_run_state = state


# --- Persisted download outcome (v3.3) -----------------------------------
# The tracker above dies with the process, but the most useful facts
# about a failed first run are needed AFTER a restart — by the doctor
# quoting what went wrong, and by launch-time provisioning deciding
# whether an auto-retry is even due. They persist in one tiny JSON
# file in data/ (in-process cache + file kept in step below).
_STATE_FILE_NAME = "download_state.json"


_dl_state_lock = threading.Lock()


_dl_state: dict | None = None  # lazy-loaded cache of the file


# Launch auto-provision waits this long after a failure before it
# may start another attempt on its own; manual starts never wait.
AUTO_RETRY_AFTER_S = 600


def _download_state_path() -> Path:
    return DATA_DIR / _STATE_FILE_NAME


def _load_download_state_locked() -> dict:
    global _dl_state
    if _dl_state is None:
        state: dict = {"last_error": None, "last_failed_at": None,
                       "last_served_by": None}
        try:
            raw = json.loads(
                _download_state_path().read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                error = raw.get("last_error")
                if isinstance(error, str) and error.strip():
                    state["last_error"] = _trim_error(error)
                failed_at = raw.get("last_failed_at")
                if isinstance(failed_at, (int, float)) \
                        and not isinstance(failed_at, bool) \
                        and failed_at == failed_at \
                        and abs(failed_at) != float("inf") \
                        and failed_at > 0:
                    state["last_failed_at"] = float(failed_at)
                served = raw.get("last_served_by")
                if isinstance(served, str) and served.strip():
                    state["last_served_by"] = _trim_error(served)
        except Exception:  # noqa: BLE001 — history is a nicety
            pass
        _dl_state = state
    return _dl_state


def _download_state() -> dict:
    """{"last_error", "last_failed_at", "last_served_by"} — the
    persisted record of the pack's download history. Never raises:
    a missing or corrupt file reads as an empty history."""
    with _dl_state_lock:
        return dict(_load_download_state_locked())


def _save_download_state(patch: dict) -> None:
    """Merges `patch` into the persisted download history. Guarded:
    failing to persist must never break a download."""
    with _dl_state_lock:
        state = _load_download_state_locked()
        state.update(patch)
        snapshot = dict(state)
        try:
            store_base.save_json_store(
                _download_state_path(), snapshot, expect=dict)
        except Exception:  # noqa: BLE001
            pass


def last_download_error() -> str | None:
    """Public read of the persisted last download error (v5.17) —
    the Settings Brain card shows it where the user actually
    looks, instead of leaving it only in the doctor's output."""
    try:
        return _download_state().get("last_error")
    except Exception:  # noqa: BLE001
        return None


# --- Brain-download consent (session-design Fix C, 2026-12-08) --------
# The GGUF brain is gigabytes; it no longer downloads silently. The
# decision lives in data/brain_download_consent.json:
# {"decision": "accepted" | "declined", "date": "YYYY-MM-DD"}.
# Accepted is permanent until the pack is removed (clear_brain_
# consent); declined is re-offered the next day — never every
# launch. All three functions never raise: a missing or corrupt
# file reads as "needed", and a failed write is a lost record,
# not a broken download.
_BRAIN_CONSENT_FILE_NAME = "brain_download_consent.json"

BRAIN_CONSENT_MARKER = "NEEDS-BRAIN-CONSENT:"


def _brain_consent_path() -> Path:
    return DATA_DIR / _BRAIN_CONSENT_FILE_NAME


def brain_consent_status() -> str:
    """'accepted' | 'declined-today' | 'needed'."""
    try:
        raw = json.loads(
            _brain_consent_path().read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — no record reads as "needed"
        return "needed"
    if not isinstance(raw, dict):
        return "needed"
    decision = str(raw.get("decision") or "").strip().lower()
    if decision == "accepted":
        return "accepted"
    if decision == "declined":
        try:
            if str(raw.get("date") or "") == date.today().isoformat():
                return "declined-today"
        except Exception:  # noqa: BLE001 — an undated decline re-offers
            pass
        return "needed"
    return "needed"


def record_brain_consent(accepted: bool) -> None:
    """Records today's decision. Pressing 'Download her on-PC
    brain' (Settings / doctor) or choosing local/both in
    onboarding calls this with True — the explicit choice IS the
    consent, so those paths never hit the gate."""
    try:
        store_base.save_json_store(_brain_consent_path(), {
            "decision": "accepted" if accepted else "declined",
            "date": date.today().isoformat(),
        }, expect=dict)
    except Exception:  # noqa: BLE001 — a lost record re-asks, never breaks
        pass


def clear_brain_consent() -> None:
    """Forgets the decision (the pack was removed) — the next run
    asks again instead of silently re-downloading gigabytes the
    user chose to remove."""
    try:
        _brain_consent_path().unlink(missing_ok=True)
    except Exception:  # noqa: BLE001 — a stale record re-asks at worst
        pass


def _record_download_failure(error_text: str) -> None:
    _save_download_state({
        "last_error": _trim_error(error_text),
        "last_failed_at": time.time(),
    })


def _clear_download_failure() -> None:
    _save_download_state({"last_error": None, "last_failed_at": None})


def _record_served_by(host: str) -> None:
    if host:
        _save_download_state({"last_served_by": host})


def last_download_info() -> dict:
    """Public view of the persisted download history (the doctor
    quotes it): {"last_error", "last_failed_at", "last_served_by"},
    each None when nothing is recorded."""
    return _download_state()
