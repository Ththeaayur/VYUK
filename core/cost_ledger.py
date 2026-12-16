"""MN-2.8 (v5.66, Money track): in-product cost ledger.

An append-only LOCAL SQLite ledger of per-turn brain spend. It
watches the USER's money; it is not build observability.

TELEMETRY-OFF BY CONSTRUCTION
------------------------------
This module performs no network I/O and imports no network
module (no socket, urllib, http, or requests at module level —
the suite asserts this from the module's own source). The
ledger file never leaves the machine: there is no upload, no
sync, and no export function here. Rows carry no prompt or
reply text — only brain/model/token counts/a rate snapshot/a
cost — so the ledger cannot leak conversation content even if
the file itself is copied.

STORAGE
-------
Default: ``<tree>/data/cost_ledger.sqlite3`` (the app's DATA_DIR),
overridable per ledger with ``db_path`` or the
``VYUK_COST_LEDGER_PATH`` environment variable. Tests MUST pass
an explicit tmp-dir path; nothing in this module writes to the
tree on import.

SCHEMA (one append-only table, one flag table)
----------------------------------------
``turns``: id, ts (epoch seconds), day (YYYY-MM-DD, local),
month (YYYY-MM), brain ("live" | "cloud_text" | "local"),
model, prompt_tokens (NULL when unknown), completion_tokens
(NULL when unknown), measurement ("exact" | "estimated"),
rate_in_per_m, rate_out_per_m, rate_source, cost_usd (NULL
when no rate applies — e.g. a Live audio turn with no
usageMetadata — never a fabricated zero-cost claim).
Append-only is enforced in SQLite itself: BEFORE UPDATE and
BEFORE DELETE triggers abort. There is intentionally no
update/delete API.

``provider_first_use`` (Phase 18 §4a, D-CAP-5): one row per
provider that has ever been warned (provider, warned_at,
typical_day_usd, assumption). It is a FLAG table, not
evidence: a row is written once, when the first-use warning
is shown, and never updated after. It carries no prompt or
reply text.

EXACT vs ESTIMATED (house honesty rule)
---------------------------------------
A row is "exact" ONLY when the provider returned token counts
(Groq/OpenAI ``usage``, Gemini ``usageMetadata``, Ollama eval
counts). Otherwise the row is "estimated": token counts are
reconstructed with the chars/4 heuristic and the row SAYS SO.
Live audio turns with no usageMetadata carry NULL tokens and
NULL cost rather than a made-up number.

CAP LAYERS + 80%/100% LADDER
----------------------------
Three independent caps, all opt-in (None = uncapped, so the
default install behaves exactly as before): per-turn, daily,
monthly — all in USD. ``preflight()`` is the gate every cloud
call passes through:

* projected spend < 80% of the binding cap: allow.
* 80% <= spend < 100%: allow + warn (the caller surfaces the
  warning; the ledger only reports it).
* spend >= 100%: DEGRADE — the caller should switch to the
  cheap/local brain — and FAIL-CLOSED confirm: further cloud
  spend is refused unless ``confirm_callback`` (a caller-owned
  yes/no prompt, e.g. the GUI confirm gate) explicitly approves
  that spend. With no callback configured the answer is NO:
  refusing is the safe default, never an assumed yes.

The local brain always costs 0 and is never capped: degrade
always has somewhere safe to go.

Phase 18 §4a (D-CAP-3 limit): a call whose model has NO rate
in the ledger has an unknown estimate (0). It is BLOCKED once
the known spend is within one typical turn
(UNKNOWN_RATE_BUFFER_USD) of the cap — an unpriced call does
not go out that close to the cap, and the user cannot approve
a price nobody knows. With no cap at all the call proceeds
and the meter labels it unpriced.

Phase 18 §4a (D-CAP-5): the first time a BILLABLE provider
is used, first_use_warning() returns one plain sentence with
a typical-day cost (FIRST_USE_TURNS x FIRST_USE_TOKENS_IN /
FIRST_USE_TOKENS_OUT, the assumption shown next to the
number, ESTIMATE), and records it in ``provider_first_use``
so it is shown once per provider. Free tiers never warn.

RATES
-----
Rates are USD per million tokens, per model, set by the caller
via ``set_rate()`` (or the ledger's constructor). The built-in
``DEFAULT_RATES`` are FALLBACK PLACEHOLDERS, recorded with
``rate_source="default"`` — they exist so the ledger works
out of the box, and must be replaced with the provider's
current price sheet for real billing. Any row whose rate came
from a placeholder says so in its rate snapshot, so a
placeholder is never mistaken for a vendor quote.

Stdlib only. No new dependency, no requirements.txt change,
no new tool declaration: this is internal instrumentation.
"""

from __future__ import annotations

from contextlib import contextmanager
import json
import math
import os
from datetime import datetime, timedelta, timezone
from . import config_spec
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

try:
    from zoneinfo import ZoneInfo as _ZoneInfo
except Exception:  # noqa: BLE001 — zoneinfo/tzdata missing
    _ZoneInfo = None  # type: ignore[assignment]

__all__ = [
    "CostLedger",
    "DEFAULT_DB_FILENAME",
    "DEFAULT_DAILY_CLOUD_REQUESTS",
    "WARN_FRACTION",
    "CAP_FRACTION",
    "DEFAULT_RATES",
    "FIRST_USE_TURNS",
    "FIRST_USE_TOKENS_IN",
    "FIRST_USE_TOKENS_OUT",
    "UNKNOWN_RATE_BUFFER_USD",
    "estimate_tokens",
    "extract_usage",
    "live_record_degraded_state",
    "note_live_record_failure",
    "note_record_failure",
    "preflight_degraded_state",
    "note_preflight_failure",
    "reset_preflight_degraded",
    "record_cloud_text_usage",
    "record_live_usage",
    "record_local_usage",
    "reset_live_record_degraded",
    "POOL_CALLERS",
    "pool_call_gate",
]

DEFAULT_DB_FILENAME = "cost_ledger.sqlite3"
WARN_FRACTION = 0.80
CAP_FRACTION = 1.00

# Commercial Phase 4 (2026-12-03): daily cloud-request
# budget. Gemini free-tier quota is per Google Cloud PROJECT,
# and VYUK's OAuth client is one shared project (vyuk-515320),
# so every VYUK user's cloud turns draw from ONE shared pool —
# not each user's own allowance (see core/gemini_oauth.py and
# the revised commercial plan §3). This ledger can only see
# THIS device's turns, never the pool's, and it can be wiped
# by deleting the ledger file — so this budget is a FAIRNESS
# control, not a pool guarantee: it says VYUK will not SEND
# more than this many cloud turns per user per day, never that
# 50 turns are available (the shared pool may empty first —
# Phase 3's pool-empty handling covers that). Brain track
# Phase 2 (2026-12-07) promotes the count from advisory to
# ENFORCED: the Live session-start check
# (core/voice/live_quota.py), the cloud-text preflight gate
# (core/voice/cloud_text_helpers.py), and the brain proxy's
# start gate (core/brain/brain_session_core.py) all refuse
# cloud turns while cloud_request_status() is "over". The
# number is a conservative guess: third-party late-2026
# readings range ~20–250 requests/day for Flash text, with
# Live/native-audio models far scarcer (some tables show 5/day
# for preview native-audio). 50 sits below the Flash range for
# a mixed Live+text day. The cap is a persisted setting
# (ledger_settings table — see set_daily_cloud_request_budget):
# changeable without a code change, refined later from the
# measured pool + drain (Phase 0a/0b) by replacing the setting
# quota-attribution test (two real Google accounts, one
# project) is still open — until it lands, this budget stays
# a guess and says so wherever it is shown.
DEFAULT_DAILY_CLOUD_REQUESTS = 50

# Brain track Phase 2 (2a): the persisted-setting key for the
# per-user daily cloud-turn cap, in the ledger_settings table.
# One row, one number — the refinement path (Phase 0a pool +
# 0b drain -> formula, rounded down, never above 50) replaces
# this row only, never code.
LEDGER_SETTING_DAILY_CLOUD_REQUESTS = "daily_cloud_requests"

POOL_CALLERS = ("live", "prompt_tune", "audio_localise",
                "media_chat", "translations", "sip_transcription",
                "vision", "session_summary", "cloud_text")

# Brain track Phase 2 (2a): Google's free-tier day boundary.
# The cap's day is the Pacific day (midnight Pacific), NOT the
# local day — the count is matched on each row's epoch
# timestamp against the Pacific day's bounds, so the USD spend
# columns (which keep the local `day` column) are untouched.
# The helpers mirror core/brain/brain_session_core._pacific_today
# (same zoneinfo-with-UTC-8-fallback shape); the ledger keeps
# its own copy so importing it never touches the brain package.
PACIFIC_TZ_NAME = "America/Los_Angeles"


def _pacific_tz():
    """America/Los_Angeles, or fixed UTC-8 when zoneinfo/tzdata
    is missing — wrong by an hour at the PDT boundary, never by
    a day except in that hour, and documented as such."""
    if _ZoneInfo is not None:
        try:
            return _ZoneInfo(PACIFIC_TZ_NAME)
        except Exception:  # noqa: BLE001 — tzdata missing: fall back
            pass
    return timezone(timedelta(hours=-8))


def _pacific_now(now: Any = None):
    """An aware datetime on Google's free-tier clock. ``now`` is
    the injectable clock tests pin: a datetime (naive reads as
    UTC), epoch seconds, or None for the real now. Never raises
    on a usable input."""
    if now is None:
        return datetime.now(_pacific_tz())
    if isinstance(now, (int, float)):
        moment = datetime.fromtimestamp(float(now), tz=timezone.utc)
    elif isinstance(now, datetime):
        moment = now if now.tzinfo is not None else now.replace(
            tzinfo=timezone.utc)
    else:
        raise TypeError("now must be a datetime, epoch seconds, or None")
    return moment.astimezone(_pacific_tz())


def _pacific_today(now: Any = None) -> str:
    """Today's date on Google's free-tier clock, "YYYY-MM-DD"."""
    return _pacific_now(now).date().isoformat()


def _pacific_day_bounds(day: str) -> tuple[float, float]:
    """Epoch [start, end) of one Pacific calendar day ("YYYY-MM-DD").
    Raises ValueError on a malformed day — the caller reads that
    as an empty count, never a crash."""
    year, month, day_no = (int(part) for part in str(day).split("-"))
    tz = _pacific_tz()
    start = datetime(year, month, day_no, tzinfo=tz)
    end = start + timedelta(days=1)
    return start.timestamp(), end.timestamp()

# Fallback placeholder rates (USD per million tokens), recorded
# with rate_source="default" — see the module docstring. These
# are NOT vendor quotes; replace them via set_rate() with the
# provider's current price sheet for real billing.
# Wave 2 Track A (Phase 11, BYOK): one entry per BYOK default +
# fast model, at the versioned price table's rates
# (core/byok_price_table.json, checked 2026-12-05) — the test
# suite asserts the three agree (ledger, registry table, JSON).
# DeepSeek entries are the PEAK rates (overstate, never
# understate); the off-peak map below applies at record time.
DEFAULT_RATES: dict[str, tuple[float, float]] = {
    "llama-3.3-70b-versatile": (0.59, 0.79),
    "llama-3.1-8b-instant": (0.05, 0.08),
    "gemini-live": (0.0, 0.0),
    "gpt-6.1-terra": (1.0, 5.0),
    "gpt-6-luna": (0.10, 0.50),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.10, 0.50),
    "grok-4.7": (2.0, 6.0),
    "grok-4.3": (1.25, 2.50),
    "mistral-large-latest": (0.70, 2.10),
    "mistral-small-latest": (0.15, 0.60),
    "deepseek-flash": (0.30, 1.20),
    "deepseek-v4-pro": (1.32, 3.96),
}

# Phase 11 §3d pricing rules — prompt-token / time-aware rate
# adjustments applied by rate_for() at record time. The rules are
# MULTIPLIERS on the base rate (or an explicit off-peak table for
# DeepSeek), so a caller-supplied rate via set_rate() is adjusted
# the same way instead of being replaced by a stale absolute.
#   xAI: a prompt at/above 200K tokens reprices the WHOLE request
#     at double (Grok 4.7 $2/$6 → $4/$12).
#   Claude Haiku: a prompt above 100K tokens steps 5× ($0.10/$0.50
#     → $0.50/$2.50).
#   DeepSeek: peak windows (Mon–Fri UTC 01:00–04:00 & 06:00–10:00)
#     bill the base (peak) rate; off-peak bills the map below.
#     The base rate is the peak rate, so a call whose time cannot
#     be determined records peak — overstate, never understate.
XAI_200K_THRESHOLD = 200_000
HAIKU_LONG_PROMPT_THRESHOLD = 100_000
HAIKU_LONG_PROMPT_MULTIPLIER = 5.0
XAI_LONG_PROMPT_MULTIPLIER = 2.0
DEEPSEEK_OFFPEAK_RATES: dict[str, tuple[float, float]] = {
    "deepseek-flash": (0.15, 0.60),
    "deepseek-v4-pro": (0.66, 1.98),
}

# Per-provider model attribution (Phase 11 §5): the turns table
# has no provider column, so monthly spend per provider is
# attributed by model prefix. A custom model id outside its
# provider's prefix still counts in the global monthly total, not
# here — spend_month_for_provider() says so, and the meter labels
# the figure an estimate for that reason.
_PROVIDER_MODEL_PREFIXES: dict[str, tuple[str, ...]] = {
    "openai": ("gpt-",),
    "claude": ("claude-",),
    "xai": ("grok-",),
    "mistral": ("mistral-",),
    "deepseek": ("deepseek-",),
    "groq": ("llama-",),
    "gemini": ("gemini-",),
}


def is_deepseek_peak(at: datetime | None = None) -> bool:
    """True when a moment falls in a DeepSeek peak window:
    Monday–Friday, UTC 01:00–04:00 or 06:00–10:00. ``at`` is a
    datetime (naive reads as UTC) or None (= now, UTC)."""
    moment = at if at is not None else datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    moment = moment.astimezone(timezone.utc)
    if moment.weekday() >= 5:  # Saturday / Sunday — no peak
        return False
    minutes = moment.hour * 60 + moment.minute
    return (60 <= minutes < 240) or (360 <= minutes < 600)

_BRAIN_CLOUD = ("live", "cloud_text")
_MEASUREMENTS = ("exact", "estimated")

# Field-check fix #2 (T7 #20): sticky record of cost rows
# lost to a ledger failure — same shape as the receipt degraded
# state (core/tool_receipts.py). A lost row means the cap totals
# undercount, so the loss must be visible (Activity feed marker,
# readable by the cap check) instead of swallowed by a bare
# `except: pass`. One record per brain ("live", "cloud_text",
# "local") — the Live hook noted its losses here first; C3-F6
# extends the same record to the local and cloud-text record
# sites. (The name keeps the original "live" — a test touches
# this dict directly.)
_LIVE_RECORD_FAILURES: dict[str, dict[str, Any]] = {}


def note_record_failure(brain: str, exc: BaseException) -> None:
    """Record one lost cost row for `brain`. Never raises: the
    note itself must not break the turn."""
    try:
        now = time.time()
        rec = _LIVE_RECORD_FAILURES.get(brain)
        if rec is None:
            rec = {"count": 0, "last_error": "", "first_at": now,
                   "last_at": now}
            _LIVE_RECORD_FAILURES[brain] = rec
        rec["count"] += 1
        rec["last_error"] = str(exc)[:200]
        rec["last_at"] = now
    except Exception:  # noqa: BLE001 - the note must never raise
        pass


def note_live_record_failure(exc: BaseException) -> None:
    """Record one lost Live cost row (field-check fix #2, T7 #20).
    Called by the Live cost hook when record_live_turn raises.
    Never raises: the note itself must not break the session."""
    note_record_failure("live", exc)


def live_record_degraded_state() -> dict[str, dict[str, Any]]:
    """A COPY of the sticky lost-cost-row record, keyed by
    brain ("live", "cloud_text", "local"). Empty when no cost
    row has ever been lost in this process — the Activity feed
    reads this, and the cap check can read it before trusting
    its totals."""
    return {kind: dict(rec)
            for kind, rec in _LIVE_RECORD_FAILURES.items()}


def reset_live_record_degraded() -> None:
    """Clear the sticky lost-Live-cost-row record. Tests only:
    production code never resets it (a lost row stays lost)."""
    _LIVE_RECORD_FAILURES.clear()


# Round-3 section C fix queue item 10 (C3-F6 follow-up): sticky
# record of cost-cap preflight failures — a cap check that could
# not read the ledger. Same shape as the lost-row record above,
# but a DIFFERENT fact, kept in its own dict so the two are never
# confused: no row was lost and nothing undercounted — the turn
# was REFUSED, so the totals are intact. The Activity feed renders
# this as its own marker ("Cost cap check unavailable"), never as
# a lost row. One record per brain ("cloud_text" today — the only
# brain with a preflight gate).
_PREFLIGHT_FAILURES: dict[str, dict[str, Any]] = {}


def note_preflight_failure(brain: str, exc: BaseException) -> None:
    """Record one failed cost-cap preflight for `brain`. Never
    raises: the note itself must not break the turn."""
    try:
        now = time.time()
        rec = _PREFLIGHT_FAILURES.get(brain)
        if rec is None:
            rec = {"count": 0, "last_error": "", "first_at": now,
                   "last_at": now}
            _PREFLIGHT_FAILURES[brain] = rec
        rec["count"] += 1
        rec["last_error"] = str(exc)[:200]
        rec["last_at"] = now
    except Exception:  # noqa: BLE001 - the note must never raise
        pass


def preflight_degraded_state() -> dict[str, dict[str, Any]]:
    """A COPY of the sticky failed-preflight record, keyed by
    brain ("cloud_text"). Empty when no cap check has ever failed
    to read the ledger in this process — the Activity feed reads
    this, and the user can see why cloud-text turns are paused."""
    return {kind: dict(rec)
            for kind, rec in _PREFLIGHT_FAILURES.items()}


def reset_preflight_degraded() -> None:
    """Clear the sticky failed-preflight record. Tests only:
    production code never resets it (a failed check stays
    failed until the ledger is repaired)."""
    _PREFLIGHT_FAILURES.clear()

_SCHEMA = """
CREATE TABLE IF NOT EXISTS turns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    day TEXT NOT NULL,
    month TEXT NOT NULL,
    brain TEXT NOT NULL,
    model TEXT NOT NULL,
    prompt_tokens INTEGER,
    completion_tokens INTEGER,
    measurement TEXT NOT NULL,
    rate_in_per_m REAL,
    rate_out_per_m REAL,
    rate_source TEXT NOT NULL,
    cost_usd REAL,
    provider TEXT
);
CREATE INDEX IF NOT EXISTS idx_turns_day_brain ON turns(day, brain);
CREATE INDEX IF NOT EXISTS idx_turns_month_brain ON turns(month, brain);
CREATE TRIGGER IF NOT EXISTS turns_no_update
BEFORE UPDATE ON turns BEGIN
    SELECT RAISE(ABORT, 'cost ledger is append-only');
END;
CREATE TRIGGER IF NOT EXISTS turns_no_delete
BEFORE DELETE ON turns BEGIN
    SELECT RAISE(ABORT, 'cost ledger is append-only');
END;
CREATE TABLE IF NOT EXISTS provider_first_use (
    provider TEXT PRIMARY KEY,
    warned_at TEXT NOT NULL,
    typical_day_usd REAL,
    assumption TEXT NOT NULL
);
-- Brain track Phase 2 (2a): persisted ledger settings, one
-- key/value row per setting. The daily cloud-turn cap lives
-- here (key "daily_cloud_requests") so the cap and the count
-- share one store and one file — a restart re-reads the row,
-- and refining the cap replaces the row, never code. Created
-- idempotently with the rest of the schema, so an existing
-- ledger gains the table on its next open.
CREATE TABLE IF NOT EXISTS ledger_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS pool_calls (
    day TEXT NOT NULL,
    provider TEXT NOT NULL,
    caller TEXT NOT NULL,
    n INTEGER NOT NULL,
    PRIMARY KEY (day, provider, caller)
);
"""

# Phase 18 §4a (D-CAP-5): the first-use warning's stated
# assumption — a typical day is 20 turns of 1,000 prompt
# tokens + 500 completion tokens. The assumption is shown next
# to the number, so the user can see what "typical" meant.
FIRST_USE_TURNS = 20
FIRST_USE_TOKENS_IN = 1000
FIRST_USE_TOKENS_OUT = 500

# Phase 18 §4a (D-CAP-3 limit): when a call's rate is unknown,
# the estimate is 0 — so a call one cent from the cap would
# otherwise sail through unpriced. This buffer is "one typical
# turn": at the most expensive known rate (Terra $1/$5) a
# 1k-in/0.5k-out turn costs ~$0.0035, so $0.01 covers it ~3x.
# A call whose known spend is within this of the cap does not
# go out unpriced (see preflight).
UNKNOWN_RATE_BUFFER_USD = 0.01


def estimate_tokens(text: str) -> int:
    """Chars/4 token heuristic for reconstructed counts.

    Deliberately crude and always labelled "estimated" by its
    callers — never presented as a provider count."""
    if not text:
        return 0
    return max(1, math.ceil(len(text) / 4))


def _clean_count(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value if 0 <= value <= 2**62 else None
    if isinstance(value, float):
        if not math.isfinite(value) or value < 0 \
                or value != int(value) or value > 2**62:
            return None
        return int(value)
    if isinstance(value, str):
        text = value.strip()
        if text.isdigit() and len(text) <= 18:
            return int(text)
    return None


def _clean_money(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        amount = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(amount) or amount < 0:
        return None
    return amount


def _valid_cap(value: Any) -> float | None:
    amount = _clean_money(value)
    return amount if amount is not None and amount > 0 else None


def _get(obj: Any, *names: str) -> Any:
    """One field off a dict or an object (SDK shapes vary)."""
    for name in names:
        if isinstance(obj, dict):
            if obj.get(name) is not None:
                return obj[name]
        else:
            value = getattr(obj, name, None)
            if value is not None:
                return value
    return None


def extract_usage(usage: Any) -> tuple[int | None, int | None, str]:
    """Token counts out of a provider usage payload.

    Accepts Groq/OpenAI ``usage`` dicts (prompt_tokens /
    completion_tokens), Anthropic ``usage`` dicts (input_tokens /
    output_tokens — Phase 11), Gemini ``usageMetadata`` dicts or
    objects (prompt_token_count / candidates_token_count /
    total_token_count), and Ollama chat dicts
    (prompt_eval_count / eval_count). Returns
    (prompt, completion, measurement); measurement is "exact"
    only when at least one real count was present, else the
    counts are None and measurement is "estimated" — the caller
    then fills estimates from text and keeps the label.
    Anthropic cache counts (cache_creation_input_tokens /
    cache_read_input_tokens) are NOT read: VYUK sends no
    cache-control breakpoints in v1, so no cache rows exist —
    the fact is recorded here rather than inventing savings.
    """
    if usage is None:
        return None, None, "estimated"
    prompt = _get(usage, "prompt_tokens", "prompt_token_count",
                  "prompt_eval_count", "input_tokens")
    completion = _get(usage, "completion_tokens",
                      "candidates_token_count", "eval_count",
                      "output_tokens")
    if prompt is None and completion is None:
        total = _get(usage, "total_tokens", "total_token_count")
        if total is None:
            return None, None, "estimated"
        # A total alone cannot be split honestly: keep both
        # counts NULL and let the caller estimate from text.
        return None, None, "estimated"
    prompt_i = _clean_count(prompt)
    completion_i = _clean_count(completion)
    if prompt_i is None and completion_i is None:
        return None, None, "estimated"
    return prompt_i, completion_i, "exact"


def _default_db_path() -> Path:
    """Ledger home: env override, else the app DATA_DIR, else a
    per-user local dir. Lazy (never at import) so importing
    this module never touches the tree or the config layer."""
    env = config_spec.env("VYUK_COST_LEDGER_PATH").strip()
    if env:
        return Path(env)
    try:
        from .config import DATA_DIR as _data_dir  # type: ignore

        return Path(_data_dir) / DEFAULT_DB_FILENAME
    except Exception:  # noqa: BLE001 — standalone use, no config
        return Path.home() / ".local" / "share" / "vyuk" / DEFAULT_DB_FILENAME


def _env_cap(name: str) -> float | None:
    raw = (config_spec.explicit(name) or "").strip()
    if not raw:
        return None
    try:
        value = float(raw)
    except ValueError:
        return None
    return value if math.isfinite(value) and value > 0 else None


def _env_request_budget() -> int | None:
    """VYUK_DAILY_CLOUD_REQUEST_BUDGET as a positive int, or
    None when unset / unparsable (the caller falls back to
    DEFAULT_DAILY_CLOUD_REQUESTS). Read straight from
    os.environ, not config_spec.explicit() — that helper
    raises KeyError for keys outside the config spec, and
    this advisory knob is deliberately not a config field
    (it is a developer-only override, never a persisted
    setting the UI offers, and a persisted setting wins)."""
    raw = (os.environ.get("VYUK_DAILY_CLOUD_REQUEST_BUDGET") or "").strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError:
        return None
    return value if value > 0 else None


class CostLedger:
    """Append-only per-turn cost ledger over one SQLite file."""

    def __init__(self, db_path: str | Path | None = None,
                 rates: dict[str, tuple[float, float]] | None = None,
                 daily_cap_usd: float | None = None,
                 monthly_cap_usd: float | None = None,
                 per_turn_cap_usd: float | None = None,
                 confirm_callback: Any = None,
                 daily_cloud_request_budget: int | None = None):
        self.db_path = Path(db_path) if db_path is not None \
            else _default_db_path()
        self._rates: dict[str, tuple[float, float]] = dict(DEFAULT_RATES)
        if rates:
            for _model, _pair in rates.items():
                _rin = _clean_money(_pair[0])
                _rout = _clean_money(_pair[1])
                if _rin is None or _rout is None:
                    raise ValueError(
                        "rates must be finite and not negative")
                self._rates[_model] = (_rin, _rout)
        self._rate_sources: dict[str, str] = {
            name: "default" for name in self._rates}
        if rates:
            for name in rates:
                self._rate_sources[name] = "caller"
        self.daily_cap_usd = self._checked_cap(
            daily_cap_usd, "daily_cap_usd")
        self.monthly_cap_usd = self._checked_cap(
            monthly_cap_usd, "monthly_cap_usd")
        self.per_turn_cap_usd = self._checked_cap(
            per_turn_cap_usd, "per_turn_cap_usd")
        # Commercial Phase 4: daily cloud-request budget
        # (requests, not dollars — see the module-level note on
        # DEFAULT_DAILY_CLOUD_REQUESTS). Brain track Phase 2
        # (2a): the resolution order is explicit constructor
        # of 50 (the provisional Phase 0 estimate). The persisted
        # read happens at the end of __init__ (below), once the
        # connection machinery exists — a fresh ledger that never
        # saved a setting simply keeps the default.
        self._explicit_daily_cloud_request_budget = (
            None if daily_cloud_request_budget is None
            else self._checked_budget(daily_cloud_request_budget))
        if daily_cloud_request_budget is not None:
            self.daily_cloud_request_budget = (
                self._explicit_daily_cloud_request_budget)
        else:
            self.daily_cloud_request_budget = (
                _env_request_budget() or DEFAULT_DAILY_CLOUD_REQUESTS)
        # Caller-owned yes/no prompt for post-cap cloud spend.
        # None = fail closed (no approval ever assumed).
        self.confirm_callback = confirm_callback
        self._warned_days: set[str] = set()
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None
        self._active_conn: sqlite3.Connection | None = None
        self._schema_ready = False
        self._is_memory = str(self.db_path) == ":memory:"
        # get_persisted_daily_cloud_requests: an unreadable
        # setting reads as unset and the default stands.
        if self._explicit_daily_cloud_request_budget is None:
            _persisted = self.get_persisted_daily_cloud_requests()
            if _persisted is not None:
                self.daily_cloud_request_budget = _persisted

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _checked_cap(value: Any, name: str) -> float | None:
        if value is None:
            return None
        cap = _valid_cap(value)
        if cap is None:
            raise ValueError(
                "%s must be a positive finite number or None" % name)
        return cap

    @staticmethod
    def _checked_budget(value: Any) -> int:
        if isinstance(value, bool):
            raise ValueError(
                "daily cloud cap must be a positive int")
        try:
            budget = int(value)
        except (TypeError, ValueError, OverflowError):
            raise ValueError(
                "daily cloud cap must be a positive int") from None
        if isinstance(value, float) and (
                not math.isfinite(value)
                or float(value) != float(budget)):
            raise ValueError("daily cloud cap must be a whole number")
        if budget <= 0:
            raise ValueError("daily cloud cap must be a positive int")
        return budget

    @classmethod
    def from_env(cls, db_path: str | Path | None = None,
                 confirm_callback: Any = None) -> "CostLedger":
        """Ledger configured from VYUK_COST_* env vars (the seam
        the client hooks use; unset caps mean uncapped)."""
        return cls(
            db_path=db_path,
            daily_cap_usd=_env_cap("VYUK_COST_DAILY_CAP_USD"),
            monthly_cap_usd=_env_cap("VYUK_COST_MONTHLY_CAP_USD"),
            per_turn_cap_usd=_env_cap("VYUK_COST_PER_TURN_CAP_USD"),
            confirm_callback=confirm_callback,
        )

    # -- rates ---------------------------------------------------

    def set_rate(self, model: str, rate_in_per_m: float,
                 rate_out_per_m: float) -> None:
        """Record a caller-supplied (price-sheet) rate for a model."""
        rate_in = _clean_money(rate_in_per_m)
        rate_out = _clean_money(rate_out_per_m)
        if rate_in is None or rate_out is None:
            raise ValueError("rates must be finite and not negative")
        self._rates[model] = (rate_in, rate_out)
        self._rate_sources[model] = "caller"

    def rate_for(self, model: str, prompt_tokens: int | None = None,
                 at: datetime | None = None
                 ) -> tuple[float, float, str]:
        """(input rate, output rate, source) for a model; unknown
        models fall back to (0, 0, "unknown") — cost NULL, never
        a fabricated rate. ``prompt_tokens`` + ``at`` apply the
        Phase 11 §3d rules: xAI ≥200K doubles, Haiku >100K steps
        5×, DeepSeek off-peak bills the off-peak map (peak bills
        the base rate; an undetermined time records peak)."""
        if model not in self._rates:
            return 0.0, 0.0, "unknown"
        rate_in, rate_out = self._rates[model]
        source = self._rate_sources.get(model, "default")
        if model.startswith("grok-") and prompt_tokens is not None \
                and prompt_tokens >= XAI_200K_THRESHOLD:
            return (rate_in * XAI_LONG_PROMPT_MULTIPLIER,
                    rate_out * XAI_LONG_PROMPT_MULTIPLIER, source)
        if model == "claude-haiku-5-5" and prompt_tokens is not None \
                and prompt_tokens > HAIKU_LONG_PROMPT_THRESHOLD:
            return (rate_in * HAIKU_LONG_PROMPT_MULTIPLIER,
                    rate_out * HAIKU_LONG_PROMPT_MULTIPLIER, source)
        if model.startswith("deepseek-"):
            offpeak = DEEPSEEK_OFFPEAK_RATES.get(model)
            if offpeak is not None and not is_deepseek_peak(at):
                return offpeak[0], offpeak[1], source
        return rate_in, rate_out, source

    # -- storage -------------------------------------------------

    def _open_connection(self) -> sqlite3.Connection:
        if not self._is_memory:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            need_schema = (not self._schema_ready
                           or not self.db_path.exists()
                           or self.db_path.stat().st_size == 0)
        else:
            need_schema = True
        conn = sqlite3.connect(
            str(self.db_path), check_same_thread=False, timeout=5.0)
        try:
            if need_schema:
                conn.executescript(_SCHEMA)
                conn.commit()
                self._schema_ready = True
            cols = {row[1] for row in conn.execute(
                "PRAGMA table_info(turns)")}
            if cols and "provider" not in cols:
                conn.execute(
                    "ALTER TABLE turns ADD COLUMN provider TEXT")
                conn.commit()
        except Exception:
            conn.close()
            raise
        return conn

    def _connect(self) -> sqlite3.Connection:
        with self._lock:
            if self._conn is None:
                self._conn = self._open_connection()
            return self._conn

    @contextmanager
    def _session_conn(self):
        """Thread-safe connection scope.

        Reuses any enclosing or persistent connection (e.g. `:memory:` or an
        explicit `_connect()`), otherwise opens a short-lived connection for
        the operation and closes it on exit so Windows file handles never leak.
        """
        with self._lock:
            if self._active_conn is not None:
                yield self._active_conn
                return
            if self._is_memory or self._conn is not None:
                conn = self._connect()
                self._active_conn = conn
                try:
                    yield conn
                finally:
                    self._active_conn = None
                return
            conn = self._open_connection()
            self._active_conn = conn
            try:
                yield conn
            finally:
                self._active_conn = None
                conn.close()

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None
            self._active_conn = None

    # -- recording ----------------------------------------------

    def record_turn(self, brain: str, model: str,
                    prompt_tokens: int | None = None,
                    completion_tokens: int | None = None,
                    measurement: str = "estimated",
                    cost_usd: float | None = None,
                    rate_in_per_m: float | None = None,
                    rate_out_per_m: float | None = None,
                    rate_source: str = "unknown",
                    ts: float | None = None,
                    provider: str | None = None,
                    pool_reserved: bool = False) -> int:
        """Append one turn row; returns its id. No update or
        delete path exists (the triggers enforce it too).

        Loophole batch 5 (#5): private mode suppresses the cost
        row — a private turn adds nothing to recorded spend, so
        the cap counts only recorded turns. Returns 0 (no row).
        The preflight before the turn still runs (the cap is
        checked against recorded spend, not against the private
        turn). A private shared-pool turn (Live, or cloud-text
        on a Gemini model) still notes the aggregate pool_calls
        count, mirroring the row predicate cloud_requests_day
        uses, so private use counts against the daily cap
        without recording the turn; BYOK cloud-text models
        never count, private or not."""
        if brain not in ("live", "cloud_text", "local"):
            raise ValueError(f"unknown brain: {brain!r}")
        if measurement not in _MEASUREMENTS:
            raise ValueError(f"unknown measurement: {measurement!r}")
        pid = str(provider or "").strip().lower() or None
        model_name = str(model or "")
        shared_pool = brain == "live" or (
            brain == "cloud_text" and (
                pid == "gemini" or (pid is None and (
                    model_name.strip().lower() == "gemini"
                    or model_name.strip().lower().startswith(
                        "gemini-")))))
        try:
            from .private_mode import private_mode_on
        except Exception:  # noqa: BLE001 — unreadable: not private
            private_mode_on = None
        if private_mode_on is not None and private_mode_on():
            if shared_pool and not pool_reserved:
                self._note_pool_call(brain, "gemini")
            return 0
        stamp = _clean_money(ts)
        if stamp is None:
            stamp = time.time()
        local = time.localtime(stamp)
        day = time.strftime("%Y-%m-%d", local)
        month = time.strftime("%Y-%m", local)
        with self._session_conn() as conn:
            cur = conn.execute(
                "INSERT INTO turns (ts, day, month, brain, model,"
                " prompt_tokens, completion_tokens, measurement,"
                " rate_in_per_m, rate_out_per_m, rate_source, cost_usd,"
                " provider)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (stamp, day, month, brain, model_name,
                 _clean_count(prompt_tokens),
                 _clean_count(completion_tokens), measurement,
                 _clean_money(rate_in_per_m),
                 _clean_money(rate_out_per_m), rate_source,
                 _clean_money(cost_usd), pid))
            if pool_reserved and shared_pool:
                conn.execute(
                    "UPDATE pool_calls SET n = MAX(n - 1, 0)"
                    " WHERE day = ? AND provider = 'gemini'"
                    " AND caller = 'cloud_text'",
                    (_pacific_today(stamp),))
            conn.commit()
            return int(cur.lastrowid)

    def record_from_usage(self, brain: str, model: str, usage: Any,
                          prompt_text: str = "",
                          completion_text: str = "",
                          provider: str | None = None,
                          at: datetime | None = None,
                          pool_reserved: bool = False) -> int:
        """Record a turn from a provider usage payload, or from
        text estimates when the provider gave no counts. The
        measurement label follows the payload, never the wish:
        no counts -> "estimated", even when the estimate looks
        precise. Local turns always cost 0. ``provider`` names
        who served the turn (Phase 11: the cloud-text record site
        passes it through); the row still carries only
        (brain, model) — the turns table has no provider column
        by design, and per-provider spend is attributed by model
        prefix (spend_month_for_provider). ``at`` is the call's
        moment for the DeepSeek peak rule (None = now)."""
        prompt, completion, measurement = extract_usage(usage)
        if measurement == "estimated":
            prompt = estimate_tokens(prompt_text) if prompt_text else None
            completion = estimate_tokens(completion_text) \
                if completion_text else None
        if brain == "local":
            return self.record_turn(
                brain, model, prompt, completion, measurement,
                cost_usd=0.0, rate_in_per_m=0.0, rate_out_per_m=0.0,
                rate_source="local", provider=provider)
        rate_in, rate_out, source = self.rate_for(
            model, prompt_tokens=prompt, at=at)
        if source == "unknown" or prompt is None and completion is None:
            cost = None
        else:
            cost = ((prompt or 0) * rate_in
                    + (completion or 0) * rate_out) / 1_000_000.0
        return self.record_turn(
            brain, model, prompt, completion, measurement,
            cost_usd=cost, rate_in_per_m=rate_in,
            rate_out_per_m=rate_out, rate_source=source,
            provider=provider, pool_reserved=pool_reserved)

    def record_live_turn(self, model: str, usage: Any = None) -> int:
        """A Live audio turn: exact only when the server sent
        usageMetadata; otherwise NULL tokens / NULL cost, labelled
        estimated — audio is billed per minute, and this ledger
        invents no per-minute rate."""
        prompt, completion, measurement = extract_usage(usage)
        if measurement == "estimated":
            return self.record_turn(
                "live", model, None, None, "estimated",
                cost_usd=None, rate_in_per_m=None,
                rate_out_per_m=None, rate_source="unknown",
                provider="gemini")
        rate_in, rate_out, source = self.rate_for(model)
        cost = ((prompt or 0) * rate_in
                + (completion or 0) * rate_out) / 1_000_000.0 \
            if source != "unknown" else None
        return self.record_turn(
            "live", model, prompt, completion, "exact",
            cost_usd=cost, rate_in_per_m=rate_in,
            rate_out_per_m=rate_out, rate_source=source,
            provider="gemini")

    # -- totals ---------------------------------------------------

    def spend_day(self, day: str | None = None) -> float:
        """Cloud spend (live + cloud_text) for one local day."""
        if day is None:
            day = time.strftime("%Y-%m-%d", time.localtime())
        with self._session_conn() as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(cost_usd), 0) FROM turns"
                " WHERE day = ? AND brain IN ('live', 'cloud_text')",
                (day,)).fetchone()
        return float(row[0])

    def spend_by_brain(self, day: str | None = None) -> list[dict[str, Any]]:
        """Cloud spend for one day, grouped by brain + model.

        RET-3: the Today surface's per-brain aggregates. Read-only
        (one SELECT, no write path touched). The filter matches
        spend_day() exactly — brain IN ('live', 'cloud_text') —
        so the rows always sum to spend_day(day); a brain with no
        turns that day simply has no row. `day` is an explicit
        "YYYY-MM-DD" (the caller computes the Asia/Kolkata day —
        the machine's localtime is UTC, so the no-arg default is
        the UTC day, not the digest's day). Returns a list of
        {brain, model, turns, cost_usd}, most expensive first.
        Never raises on a missing table (empty list)."""
        if day is None:
            day = time.strftime("%Y-%m-%d", time.localtime())
        with self._session_conn() as conn:
            try:
                rows = conn.execute(
                    "SELECT brain, model, COUNT(*),"
                    " COALESCE(SUM(cost_usd), 0) FROM turns"
                    " WHERE day = ? AND brain IN ('live', 'cloud_text')"
                    " GROUP BY brain, model"
                    " ORDER BY COALESCE(SUM(cost_usd), 0) DESC",
                    (day,)).fetchall()
            except Exception:  # noqa: BLE001 — a missing table reads as empty
                return []
        return [{"brain": b, "model": m, "turns": int(n),
                 "cost_usd": float(c)}
                for b, m, n, c in rows]

    def spend_month(self, month: str | None = None) -> float:
        """Cloud spend for one local month (YYYY-MM)."""
        if month is None:
            month = time.strftime("%Y-%m", time.localtime())
        with self._session_conn() as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(cost_usd), 0) FROM turns"
                " WHERE month = ? AND brain IN ('live', 'cloud_text')",
                (month,)).fetchone()
        return float(row[0])

    # -- first-use warning (Phase 18 §4a, D-CAP-5) -------------

    def first_use_warned(self, provider: str) -> bool:
        """True when the first-use warning for this provider
        has already been shown (and recorded). Never raises:
        an unreadable flag table reads as not warned, so the
        warning is shown again rather than silently skipped."""
        try:
            with self._session_conn() as conn:
                row = conn.execute(
                    "SELECT 1 FROM provider_first_use"
                    " WHERE provider = ?",
                    (str(provider or "").strip().lower(),)).fetchone()
            return row is not None
        except sqlite3.OperationalError:
            return False

    def mark_first_use_warned(self, provider: str,
                              typical_day_usd: float | None,
                              assumption: str) -> None:
        """Record that the first-use warning was shown for a
        provider. ``typical_day_usd`` is None when the price
        was unknown (the warning said so instead of a number).
        Idempotent: a second call for the same provider keeps
        the first row (the warning is shown once). Never
        raises: a failed write means the warning may show
        again, never that the sentence itself is lost."""
        pid = str(provider or "").strip().lower()
        if not pid:
            return
        try:
            with self._session_conn() as conn:
                conn.execute(
                    "INSERT OR IGNORE INTO provider_first_use"
                    " (provider, warned_at, typical_day_usd,"
                    " assumption) VALUES (?, ?, ?, ?)",
                    (pid, time.strftime("%Y-%m-%dT%H:%M:%S",
                                        time.localtime()),
                     typical_day_usd, assumption))
                conn.commit()
        except sqlite3.OperationalError:
            pass

    def first_use_warning(self, provider: str, model: str, *,
                          billable: bool,
                          display: str | None = None) -> str | None:
        """The D-CAP-5 first-use warning for a provider, or
        None when no warning is due. A warning is due exactly
        once per BILLABLE provider — free tiers (Gemini free,
        Groq free) cannot bill, so they never warn (the caller
        passes ``billable`` from the provider table's
        ``needs_cap``; this ledger names no providers). The
        sentence carries a typical-day cost computed from the
        ledger's rate for ``model`` (price table x FIRST_USE
        assumption, shown next to the number, ESTIMATE), or —
        when the model has no rate — a plain sentence saying
        the cost cannot be estimated yet. Either way the
        warning is recorded as shown (mark_first_use_warned):
        an unpriced provider warns once, and the price table
        is the fix, not a repeated nag. Returns None when the
        provider is not billable or was already warned."""
        pid = str(provider or "").strip().lower()
        if not billable or not pid or self.first_use_warned(pid):
            return None
        name = (display or pid).strip() or pid
        assumption = ("%d turns x %d tokens in / %d out"
                      % (FIRST_USE_TURNS, FIRST_USE_TOKENS_IN,
                         FIRST_USE_TOKENS_OUT))
        rate_in, rate_out, source = self.rate_for(model)
        if source == "unknown":
            sentence = (
                "A typical day with %s costs an unknown amount — "
                "its price isn't in the table yet, so set the cap "
                "with room. (%s — estimate.)" % (name, assumption))
            self.mark_first_use_warned(pid, None, assumption)
            return sentence
        typical = (FIRST_USE_TURNS * (FIRST_USE_TOKENS_IN * rate_in
                                       + FIRST_USE_TOKENS_OUT * rate_out)
                   / 1_000_000.0)
        if typical < 0.005:
            amount = "less than a cent"
        else:
            amount = "$%.2f" % typical
        sentence = (
            "A typical day of chatting costs about %s with %s "
            "(%s — estimate)." % (amount, name, assumption))
        self.mark_first_use_warned(pid, typical, assumption)
        return sentence
    def spend_month_for_provider(self, provider: str,
                                 month: str | None = None) -> float:
        """Cloud spend for one local month attributed to a
        provider, by model prefix (the turns table has no
        provider column). Unknown providers and models outside
        their provider's prefix read 0.0 here — they still count
        in the global spend_month(). The figure is an estimate
        for exactly that reason; the meter labels it so."""
        pid = str(provider or "").strip().lower()
        prefixes = _PROVIDER_MODEL_PREFIXES.get(pid)
        if not prefixes:
            return 0.0
        if month is None:
            month = time.strftime("%Y-%m", time.localtime())
        clauses = " OR ".join(
            "lower(model) LIKE ?" for _ in prefixes)
        params = [month, pid,
                  *["".join((p, "%")) for p in prefixes]]
        with self._session_conn() as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(cost_usd), 0) FROM turns"
                " WHERE month = ? AND brain IN ('live', 'cloud_text')"
                " AND (provider = ? OR (provider IS NULL"
                f" AND ({clauses})))",
                params).fetchone()
        return float(row[0])

    # -- persisted daily cloud-turn cap (Brain track Phase 2, 2a) --

    def get_persisted_daily_cloud_requests(self) -> int | None:
        """The persisted per-user daily cloud-turn cap from the
        ledger_settings table, or None when no setting was ever
        saved (the default of 50 then applies — see __init__).
        Never raises: an unreadable or malformed setting reads
        as unset, never breaks a turn or a start."""
        try:
            with self._session_conn() as conn:
                row = conn.execute(
                    "SELECT value FROM ledger_settings WHERE key = ?",
                    (LEDGER_SETTING_DAILY_CLOUD_REQUESTS,)).fetchone()
        except Exception:  # noqa: BLE001 — unset, never fatal
            return None
        if row is None:
            return None
        try:
            value = int(str(row[0]).strip())
        except (TypeError, ValueError):
            return None
        return value if value > 0 else None

    def set_daily_cloud_request_budget(self, value: int) -> int:
        """Persist the per-user daily cloud-turn cap (a positive
        int) in the ledger DB and return the EFFECTIVE budget
        after the write. The refinement path (Phase 0a pool +
        0b drain) replaces this row only — zero code churn. An
        explicit constructor argument still wins over the
        persisted value for THIS instance (see __init__); the
        developer-only env override does not. A fresh ledger
        reads the new value. Raises ValueError unless ``value`` is a
        positive int (a bool or a non-integral number is not a
        cap)."""
        if isinstance(value, bool):
            raise ValueError("daily cloud cap must be a positive int")
        try:
            budget = int(value)
        except (TypeError, ValueError):
            raise ValueError(
                "daily cloud cap must be a positive int") from None
        if isinstance(value, float) and float(value) != float(budget):
            raise ValueError("daily cloud cap must be a whole number")
        if budget <= 0:
            raise ValueError("daily cloud cap must be a positive int")
        with self._session_conn() as conn:
            conn.execute(
                "INSERT INTO ledger_settings (key, value)"
                " VALUES (?, ?)"
                " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (LEDGER_SETTING_DAILY_CLOUD_REQUESTS, str(budget)))
            conn.commit()
        if self._explicit_daily_cloud_request_budget is None:
            self.daily_cloud_request_budget = budget
        return int(self.daily_cloud_request_budget)

    # -- daily cloud-request count (Commercial Phase 4) --------

    def cloud_requests_day(self, day: str | None = None,
                           now: Any = None) -> int:
        """Shared-pool calls for one PACIFIC day: Live rows,
        pool cloud-text rows, and the aggregate pool_calls
        counter. BYOK cloud-text rows never count.
        The day is Google's free-tier day (America/Los_Angeles,
        midnight Pacific — Brain track Phase 2, D-BK-TZ), NOT the
        local day: rows are matched on their epoch timestamp
        against the Pacific day's bounds, so the USD spend
        columns (spend_day / preflight, which keep the local
        `day` column) are untouched — the Pacific change is
        scoped to this count. ``day`` is an explicit Pacific
        "YYYY-MM-DD" (None = today Pacific); ``now`` is the
        injectable clock tests pin (a datetime, or epoch seconds
        — naive datetimes read as UTC). A turn counts only once
        its row lands: a Live turn counts at turn end, a
        cloud-text turn when its call returns. A private-mode
        shared-pool turn (Live, or cloud-text on a Gemini
        model) writes no turn row, only the aggregate
        pool_calls count, so private use still counts against
        the shared pool without recording the turn.
        Local turns never count. Never raises on a missing table
        (0)."""
        try:
            if day is None:
                day = _pacific_today(now)
            start, end = _pacific_day_bounds(day)
        except Exception:  # noqa: BLE001 — a bad day counts 0
            return 0
        with self._session_conn() as conn:
            return self._cloud_requests_on_conn(conn, day, start, end)

    @staticmethod
    def _cloud_requests_on_conn(conn, day, start, end) -> int:
        total = 0
        try:
            row = conn.execute(
                "SELECT COUNT(*) FROM turns"
                " WHERE ts >= ? AND ts < ? AND (brain = 'live'"
                " OR (brain = 'cloud_text' AND (provider = 'gemini'"
                " OR (provider IS NULL AND (lower(model) = 'gemini'"
                " OR lower(model) LIKE 'gemini-%')))))",
                (start, end)).fetchone()
            total = int(row[0])
        except sqlite3.OperationalError:
            total = 0
        try:
            row = conn.execute(
                "SELECT COALESCE(SUM(n), 0) FROM pool_calls"
                " WHERE day = ? AND provider = 'gemini'",
                (day,)).fetchone()
            total += int(row[0])
        except sqlite3.OperationalError:
            pass
        return total

    def cloud_request_status(self, day: str | None = None,
                             now: Any = None,
                             billing_mode: str | None = None
                             ) -> dict[str, Any]:
        """Daily cloud-request status for one Pacific day.

        Returns {"requests_today", "budget", "fraction",
        "action", "warning"} with action "ok" | "warn" |
        "over": "warn" at >= 80% of the budget (WARN_FRACTION,
        the same ladder the USD caps use), "over" at/over
        100%. The warning is plain words and says the honest
        limit: the count sees THIS DEVICE only, not the shared
        pool — other devices and other VYUK users draw from
        the same allowance, so the cloud can run out sooner
        than this count suggests, and deleting the ledger file
        wipes the count.

        Brain track Phase 2 (2a): the status is now ENFORCED,
        not advisory — the Live session-start check, the
        cloud-text preflight gate, and the brain proxy's start
        gate all refuse cloud turns while the action is "over".
        The "over" warning IS the shared cap-hit sentence
        (core/brain/cloud_failure.cap_hit_message — the cap, the
        turns used, and the midnight-Pacific reset), plus the
        honest-limit note; the "warn" warning keeps the
        advisory count wording. Never raises.

        Brain track Phase 4 (4a-ii): ``billing_mode`` ("free" /
        "paid", None reads the VYUK_BILLING_MODE flag at call
        time) swaps the warnings' wording — once billing is on,
        the allowance is a paid quota, not a free allowance,
        and no warning may name the free tier. The cap-hit
        sentence itself never named the free tier, so only the
        honest-limit note and the "warn" wording change.
        """
        try:
            requests = self.cloud_requests_day(day, now=now)
            budget = int(self.daily_cloud_request_budget)
        except Exception:  # noqa: BLE001 — a broken count warns nothing
            return {"requests_today": 0,
                    "budget": DEFAULT_DAILY_CLOUD_REQUESTS,
                    "fraction": 0.0, "action": "ok", "warning": None}
        fraction = (requests / budget) if budget > 0 else float("inf")
        # Brain track Phase 4 (4a-ii): the billing-mode flag,
        # read at call time (lazy import: this module must not
        # pull the brain package in at import time).
        from .brain.cloud_failure import (  # noqa: PLC0415
            is_paid_billing as _is_paid_billing)
        _paid = _is_paid_billing(billing_mode)
        if _paid:
            shared_note = (
                "This count sees only this device — the cloud brain "
                "is a shared, limited allowance, not unlimited, "
                "and other VYUK users draw from the same allowance, "
                "so it can run out sooner.")
        else:
            shared_note = (
                "This count sees only this device — the cloud brain "
                "is a shared, limited free allowance, not unlimited, "
                "and other VYUK users draw from the same allowance, "
                "so it can run out sooner.")
        if fraction >= CAP_FRACTION:
            # The cap-hit sentence, shared verbatim (lazy import:
            # this module must not pull the brain package in at
            # import time); the honest-limit note follows it.
            from .brain.cloud_failure import (  # noqa: PLC0415
                cap_hit_message as _cap_hit_message)
            action, warning = "over", (
                "%s %s" % (_cap_hit_message(requests, budget),
                           shared_note))
        elif fraction >= WARN_FRACTION:
            if _paid:
                action, warning = "warn", (
                    "Cloud brain: %d of about %d cloud requests used "
                    "today on this device — the cloud allowance "
                    "is nearly used up. When it's gone, the on-device "
                    "brain takes over until it resets at midnight "
                    "Pacific. %s" % (requests, budget, shared_note))
            else:
                action, warning = "warn", (
                    "Cloud brain: %d of about %d cloud requests used "
                    "today on this device — the free cloud allowance "
                    "is nearly used up. When it's gone, the on-device "
                    "brain takes over until it resets at midnight "
                    "Pacific. %s" % (requests, budget, shared_note))
        else:
            action, warning = "ok", None
        return {"requests_today": requests, "budget": budget,
                "fraction": fraction, "action": action,
                "warning": warning}

    def _note_pool_call(self, caller: str, provider: str = "gemini",
                        now: Any = None) -> None:
        day = _pacific_today(now)
        with self._session_conn() as conn:
            conn.execute(
                "INSERT INTO pool_calls (day, provider, caller, n)"
                " VALUES (?, ?, ?, 1)"
                " ON CONFLICT(day, provider, caller)"
                " DO UPDATE SET n = n + 1",
                (day, str(provider or "gemini").strip().lower(),
                 str(caller or "unknown").strip().lower()))
            conn.commit()

    def pool_calls_day(self, day: str | None = None,
                       now: Any = None) -> dict[str, int]:
        if day is None:
            day = _pacific_today(now)
        try:
            with self._session_conn() as conn:
                rows = conn.execute(
                    "SELECT provider, caller, n FROM pool_calls"
                    " WHERE day = ?", (day,)).fetchall()
        except sqlite3.OperationalError:
            return {}
        return {f"{provider}:{caller}": int(n)
                for provider, caller, n in rows}

    def pool_call_gate(self, caller: str,
                       provider: str = "gemini",
                       now: Any = None,
                       count: bool = True) -> dict[str, Any]:
        pid = str(provider or "gemini").strip().lower()
        budget = self._checked_budget(
            self.daily_cloud_request_budget)
        if pid != "gemini":
            return {"allowed": True, "caller": caller,
                    "provider": provider,
                    "requests_today": self.cloud_requests_day(
                        now=now),
                    "budget": budget, "warning": None}
        if not count:
            status = self.cloud_request_status(now=now)
            if status.get("action") == "over":
                from .brain.cloud_failure import cap_hit_message
                return {"allowed": False, "caller": caller,
                        "provider": provider,
                        "requests_today": status.get(
                            "requests_today"),
                        "budget": status.get("budget"),
                        "warning": cap_hit_message(
                            status.get("requests_today"),
                            status.get("budget"))}
            return {"allowed": True, "caller": caller,
                    "provider": provider,
                    "requests_today": int(
                        status.get("requests_today") or 0),
                    "budget": status.get("budget"),
                    "warning": None}
        day = _pacific_today(now)
        start, end = _pacific_day_bounds(day)
        with self._session_conn() as conn:
            began = False
            if not conn.in_transaction:
                conn.execute("BEGIN IMMEDIATE")
                began = True
            try:
                requests = self._cloud_requests_on_conn(
                    conn, day, start, end)
                if requests >= budget:
                    if began:
                        conn.rollback()
                    from .brain.cloud_failure import cap_hit_message
                    return {"allowed": False, "caller": caller,
                            "provider": provider,
                            "requests_today": requests,
                            "budget": budget,
                            "warning": cap_hit_message(
                                requests, budget)}
                conn.execute(
                    "INSERT INTO pool_calls"
                    " (day, provider, caller, n)"
                    " VALUES (?, 'gemini', ?, 1)"
                    " ON CONFLICT(day, provider, caller)"
                    " DO UPDATE SET n = n + 1",
                    (day, str(caller or "unknown").strip().lower()))
                conn.commit()
            except Exception:
                if began and conn.in_transaction:
                    conn.rollback()
                raise
        return {"allowed": True, "caller": caller,
                "provider": provider,
                "requests_today": requests + 1,
                "budget": budget, "warning": None}

    def recent_turns(self, limit=20) -> list[dict[str, Any]]:
        """The newest turns, newest-first, as plain dicts — the
        read side the cost GUI and the unified activity feed
        (core/activity_feed) render. Empty when the ledger has
        no turns yet; never raises on a missing table."""
        try:
            count = int(limit)
        except (TypeError, ValueError):
            count = 20
        if count <= 0:
            return []
        with self._session_conn() as conn:
            try:
                rows = conn.execute(
                    "SELECT id, ts, day, month, brain, model,"
                    " prompt_tokens, completion_tokens, measurement,"
                    " rate_in_per_m, rate_out_per_m, rate_source,"
                    " cost_usd FROM turns ORDER BY id DESC LIMIT ?",
                    (count,)).fetchall()
            except sqlite3.OperationalError:
                return []
        return [{
            "id": r[0], "ts": r[1], "day": r[2], "month": r[3],
            "brain": r[4], "model": r[5],
            "prompt_tokens": r[6], "completion_tokens": r[7],
            "measurement": r[8], "rate_in_per_m": r[9],
            "rate_out_per_m": r[10], "rate_source": r[11],
            "cost_usd": r[12],
        } for r in rows]

    def summary(self) -> dict[str, Any]:
        """Spend + row counts, for display only (never leaves
        the machine through this module — it only returns it)."""
        with self._session_conn() as conn:
            rows = conn.execute(
                "SELECT brain, measurement, COUNT(*),"
                " COALESCE(SUM(cost_usd), 0) FROM turns"
                " GROUP BY brain, measurement").fetchall()
            spend_today = self.spend_day()
            spend_month = self.spend_month()
            request_status = self.cloud_request_status()
        return {
            "db_path": str(self.db_path),
            "spend_today_usd": spend_today,
            "spend_month_usd": spend_month,
            "daily_cap_usd": self.daily_cap_usd,
            "monthly_cap_usd": self.monthly_cap_usd,
            # Commercial Phase 4: advisory request count (new
            # keys only — existing readers are unaffected).
            "cloud_requests_today": request_status["requests_today"],
            "cloud_request_budget": request_status["budget"],
            "cloud_request_warning": request_status["warning"],
            "by_brain": [
                {"brain": b, "measurement": m, "turns": n, "cost_usd": c}
                for b, m, n, c in rows],
        }

    # -- pre-flight + ladder --------------------------------------

    def estimate_cost(self, model: str, prompt_tokens: int,
                      completion_tokens: int) -> tuple[float, dict[str, Any]]:
        """Pre-flight estimate for a planned cloud turn: (cost,
        rate snapshot). Snapshot records the rate source, so a
        placeholder rate is visible as one. The prompt-token
        count drives the Phase 11 §3d rules (xAI/Haiku steps);
        DeepSeek peak/off-peak uses the call's moment (now)."""
        prompt_tokens = _clean_count(prompt_tokens) or 0
        completion_tokens = _clean_count(completion_tokens) or 0
        rate_in, rate_out, source = self.rate_for(
            model, prompt_tokens=prompt_tokens)
        cost = (prompt_tokens * rate_in
                + completion_tokens * rate_out) / 1_000_000.0
        return cost, {
            "model": model,
            "rate_in_per_m": rate_in,
            "rate_out_per_m": rate_out,
            "rate_source": source,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
        }

    def preflight(self, brain: str, model: str,
                  prompt_tokens: int = 0,
                  completion_tokens: int = 0) -> dict[str, Any]:
        """The cap gate. Returns a dict with:

        * allowed (bool), action: "allow" | "warn" | "degrade" |
          "confirm" | "blocked"
        * degraded (bool): True once a cap is hit — the caller
          should route this turn to the cheap/local brain.
        * requires_confirm (bool): True at/over a cap for cloud
          brains — further cloud spend needs an explicit
          approval (see confirm_cloud_spend()).
        * warning (str | None), spend_today_usd,
          spend_month_usd, estimated_cost_usd, binding_cap_usd.

        Local brains bypass caps entirely (cost 0). With no
        caps configured this always allows — the default install
        is unchanged.
        """
        for _name in ("daily_cap_usd", "monthly_cap_usd",
                      "per_turn_cap_usd") if brain != "local" else ():
            _raw = getattr(self, _name)
            if _raw is not None and _valid_cap(_raw) is None:
                return {
                    "allowed": False, "action": "blocked",
                    "degraded": True, "requires_confirm": False,
                    "warning": ("Cost cap check: the %s setting is "
                                "not a positive amount, so cloud "
                                "spend is paused until it is fixed."
                                % _name),
                    "spend_today_usd": self.spend_day(),
                    "spend_month_usd": self.spend_month(),
                    "estimated_cost_usd": 0.0,
                    "binding_cap_usd": None,
                }
        with self._session_conn():
            if brain == "local":
                return {
                    "allowed": True, "action": "allow", "degraded": False,
                    "requires_confirm": False, "warning": None,
                    "spend_today_usd": self.spend_day(),
                    "spend_month_usd": self.spend_month(),
                    "estimated_cost_usd": 0.0, "binding_cap_usd": None,
                }
            est_cost, _snapshot = self.estimate_cost(
                model, prompt_tokens, completion_tokens)
            if self.per_turn_cap_usd is not None \
                    and est_cost > self.per_turn_cap_usd:
                return {
                    "allowed": False, "action": "blocked",
                    "degraded": True, "requires_confirm": False,
                    "warning": ("Estimated turn cost $%.4f exceeds the"
                                " per-turn cap $%.4f." % (
                                    est_cost, self.per_turn_cap_usd)),
                    "spend_today_usd": self.spend_day(),
                    "spend_month_usd": self.spend_month(),
                    "estimated_cost_usd": est_cost,
                    "binding_cap_usd": self.per_turn_cap_usd,
                }
            today = self.spend_day()
            month = self.spend_month()
        # The tighter of the two caps (by fraction of cap the
        # projected spend reaches) binds; daily wins ties (it
        # is the nearer wall).
        binding: float | None = None
        projected = today
        if self.daily_cap_usd is not None:
            binding = self.daily_cap_usd
            projected = today + est_cost
        if self.monthly_cap_usd is not None:
            monthly_fraction = (month + est_cost) / self.monthly_cap_usd
            daily_fraction = projected / binding if binding else 0.0
            if binding is None or monthly_fraction > daily_fraction:
                binding = self.monthly_cap_usd
                projected = month + est_cost
        if binding is None:
            return {
                "allowed": True, "action": "allow", "degraded": False,
                "requires_confirm": False, "warning": None,
                "spend_today_usd": today,
                "spend_month_usd": month,
                "estimated_cost_usd": est_cost,
                "binding_cap_usd": None,
            }
        # Phase 18 §4a (D-CAP-3 limit): an estimate is unknown
        # when the model has no rate — estimate_cost returns 0,
        # so `projected` is just the known spend. A call whose
        # known spend is within one typical turn
        # (UNKNOWN_RATE_BUFFER_USD) of the cap does not go out
        # unpriced: it is BLOCKED, not confirm — the user cannot
        # approve a price nobody knows.
        if _snapshot.get("rate_source") == "unknown" \
                and projected + UNKNOWN_RATE_BUFFER_USD >= binding:
            return {
                "allowed": False, "action": "blocked",
                "degraded": True, "requires_confirm": False,
                "warning": ("Cost cap check: the price for"
                            " %s is unknown, and $%.4f is"
                            " already spent against the"
                            " $%.4f cap — an unpriced call"
                            " does not go out this close"
                            " to the cap." % (
                                model, projected, binding)),
                "spend_today_usd": today,
                "spend_month_usd": month,
                "estimated_cost_usd": est_cost,
                "binding_cap_usd": binding,
            }
        fraction = projected / binding
        if fraction >= CAP_FRACTION:
            return {
                "allowed": False, "action": "confirm",
                "degraded": True, "requires_confirm": True,
                "warning": ("Cost cap reached: projected spend"
                            " $%.4f meets the $%.4f cap — further"
                            " cloud spend needs explicit"
                            " confirmation." % (projected, binding)),
                "spend_today_usd": today,
                "spend_month_usd": month,
                "estimated_cost_usd": est_cost,
                "binding_cap_usd": binding,
            }
        if fraction >= WARN_FRACTION:
            return {
                "allowed": True, "action": "warn",
                "degraded": False, "requires_confirm": False,
                "warning": ("Cost warning: projected spend $%.4f"
                            " is %.0f%% of the $%.4f cap."
                            % (projected, fraction * 100, binding)),
                "spend_today_usd": today,
                "spend_month_usd": month,
                "estimated_cost_usd": est_cost,
                "binding_cap_usd": binding,
            }
        return {
            "allowed": True, "action": "allow", "degraded": False,
            "requires_confirm": False, "warning": None,
            "spend_today_usd": today,
            "spend_month_usd": month,
            "estimated_cost_usd": est_cost,
            "binding_cap_usd": binding,
        }

    def confirm_cloud_spend(self, warning: str = "") -> bool:
        """FAIL-CLOSED approval for post-cap cloud spend: True
        ONLY when a caller-owned confirm callback was configured
        AND it returns truthy for this warning. No callback, no
        approval — the spend stays refused. Exceptions from the
        callback are also a refusal (never an assumed yes)."""
        if self.confirm_callback is None:
            return False
        try:
            return bool(self.confirm_callback(warning))
        except Exception:  # noqa: BLE001 — a broken prompt refuses
            return False


# -- thin hook helpers (the three clients call these) -----------

def _hook_ledger(db_path: str | Path | None = None) -> CostLedger:
    if db_path is not None:
        return CostLedger(db_path=db_path)
    return CostLedger.from_env()


def pool_call_gate(caller: str, provider: str = "gemini",
                   ledger: Any = None,
                   count: bool = True) -> dict[str, Any]:
    own = ledger is None
    led = ledger if ledger is not None else CostLedger.from_env()
    try:
        return led.pool_call_gate(caller, provider=provider,
                                  count=count)
    finally:
        if own:
            try:
                led.close()
            except Exception:
                pass


def record_cloud_text_usage(usage: Any, model: str,
                            prompt_text: str = "",
                            completion_text: str = "",
                            db_path: str | Path | None = None) -> int | None:
    """Cloud-text hook: one row per completed API call. Returns
    the row id, or None if recording itself failed (the ledger
    must never break a turn)."""
    try:
        ledger = _hook_ledger(db_path)
        row_id = ledger.record_from_usage(
            "cloud_text", model, usage, prompt_text, completion_text)
        ledger.close()
        return row_id
    except Exception as exc:  # noqa: BLE001
        note_record_failure("cloud_text", exc)
        return None


def record_live_usage(usage: Any, model: str,
                      db_path: str | Path | None = None) -> int | None:
    """Live hook: one row per completed Live turn. No
    usageMetadata -> an estimated row with NULL tokens/cost."""
    try:
        ledger = _hook_ledger(db_path)
        row_id = ledger.record_live_turn(model, usage)
        ledger.close()
        return row_id
    except Exception as exc:  # noqa: BLE001
        note_live_record_failure(exc)
        return None


def record_local_usage(usage: Any, model: str,
                       prompt_text: str = "",
                       completion_text: str = "",
                       db_path: str | Path | None = None) -> int | None:
    """Local hook: one zero-cost row per local turn."""
    try:
        ledger = _hook_ledger(db_path)
        row_id = ledger.record_from_usage(
            "local", model, usage, prompt_text, completion_text)
        ledger.close()
        return row_id
    except Exception as exc:  # noqa: BLE001
        note_record_failure("local", exc)
        return None
