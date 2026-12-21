# BrainSession mixin (B5 split): methods moved verbatim from
# core/brain/brain.py; called via self on the composed class.
#
# GAPS-22 (B-V5) — ownership, stated once, here: the proxy owns
# _inner except the borrowed Gemini singleton. Groq and local
# sessions are built fresh per start() and owned by the proxy;
# stop() stops the inner's connection and the companion holder.
# The Gemini module singleton (live_session) is BORROWED: stop()
# stops its connection, never destroys the module instance.
# _standby_inner is a never-started local session the proxy owns
# until it is installed or discarded (discarded through
# release_model(), never by attribute name).

import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import random
import threading
import time
from typing import Any, Callable
from .. import store_base
from ..config import config  # Phase 3 B2h: brain hub moved to core/brain/brain.py
from ..provider_identity import Engine, TEXT_PROVIDERS  # GAPS-22 (B-V3): engine identity
from .brain_helpers import _bump_epoch  # INTENTIONAL (brain split B5): helper moved out, imported where used
from .cloud_failure import (  # Brain track Phase 3: one shared failure classification
    AUTH_STATUS_MARKERS as _AUTH_STATUS_MARKERS,
    OFFLINE_FALLBACK_MESSAGE,
    PROVIDER_DOWN_MESSAGE,
    QUOTA_STATUS_MARKERS as _QUOTA_STATUS_MARKERS,
    SIGN_IN_EXPIRED_MESSAGE,
    cap_hit_message,
    classify_cloud_failure,
    default_offline_probe,
    is_auth_status_text,
    is_paid_billing as _is_paid_billing,
    is_quota_status_text,
)
from .engine_health import can_serve_configured  # GAPS-22 (B-V10): can_serve
from .engine_session import check_session_conforms  # GAPS-22 (B-V4): _bind check

try:
    from zoneinfo import ZoneInfo as _ZoneInfo
except Exception:  # noqa: BLE001 — zoneinfo/tzdata missing
    _ZoneInfo = None  # type: ignore[assignment]

# Commercial Phase 4 (2026-12-03): mid-session quota fallback.
# The plain-words sentence the user hears when the free cloud
# allowance runs out. It names the reset (midnight Pacific —
# Google's free-tier day boundary) and the consequence
# (on-device brain until then), and it is the SAME sentence in
# the FALLBACK status, the GUI's friendly fallback line, and
# the _fallback_reason the Settings truth line reads — one
# sentence, never three paraphrases that can drift.
QUOTA_FALLBACK_MESSAGE = (
    "the free cloud allowance is used up; on-device brain "
    "until it resets at midnight Pacific")

# Brain track Phase 4 (4a-ii): the paid-tier twin of the sentence
# above. Once billing is on for the project, the pool is a paid
# quota, not a free allowance — the sentence drops "free" and
# nothing else. The reset clause is unchanged: the day-block
# (cloud_quota_blocked.json, Pacific day) is the same mechanism
# on either tier, so the midnight-Pacific reset is still true.
# quota_fallback_message() picks between the two by the
# VYUK_BILLING_MODE flag; this constant is the free default's
# twin, never the default itself (existing tests pin
# QUOTA_FALLBACK_MESSAGE as the free sentence).
QUOTA_FALLBACK_MESSAGE_PAID = (
    "the cloud allowance is used up; on-device brain "
    "until it resets at midnight Pacific")

# Phase 18 §5b (N-1): the single-OAuth-client SPOF, as a
# fallback sentence. The free cloud brain signs in through
# VYUK's one Google app (project vyuk-515320); when that
# sign-in is dead — the client disabled, the token revoked —
# the cloud brain stops for everyone at once, and there is no
# $0 second client. The mitigation is the tiered fallback
# (local -> Gemini free -> BYOK): one plain sentence, no
# retry loop, no silent degradation. It is the SAME sentence
# in the FALLBACK status, the GUI's friendly fallback line,
# and the _fallback_reason the Settings truth line reads —
# one sentence, never three paraphrases that can drift (the
# QUOTA_FALLBACK_MESSAGE rule). The full disclosure is
# privacy_copy.FREE_CLOUD_NOT_GUARANTEED; this is the
# in-the-moment sentence when it happens.
AUTH_FALLBACK_MESSAGE = (
    "Google sign-in isn't available right now — using the "
    "local brain")

# Status-text markers for an auth refusal (a dead sign-in,
# not a missing one). The tuples and the classifiers live in
# core/brain/cloud_failure.py (Brain track Phase 3: one shared
# classification for the proxy, the GUI, and the diagnostic);
# these names stay here as aliases so existing importers
# (tests/test_phase18_accounts.py) keep working. Checked AFTER
# _is_quota_status: a quota body can contain the word "invalid",
# which an auth check would misread as a key problem.
# Deliberately NOT matched: bare "api key" (MISSING_API_KEY is
# no key configured, not a dead one — its fix is "add a key",
# not this sentence) and bare "invalid" (quota bodies contain
# it). A bare 401 / 403 with no wording is not matched either
# — the code alone in a status string is too weak; the tree's
# real auth statuses always carry wording (the Groq 401 names
# the key, the SDK names the grant).


def _is_auth_status(status: str) -> bool:
    """True when a status string is an auth refusal — the
    sign-in is dead (see _AUTH_STATUS_MARKERS). Pure string
    match — the proxy never sees the exception behind the
    status. Callers check quota FIRST (see above)."""
    return is_auth_status_text(status)

# Status-text markers for a quota / rate-limit refusal. The
# tuple and the classifier live in core/brain/cloud_failure.py
# (Brain track Phase 3: one shared classification); this name
# stays here as an alias so existing importers keep working.
# Mirrors the markers the GUI already keys on
# (gui/window_widgets_helpers._is_fatal_error /
# _friendly_error: "live_quota", "quota", "429",
# "resource_exhausted", "rate limit") and the classifier in
# core/voice/live_client_error_cost._is_quota_error, so the
# proxy, the GUI, and the diagnostic can never disagree about
# what counts as quota. Kept as a string list because the
# proxy only ever sees status STRINGS, never the exception
# _is_quota_error takes.

# Brain track Phase 3 (3a): the 429 backoff bounds. A quota
# refusal backs off a RANDOM delay in this window before the
# next cloud attempt — jittered so a fleet of restarts cannot
# synchronise into a retry stampede, bounded so the cloud is
# never shelved for longer than five minutes by a transient
# per-minute 429. The day-block file (cloud_quota_blocked.json)
# is the separate, longer memory: it stops same-day retry after
# a CONFIRMED day-exhaustion. The backoff is the minutes-scale
# throttle, and for BYOK providers — whose 429 is transient and
# who are never day-blocked — it is the only throttle. Bounds
# are stated here and in the report; tests assert sampled delays
# lie inside them and differ (jitter, not a fixed delay).
CLOUD_BACKOFF_MIN_SECONDS = 60.0
CLOUD_BACKOFF_MAX_SECONDS = 300.0

# File holding the Pacific date the cloud quota last ran out
# on, so a restart the same day does not retry the cloud
# only to hit the same 429 again. One JSON object:
# {"day": "YYYY-MM-DD", "providers": {"gemini": "YYYY-MM-DD",
# "groq": "YYYY-MM-DD"}}. The top-level "day" is the legacy
# shape (kept so old files still read); "providers" is the
# per-provider map (Phase 11). A stale date is inert (the
# start() gate compares it to today); a missing or corrupt
# file reads as "never blocked". Never leaves the machine.
# Wave 2 Track A (Phase 11): BYOK providers are deliberately
# NOT day-blocked — their 429 is a transient rate limit (minutes),
# not a free-tier day boundary, so a whole-day block would
# wrongly shelve a paid provider the user is paying for. The
# in-memory _quota_exhausted flag still stops retry loops
# within the session; only Gemini/Groq get a day block.
QUOTA_STATE_FILENAME = "cloud_quota_blocked.json"


def quota_fallback_message(provider=None, billing_mode=None) -> str:
    """The plain-words quota sentence for a provider. Gemini
    and Groq keep the pinned Commercial Phase 4 sentence (the
    free cloud allowance, midnight-Pacific reset — one sentence
    shared by the FALLBACK status, the GUI line, and the
    Settings truth line). A BYOK provider names itself and its
    transient rate limit instead: no day boundary is promised,
    because there isn't one.

    Brain track Phase 4 (4a-ii): once billing is on
    (VYUK_BILLING_MODE=paid, or an explicit billing_mode),
    the Gemini/Groq sentence is the paid twin
    (QUOTA_FALLBACK_MESSAGE_PAID) — the pool is a paid quota
    then, not a free allowance, and the wording must not name
    the free tier. The BYOK sentence never named the free tier,
    so the flag leaves it alone. ``billing_mode`` None reads
    the flag at call time, so flipping the env swaps the
    sentence with no code change."""
    from ..voice.cloud_text_helpers import (  # lazy: avoids a
        _provider_display, _provider_id)  # brain↔voice import cycle

    pid = _provider_id(provider) if provider else None
    if pid in (None, "gemini", "groq"):
        if _is_paid_billing(billing_mode):
            return QUOTA_FALLBACK_MESSAGE_PAID
        return QUOTA_FALLBACK_MESSAGE
    return (f"the {_provider_display(pid)} rate limit was hit; "
            "on-device brain for now — try again shortly")


def _pacific_today(now: datetime | None = None) -> str:
    """Today's date on Google's free-tier clock
    (America/Los_Angeles), as "YYYY-MM-DD". ``now`` is the
    seam tests use to pin a date; production passes None.
    Without zoneinfo/tzdata this falls back to fixed UTC-8
    (PST) — wrong by an hour at the PDT boundary, never by
    a day except in that hour, and documented as such."""
    moment = now
    if moment is not None and moment.tzinfo is not None:
        try:
            zone = _ZoneInfo("America/Los_Angeles") \
                if _ZoneInfo is not None else timezone(
                    timedelta(hours=-8))
        except Exception:  # noqa: BLE001
            zone = timezone(timedelta(hours=-8))
        moment = moment.astimezone(zone)
    if moment is None:
        if _ZoneInfo is not None:
            try:
                moment = datetime.now(_ZoneInfo("America/Los_Angeles"))
            except Exception:  # noqa: BLE001 — tzdata missing
                moment = None
        if moment is None:
            moment = datetime.now(timezone(timedelta(hours=-8)))
    return moment.date().isoformat()


def _is_quota_status(status: str) -> bool:
    """True when a status string is a quota / rate-limit
    refusal (see _QUOTA_STATUS_MARKERS). Pure string match —
    the proxy never sees the exception behind the status."""
    return is_quota_status_text(status)


def fallback_message_for_kind(kind, provider=None, requests=None,
                              budget=None, billing_mode=None):
    """The one shared classification -> sentence map (Brain
    track Phase 3, slice 3b): a failure kind names exactly one
    sentence, so the voice reply, the GUI fallback line, and
    the Settings truth line can never drift into paraphrases.

    * "quota" -> quota_fallback_message(provider) (the pool-empty
      sentence; a BYOK provider names its own transient limit).
      Brain track Phase 4 (4a-ii): ``billing_mode`` passes
      through to it — "paid" selects the paid twin, which
      never names the free tier. None reads the flag at call
      time.
    * "sign_in_expired" -> SIGN_IN_EXPIRED_MESSAGE, verbatim the
      live client's sentence — never the allowance sentence.
    * "auth" -> AUTH_FALLBACK_MESSAGE (the mid-session dead
      sign-in; Phase 18 pins this sentence).
    * "offline" -> OFFLINE_FALLBACK_MESSAGE, one plain line.
    * "cap_hit" -> cap_hit_message(requests, budget) (Brain
      track Phase 2, slice 2c): the per-user daily cap ran out
      — distinct from "quota" (the pool ran out for everyone).
      The counts come from the ledger; without them the
      sentence names no number.
    Unknown kind -> None (the caller uses its generic sentence).
    """
    if kind == "quota":
        return quota_fallback_message(provider,
                                      billing_mode=billing_mode)
    if kind == "sign_in_expired":
        return SIGN_IN_EXPIRED_MESSAGE
    if kind == "auth":
        return AUTH_FALLBACK_MESSAGE
    if kind == "offline":
        return OFFLINE_FALLBACK_MESSAGE
    if kind == "provider_down":
        return PROVIDER_DOWN_MESSAGE
    if kind == "cap_hit":
        return cap_hit_message(requests, budget)
    return None


def _quota_state_path() -> Path | None:
    """Default path of the quota-blocked-day file, or None
    when the data dir cannot be read (the in-memory flag
    still works for this process). Lazy + guarded: importing
    this module must never touch the tree."""
    try:
        from ..config import DATA_DIR as _data_dir

        return Path(_data_dir) / QUOTA_STATE_FILENAME
    except Exception:  # noqa: BLE001 — no path, memory only
        return None


_quota_state_lock = threading.Lock()


def _read_quota_blocked_day(
        state_path: str | Path | None = None,
        provider: str | None = None) -> str | None:
    """The Pacific date the cloud quota last ran out on, or
    None when no block is recorded. A missing file, a corrupt
    file, or a wrong-shaped value all read as None — a block
    must never be inferred from unreadable state. Never
    raises. ``state_path`` None means the default path;
    tests pass a tmp path. ``provider`` None reads the legacy
    top-level day; a provider reads its entry in the
    "providers" map, falling back to the legacy day for
    gemini/groq (old files recorded one day for both)."""
    try:
        with _quota_state_lock:
            return _read_quota_blocked_day_locked(
                state_path, provider)
    except Exception:  # noqa: BLE001
        return None


def _read_quota_blocked_day_locked(state_path, provider):
    try:
        path = Path(state_path) if state_path is not None \
            else _quota_state_path()
        if path is None or not path.exists():
            return None
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return None
        if provider is not None:
            providers = raw.get("providers")
            if isinstance(providers, dict):
                day = providers.get(provider)
                if isinstance(day, str):
                    return day
            if provider in ("gemini", "groq"):
                day = raw.get("day")
                return day if isinstance(day, str) else None
            return None
        day = raw.get("day") if isinstance(raw, dict) else None
        if isinstance(day, str) and len(day) == 10 \
                and day[4] == "-" and day[7] == "-":
            return day
        return None
    except Exception:  # noqa: BLE001 — unreadable state = no block
        return None


def _write_quota_blocked_day(
        day: str, state_path: str | Path | None = None,
        provider: str | None = None) -> bool:
    """Persist a quota-blocked Pacific date. Returns False
    when the write failed (the in-memory flag still covers
    this process). Never raises. ``provider`` None writes the
    legacy {"day": day} shape; a provider merges into the
    "providers" map (keeping "day" as the latest day across
    providers, so legacy readers still see a block)."""
    try:
        with _quota_state_lock:
            return _write_quota_blocked_day_locked(
                day, state_path, provider)
    except Exception:  # noqa: BLE001
        return False


def _write_quota_blocked_day_locked(day, state_path, provider):
    try:
        path = Path(state_path) if state_path is not None \
            else _quota_state_path()
        if path is None:
            return False
        if provider is None:
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                raw = {}
            if not isinstance(raw, dict):
                raw = {}
            old_day = raw.get("day")
            if not isinstance(old_day, str) or day > old_day:
                raw["day"] = day
            store_base.save_json_store(path, raw, expect=dict)
            return True
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 — corrupt file: start fresh
            raw = {}
        if not isinstance(raw, dict):
            raw = {}
        providers = raw.get("providers")
        if not isinstance(providers, dict):
            providers = {}
        providers[provider] = day
        raw["providers"] = providers
        old_day = raw.get("day")
        if not isinstance(old_day, str) or day > old_day:
            raw["day"] = day
        store_base.save_json_store(path, raw, expect=dict)
        return True
    except Exception:  # noqa: BLE001 — persistence is best-effort
        return False


class BrainSessionCoreMixin:
    _flag_lock = threading.RLock()
    _status_lock = threading.RLock()

    def __init__(self):
        # Same settable callback surface as GeminiLiveSession. The proxy
        # stores them; start() applies them to whichever inner session
        # the configured engine selects.
        self.on_status_change: Callable[[str], None] | None = None
        self.on_transcript: Callable[[str, str], None] | None = None
        # Chat UI (2026-11-16): per-chunk callback for the live
        # reply, forwarded to the inner like on_transcript.
        self.on_transcript_chunk: Callable[[str, str], None] | None = None
        self.on_audio_data: Callable[[bytes], None] | None = None
        self.on_tool_call: Callable[[str, dict[str, Any], Any], None] | None = None

        self._inner = None
        self._engine: Engine | None = None

        # v5.17 fallback bookkeeping: _forward_status records the
        # last inner status and whether this start ever saw a live
        # connection; stop() latches _stop_requested so a deliberate
        # stop mid-start never reads as a failed connect.
        self._last_status: str | None = None
        self._saw_connected = False
        self._stop_requested = False
        self._stop_gen = 0

        # N4 (v5.44): the ambient packet this session last held /
        # forwarded; refresh_ambient_context() compares against it.
        self._ambient_last: str | None = None
        # B2 (v5.44): the warm-standby local session, when one was
        # prepared during a slow cloud connect (see _start_cloud).
        self._standby_inner = None

        # Companion sessions (2026-11-05): the provider-blind holder
        # for the (Groq, local) pair — second-opinion brains now, the
        # Stage 1 free-form companion later. Created lazily on first
        # start(); None at rest. It never touches _inner, the fallback
        # state, or _standby_inner.
        self._companion_holder = None

        # Phase 1 (C03/C09): requested-vs-effective provider state.
        # _requested_provider is what the config asked for at the
        # last start(); _engine is what is actually serving (it
        # becomes "local" on a cloud→local fallback or a frozen
        # brain override). _fallback_reason is the plain-words
        # reason for that switch, or None when this session is
        # serving exactly what was requested. All three reset on
        # every start() — a new start is a new decision, and a
        # stale reason must never describe a fresh session.
        self._requested_provider: str | None = None
        self._fallback_reason: str | None = None
        self._frozen_override: bool = False

        # Commercial Phase 4 (2026-12-03): mid-session quota
        # state. _quota_exhausted is set the moment a cloud
        # inner emits a quota-classified status; _quota_exhausted_day
        # is the Pacific date it happened on (the reset boundary)
        # and _quota_exhausted_provider which provider it happened
        # to (Phase 11: a Groq 429 must never block a Gemini
        # start, or vice versa); _quota_fallback_done latches so
        # one quota drop falls back exactly once per start;
        # _quota_blocked_start marks a start that skipped the
        # cloud entirely because the quota already ran out today.
        # _quota_state_path is None for the default file, or an
        # injected path (tests). _quota_exhausted /
        # _quota_fallback_done reset on every start();
        # _quota_exhausted_day deliberately does NOT — it is the
        # cross-start memory that makes "retry cloud on the next
        # day's first turn" true.
        self._quota_exhausted: bool = False
        self._quota_exhausted_day: str | None = None
        self._quota_exhausted_provider: str | None = None
        self._quota_fallback_done: bool = False
        self._quota_blocked_start: bool = False
        self._quota_state_path: str | Path | None = None

        # Brain track Phase 2 (2a): the daily-cap start state.
        # _cap_hit_start marks a start that skipped the cloud
        # because the ledger's Pacific count is at the per-user
        # daily cap (the mirror of _quota_blocked_start for the
        # cap gate below); it resets per start, like the other
        # start flags. _cost_ledger_factory is the injectable
        # seam tests replace (default: CostLedger.from_env) so
        # no test ever touches the real ledger file.
        self._cap_hit_start: bool = False
        self._cost_ledger_factory = None

        # Brain track Phase 3 (3a): the 429 backoff state.
        # _cloud_backoff_until maps a provider id to the
        # monotonic deadline before which the cloud must not be
        # re-attempted (a jittered 60–300 s after a quota
        # refusal). It deliberately does NOT reset on start() —
        # it is the cross-start memory that makes "back off
        # before the next cloud attempt" true, like
        # _quota_exhausted_day. _cloud_backoff_start marks a
        # start that skipped the cloud because the backoff was
        # still running (the mirror of _quota_blocked_start for
        # the day-block gate). _backoff_clock / _backoff_random
        # are the injectable seams tests use so no test ever
        # sleeps on real time (defaults: time.monotonic /
        # random.uniform). _offline_probe is the zero-arg
        # offline seam (Brain track Phase 3, slice 3b): the
        # default really probes the Gemini API host; tests
        # replace it with a lambda and touch no network.
        self._cloud_backoff_until: dict[str, float] = {}
        self._cloud_backoff_start: bool = False
        self._backoff_clock = time.monotonic
        self._backoff_random = random.uniform
        self._offline_probe = default_offline_probe()

        # Phase 18 §5b (N-1): mid-session auth state, the
        # mirror of the quota state above. _auth_failed is set
        # the moment a cloud inner emits an auth-classified
        # status (a dead sign-in — invalid_grant, unauthenticated,
        # a 401/403 with auth wording); _auth_fallback_done
        # latches so one auth drop falls back exactly once per
        # start. Unlike quota there is NO day-blocked file: an
        # auth failure is a sign-in problem the user must fix
        # (re-sign-in), not a time-boxed limit — and the
        # invalid_grant path already deletes the dead token
        # (google_services_token._is_unrecoverable_refresh_error),
        # so a dead token cannot loop silently. Both reset on
        # every start(), like the quota flags.
        self._auth_failed: bool = False
        self._auth_fallback_done: bool = False

    @property
    def is_connected(self) -> bool:
        """Delegates to the active inner session; False before start()."""
        if self._inner is None:
            return False
        return self._inner.is_connected is True

    def has_native_frame_vision(self) -> bool:
        """Public seam for the GUI frame sink (Tier 2 Group B):
        True when the active session can take an image frame
        natively — a Gemini engine, or an inner session that
        declares native_frame_vision (the Groq brain). The GUI
        used to read the private _engine/_inner attributes for
        this; the determination lives here now, beside the
        engine identity it depends on."""
        # GAPS-22 (B-V3): a Gemini session is identified by its
        # engine attribute, never by its class name. (Engine is
        # a str enum, so "gemini" matches Engine.GEMINI.)
        inner = self._inner
        engine = str(self._engine or "").lower()
        native_vision = engine == "gemini" or (
            inner is not None
            and getattr(inner, "engine", None) == "gemini")
        if not native_vision and inner is not None and bool(
                getattr(inner, "native_frame_vision", False)):
            native_vision = True
        return native_vision

    @property
    def client(self):
        """The genai.Client for secondary Gemini tasks (session summary).

        Only the Gemini engine has one — the local brain returns None,
        which callers already treat as "summaries unavailable".
        """
        if self._inner is None or self._engine is Engine.LOCAL:
            return None
        return self._inner.client

    def make_summariser(self):
        """A prompt->text callable for session summaries (v5.45,
        B5), built from WHICHEVER engine is active, or None when
        no brain can summarise (no session yet, a lite session,
        or a local model that isn't loaded). core/session_summary
        consumes it; the window-close call site passes it instead
        of only ever having a Gemini client to offer.

        Gemini: wraps the genai client's generate_content with
        the configured Live model name. Groq: one chat
        completion through the session's own _chat_completion
        seam. Local builtin: the session's _llama_chat (only when
        the model is resident). Local Ollama: _ollama_chat."""
        inner = self._inner
        if inner is None or getattr(inner, "is_lite", False):
            return None
        if self._engine is Engine.GEMINI:
            client = getattr(inner, "client", None)
            if client is None:
                return None
            # GAPS-22 (B-V5): the model actually serving — the
            # connected model the session pinned at connect, not
            # the config pick (which may name a model the session
            # is no longer on). Falls back to config only when
            # the session has not connected yet.
            model_name = getattr(inner, "connected_model", None) or config.model_name

            def _gemini_summarise(prompt: str) -> str:
                from ..cost_ledger import pool_call_gate
                try:
                    gate = pool_call_gate("session_summary")
                except Exception:
                    return ""
                if not gate.get("allowed"):
                    return ""
                response = client.models.generate_content(
                    model=model_name, contents=prompt)
                return getattr(response, "text", "") or ""

            return _gemini_summarise
        if self._engine in TEXT_PROVIDERS:
            # Phase 11: any text provider summarises through the
            # session's own _chat_completion seam (parameterized).
            chat = getattr(inner, "_chat_completion", None)
            if not callable(chat):
                return None

            def _cloud_summarise(prompt: str) -> str:
                status, parsed = chat(
                    [{"role": "user", "content": prompt}])
                if status == 200 and isinstance(parsed, dict):
                    choices = parsed.get("choices") or []
                    if choices:
                        msg = choices[0].get("message") or {}
                        return str(msg.get("content") or "")
                return ""

            return _cloud_summarise
        # Local engine. B5: on the Lite tier the local model
        # never summarises (session_summary's skip) — say so here
        # by offering no summariser at all.
        try:
            from ..memory import session_summary as _ss  # Phase 3 B2h: brain hub moved to core/brain/brain.py

            if _ss.is_lite_tier():
                return None
        except Exception:  # noqa: BLE001
            pass
        if str(getattr(inner, "_backend", "builtin")).lower() == "ollama":
            ollama_chat = getattr(inner, "_ollama_chat", None)
            if not callable(ollama_chat):
                return None

            def _ollama_summarise(prompt: str) -> str:
                reply = ollama_chat(
                    [{"role": "user", "content": prompt}], [])
                msg = (reply or {}).get("message") or {}
                return str(msg.get("content") or "")

            return _ollama_summarise
        llama_chat = getattr(inner, "_llama_chat", None)
        if callable(llama_chat) and getattr(inner, "_llama", None) is not None:
            def _local_summarise(prompt: str) -> str:
                return str(llama_chat(
                    [{"role": "user", "content": prompt}]) or "")

            return _local_summarise
        return None

    def arm_start(self) -> int:
        with BrainSessionCoreMixin._flag_lock:
            return int(getattr(self, "_stop_gen", 0))

    def _stop_gen_now(self) -> int:
        with BrainSessionCoreMixin._flag_lock:
            return int(getattr(self, "_stop_gen", 0))

    def _emit_status(self, status: str) -> None:
        """Deliver a status to the GUI callback. A raising listener
        must never propagate into an inner session's notify path
        or a fallback decision — the status is best-effort, and
        every other callback-adjacent call in these mixins is
        already guarded the same way."""
        with BrainSessionCoreMixin._status_lock:
            if self.on_status_change is None:
                return
            try:
                self.on_status_change(status)
            except Exception:
                pass

    def _forward_status(self, status: str):
        with BrainSessionCoreMixin._status_lock:
            self._forward_status_locked(status)

    def _forward_status_locked(self, status: str):
        """Trampoline for inner-session statuses (v5.17).

        Records the status for the fallback decision and notes
        whether the inner session is connected at forward time.

        Commercial Phase 4: a quota-classified status from a
        CLOUD inner is also recorded as quota exhaustion
        (the Pacific date, in memory and on disk). A
        quota-looking status from the LOCAL inner (after a
        fallback) is not exhaustion — the local brain has no
        cloud allowance to run out of. Phase 18 §5b: an
        auth-classified status from a CLOUD inner is likewise
        recorded as a dead sign-in (_auth_failed) — the auth
        exception to the old rule, mirroring quota: retrying
        a dead client burns the auto-reconnect episode
        against it, so it falls back to local instead (see
        _auth_fallback_warranted). Quota is checked first —
        a quota body can contain the word "invalid". An
        auth-looking status from the LOCAL inner (after a
        fallback) is not a dead sign-in — the local brain has
        no cloud sign-in to lose. The old rule still stands
        for every other drop — a cloud session that connected
        and later drops on a network error is the GUI's
        auto-reconnect problem, never a fallback case."""
        quota_latched = False
        with BrainSessionCoreMixin._flag_lock:
            self._last_status = status
            inner = self._inner
            if inner is not None and getattr(
                    inner, "is_connected", False) is True:
                self._saw_connected = True
            if self._engine in (Engine.GEMINI, *TEXT_PROVIDERS) \
                    and _is_quota_status(status) \
                    and not self._quota_exhausted:
                self._quota_exhausted = True
                self._quota_exhausted_day = _pacific_today()
                self._quota_exhausted_provider = self._engine.value
                quota_latched = True
            if self._engine in (Engine.GEMINI, Engine.GROQ) \
                    and not _is_quota_status(status) \
                    and _is_auth_status(status) \
                    and not self._auth_failed:
                self._auth_failed = True
        if quota_latched:
            if self._engine in (Engine.GEMINI, Engine.GROQ):
                # Only the free-tier day boundary is persisted:
                # a BYOK 429 is transient (minutes), never a day.
                _write_quota_blocked_day(
                    self._quota_exhausted_day, self._quota_state_path,
                    provider=self._engine.value)
            # Brain track Phase 3 (3a): the same refusal starts
            # a jittered backoff before the next cloud attempt —
            # for Gemini/Groq alongside the day-block above, for
            # a BYOK provider as the ONLY throttle (no day-block
            # is ever written for them). Best-effort: the flags
            # above still hold if the backoff cannot be recorded.
            try:
                self.record_cloud_backoff(provider=self._engine.value)
            except Exception:  # noqa: BLE001 — backoff is best-effort
                pass
        if self.on_status_change is not None:
            try:
                self.on_status_change(status)
            except Exception:
                pass

    def _bind(self, inner):
        """Applies the proxy's callbacks to an inner session: the
        status callback goes through the trampoline (every engine,
        uniformly); the rest are applied directly, as always.

        GAPS-22 (B-V4): the inner must first conform to the
        EngineSession interface — a session missing a member
        fails here, with the member named, instead of later at
        a call site.
        """
        check_session_conforms(inner)
        with BrainSessionCoreMixin._flag_lock:
            self._inner = inner
        inner.on_status_change = self._forward_status
        inner.on_transcript = self.on_transcript
        # Chat UI (2026-11-16): the inner only carries the chunk
        # callback when it streams transcription (the Gemini live
        # session does; the local session does not) — set it only
        # where the attribute exists, so a conforming inner
        # without it is untouched.
        if hasattr(inner, "on_transcript_chunk"):
            inner.on_transcript_chunk = self.on_transcript_chunk
        inner.on_audio_data = self.on_audio_data
        inner.on_tool_call = self.on_tool_call

    def _build_local_inner(self):
        """Builds the local-engine session: ollama always gets a
        LocalLiveSession; the builtin backend gets one too when the
        brain GGUF has landed, and a LiteLiveSession (alive
        instantly on real tools, auto-upgrading) while the offline
        pack is still downloading."""
        backend = (config.local_backend or "builtin").strip().lower()
        if backend == "ollama":
            from ..voice.local_client import LocalLiveSession  # Phase 3 V1b: moved to core/voice/

            return LocalLiveSession()
        # v2.7 invisible brain: full session when the brain
        # has landed, lite session (which auto-upgrades) while
        # the offline pack is still downloading.
        from ..voice import local_assets  # Phase 3 B2h: brain hub moved to core/brain/brain.py; Phase 3 V2: local_assets moved to core/voice/

        if local_assets.brain_ready():
            from ..voice.local_client import LocalLiveSession  # Phase 3 V1b: moved to core/voice/

            return LocalLiveSession()
        from ..voice.lite_client import LiteLiveSession  # Phase 3 V1b: moved to core/voice/

        return LiteLiveSession()

    def _companion_cloud_allowed(self) -> bool:
        if getattr(self, "_frozen_override", False):
            return False
        if getattr(self, "_engine", None) == "local":
            return False
        if getattr(self, "_requested_provider", None) == "local":
            return False
        return True

    def _start_companion(self) -> None:
        """Start the companion-session holder alongside the primary.

        Best-effort: any failure (including a missing Groq key or
        a local model that cannot load) leaves the pair None and
        the second-opinion check OFF; it never breaks the primary
        start. The holder is created once and reused across
        restarts; its stop() (from BrainSession.stop()) resets it
        so a later start rebuilds the legs.
        """
        if not self._companion_cloud_allowed():
            return
        try:
            from . import companion_sessions as _cs
        except Exception:  # noqa: BLE001 — no holder, no pair
            return
        try:
            holder = getattr(self, "_companion_holder", None)
            if holder is None:
                holder = _cs.CompanionSessionHolder(
                    build_local_inner=self._build_local_inner)
                self._companion_holder = holder
            holder.start()
        except Exception:  # noqa: BLE001 — companion never breaks start
            pass

    def companion_pair(self):
        """(groq_session, local_session) when both companion legs
        are real and ready, else None. The TurnCoordinator
        construction site reads this; a None pair means the
        second-opinion check stays OFF. Never raises."""
        if not self._companion_cloud_allowed():
            return None
        try:
            holder = getattr(self, "_companion_holder", None)
            if holder is None:
                return None
            return holder.pair
        except Exception:  # noqa: BLE001 — no pair, check stays OFF
            return None

    def companion_missing_legs(self):
        """Which companion legs are missing, as plain words ([] when
        the pair is ready). Never raises."""
        if not self._companion_cloud_allowed():
            return ["cloud second opinion off on the on-device brain"]
        try:
            holder = getattr(self, "_companion_holder", None)
            if holder is None:
                return ["companion holder not started"]
            return holder.missing_legs()
        except Exception:  # noqa: BLE001 — holder unconsultable
            return ["companion holder not started"]

    def _fallback_warranted(self) -> bool:
        """The v5.17 fallback conditions, as a predicate (extracted
        v5.44 so the B2 standby can ask the same question BEFORE
        the cloud start returns): no stop requested, the cloud
        never connected during this start, and the inner does not
        still report connected."""
        if self._stop_requested or self._saw_connected:
            return False
        inner = self._inner
        if inner is not None and getattr(
                inner, "is_connected", False) is True:
            return False
        return True

    def _quota_fallback_warranted(self) -> bool:
        """Commercial Phase 4: the quota exception to the v5.17
        rule. A mid-session quota drop IS fallback-eligible even
        though the cloud DID connect during this start — the
        _saw_connected bar is deliberately not consulted here.
        Everything else still gates it: no stop requested, this
        start has not already fallen back on quota, quota
        exhaustion was actually recorded (a quota-classified
        status from the cloud inner), the proxy is still on a
        cloud engine, and the inner no longer reports connected
        (a quota refusal on a single turn while the session
        stays live is not a drop — the session keeps running).
        A non-quota drop (network, auth, model) never passes
        this predicate, so the old behaviour for those drops is
        unchanged: they stay the GUI's auto-reconnect problem."""
        if self._stop_requested:
            return False
        if self._quota_fallback_done:
            return False
        if not self._quota_exhausted:
            return False
        if self._engine is Engine.LOCAL:
            return False
        inner = self._inner
        if inner is not None and getattr(
                inner, "is_connected", False) is True:
            return False
        return True

    def _auth_fallback_warranted(self) -> bool:
        """Phase 18 §5b (N-1): the auth exception to the
        v5.17 rule, mirroring _quota_fallback_warranted line
        for line. A mid-session auth drop IS fallback-eligible
        even though the cloud DID connect during this start —
        the _saw_connected bar is deliberately not consulted
        here. Everything else still gates it: no stop
        requested, this start has not already fallen back on
        auth, a dead sign-in was actually recorded (an
        auth-classified status from the cloud inner — see
        _forward_status), the proxy is still on a cloud
        engine, and the inner no longer reports connected (an
        auth refusal on a single turn while the session stays
        live is not a drop — the session keeps running). A
        missing key is NOT auth for this predicate (see
        _is_auth_status): MISSING_API_KEY means no key was
        ever configured, and its fix is "add a key", not this
        fallback's sentence."""
        if self._stop_requested:
            return False
        if self._auth_fallback_done:
            return False
        if not self._auth_failed:
            return False
        if self._engine is Engine.LOCAL:
            return False
        inner = self._inner
        if inner is not None and getattr(
                inner, "is_connected", False) is True:
            return False
        return True

    def record_cloud_backoff(self, provider=None, now=None,
                             rand=None) -> float:
        """Start a jittered backoff for ``provider`` after a
        quota refusal (Brain track Phase 3, slice 3a). The delay
        is uniform in [CLOUD_BACKOFF_MIN_SECONDS,
        CLOUD_BACKOFF_MAX_SECONDS] (60–300 s) — random, never a
        fixed delay — and is clamped into the bounds even when
        the injected random source misbehaves, so the bound is
        a promise, not a hope. Returns the delay in seconds.
        ``now`` / ``rand`` are the injectable seams (tests pass
        a fake clock / fake random); production uses the
        instance's _backoff_clock / _backoff_random. Never
        raises for a bad provider (falls back to "gemini")."""
        try:
            pid = provider
            if pid is None:
                engine = self._engine
                pid = engine.value if engine is not None else "gemini"
            pid = str(pid)
        except Exception:  # noqa: BLE001 — a bad provider never breaks the backoff
            pid = "gemini"
        rng = rand if rand is not None else self._backoff_random
        try:
            delay = float(rng(CLOUD_BACKOFF_MIN_SECONDS,
                              CLOUD_BACKOFF_MAX_SECONDS))
        except Exception:  # noqa: BLE001 — a broken random source still backs off
            delay = CLOUD_BACKOFF_MAX_SECONDS
        if delay != delay or abs(delay) == float("inf"):
            delay = CLOUD_BACKOFF_MAX_SECONDS
        delay = min(max(delay, CLOUD_BACKOFF_MIN_SECONDS),
                    CLOUD_BACKOFF_MAX_SECONDS)
        try:
            moment = float(
                now if now is not None else self._backoff_clock())
        except Exception:  # noqa: BLE001 — a broken clock reads as now
            moment = float("nan")
        if moment != moment or abs(moment) == float("inf"):
            moment = time.time()
        with BrainSessionCoreMixin._flag_lock:
            self._cloud_backoff_until[pid] = moment + delay
        return delay

    def cloud_backoff_remaining(self, provider=None, now=None) -> float:
        """Seconds left on ``provider``'s backoff, or 0.0 when
        none is running / it has expired. Never raises."""
        try:
            pid = provider
            if pid is None:
                engine = self._engine
                pid = engine.value if engine is not None else "gemini"
            with BrainSessionCoreMixin._flag_lock:
                until = self._cloud_backoff_until.get(str(pid))
            if until is None:
                return 0.0
            moment = now if now is not None else self._backoff_clock()
            remaining = float(until) - float(moment)
            if remaining != remaining or abs(remaining) == float("inf"):
                return 0.0
            return min(max(0.0, remaining),
                       CLOUD_BACKOFF_MAX_SECONDS)
        except Exception:  # noqa: BLE001 — unreadable backoff: no backoff
            return 0.0

    def _cloud_backoff_active(self, provider=None, now=None) -> bool:
        """True while ``provider``'s backoff is still running —
        the start() gate's predicate, split out so tests can
        prove it without driving a whole start()."""
        return self.cloud_backoff_remaining(provider, now) > 0

    def _cloud_quota_blocked_today(self, provider=None) -> bool:
        """True when the cloud quota already ran out today
        (Pacific date) — so this start must not attempt the
        cloud at all, and must retry it on the next day's
        first turn instead. The persisted file wins over the
        in-memory date (it survives a restart); the in-memory
        date covers a write that failed. Never raises.
        ``provider`` None reads the legacy shared day (the
        pinned behaviour); a provider reads its own entry.
        BYOK providers never day-block (their 429 is
        transient), so this reads False for them."""
        try:
            if provider is None:
                # The provider that actually exhausted wins over
                # the current engine: after a quota fallback the
                # engine is LOCAL, but the block belongs to the
                # cloud provider that ran out.
                provider = self._quota_exhausted_provider
            if provider is None and self._engine is not None \
                    and self._engine is not Engine.LOCAL:
                provider = self._engine.value
            if provider is not None and provider not in ("gemini", "groq"):
                # BYOK providers never day-block (their 429 is
                # transient) — no file entry can block them.
                return False
            blocked = _read_quota_blocked_day(self._quota_state_path,
                                              provider=provider)
            if blocked is None:
                # The in-memory day covers only the provider it
                # happened to (or a legacy unset provider, which
                # old tests set directly without one).
                if self._quota_exhausted_provider is None \
                        or self._quota_exhausted_provider == provider:
                    blocked = self._quota_exhausted_day
            if blocked is None:
                return False
            return blocked == _pacific_today()
        except Exception:  # noqa: BLE001 — unreadable state: retry
            return False

    def _daily_cap_status(self) -> tuple[bool, int | None, int | None]:
        """(hit, requests_today, budget) for the per-user daily
        cloud-turn cap, from the cost ledger — the start() cap
        gate's predicate, split out so tests can prove it
        without driving a whole start(). The ledger comes from
        the _cost_ledger_factory seam (tests) or
        CostLedger.from_env (production); a ledger the factory
        hands over is the caller's to close — only a ledger this
        method built is closed here. An unreadable ledger reads
        as (False, None, None): "not capped" — the gate is
        advisory, and the inner gates (Live session-start check,
        cloud-text preflight) fail closed instead. Never raises.
        """
        own_ledger = self._cost_ledger_factory is None
        ledger = None
        try:
            if own_ledger:
                from ..cost_ledger import CostLedger as _CostLedger

                ledger = _CostLedger.from_env()
            else:
                ledger = self._cost_ledger_factory()
            status = ledger.cloud_request_status()
            return (status.get("action") == "over",
                    status.get("requests_today"),
                    status.get("budget"))
        except Exception:  # noqa: BLE001 — unreadable: not capped
            return (False, None, None)
        finally:
            if own_ledger and ledger is not None:
                try:
                    ledger.close()
                except Exception:  # noqa: BLE001 — close is best-effort
                    pass

    @staticmethod
    def _preload_local_session(session) -> None:
        """The preload-only step of the B2 warm standby (sync —
        executor only): load the local brain's model WITHOUT
        starting the session — no mic, no audio, no speech, no
        statuses (the standby's callbacks are never bound, so
        even a load that wanted to announce itself has nowhere
        user-visible to go). Uses the session's own exposed
        preload seam when it has one (LocalLiveSession.
        preload_model_only), else its model loader directly.
        A lite session has no model to load — it IS instant — so
        for it this is a deliberate no-op."""
        loader = getattr(session, "preload_model_only", None)
        if callable(loader):
            try:
                loader()
            except Exception:  # noqa: BLE001 — standby is best-effort
                pass
            return
        ensure = getattr(session, "_ensure_llama", None)
        if callable(ensure):
            try:
                ensure()
            except Exception:  # noqa: BLE001 — standby is best-effort
                pass

    def _discard_standby(self, standby_task: asyncio.Task) -> None:
        """Discard a standby task (Phase 4, C04). Never raises
        and never breaks the start it runs inside.

        - Task still pending: cancel the WAITER (shielded, so
          the shared load is untouched) and ABANDON the shared
          load: when it completes, its result is released
          instead of handed to anyone.
        - Task already done with a session: release that
          session directly (its model refs are dropped).
        - Task done cancelled/failed: nothing to release."""
        try:
            if not standby_task.done():
                standby_task.cancel()
                try:
                    from .. import standby_loads as _standby_mod  # Phase 3 B2h: brain hub moved to core/brain/brain.py
                    _standby_mod.default_coalescer.abandon(
                        self._standby_model_id(),
                        release=self._release_standby_session)
                except Exception:  # noqa: BLE001 — abandon is
                    pass  # best-effort; the waiter is cancelled
            elif not standby_task.cancelled():
                try:
                    session = standby_task.result()
                except Exception:  # noqa: BLE001 — failed standby
                    session = None
                if session is not None:
                    self._release_standby_session(session)
        except Exception:  # noqa: BLE001 — discard never breaks
            pass  # start (including its CancelledError handler)

    @staticmethod
    def _release_standby_session(session) -> None:
        """Best-effort release of a NEVER-STARTED standby
        session (Phase 4, C04): drop its model refs and
        collect. Only ever called on discarded standby
        sessions — never on an installed or live session,
        which would break it. Never raises.

        GAPS-22 (B-V6): the session drops its own models
        through release_model() — the drop knowledge lives
        with the session, not in an attribute-name loop here.
        """
        try:
            if session is None:
                return
            release = getattr(session, "release_model", None)
            if callable(release):
                release()
            else:  # pragma: no cover — every session has release_model
                import gc as _gc

                _gc.collect()
        except Exception:  # noqa: BLE001 — release never raises
            pass

    async def _maybe_fallback_to_local(self, audio_manager,
                                       prepared=None):
        """One-level cloud→local fallback (v5.17), called after a
        cloud start() RETURNS. Fires only when the cloud session
        never connected during that start: a stop() requested
        mid-start, a session that connected at any point (its later
        drop belongs to the GUI's auto-reconnect), or an inner that
        still reports connected all suppress it — and the local
        session started here is never itself fallback-eligible.

        Commercial Phase 4: the quota exception — a
        quota-classified mid-session drop fires this too, even
        though the cloud connected (see
        _quota_fallback_warranted). The reason is then the
        plain-words quota sentence, not the raw error, and the
        fallback latches for this start so one drop falls back
        exactly once. A quota drop never auto-reconnects: the
        GUI already treats quota as fatal for reconnect
        (_is_fatal_error), and this is the brain side of the
        same rule — switch to local, say so plainly, and do
        not retry the cloud until the next day's first turn
        (the blocked-day gate in start()).

        Phase 18 §5b: the auth exception, mirroring quota —
        an auth-classified mid-session drop (a dead sign-in)
        fires this too (see _auth_fallback_warranted), with
        the plain-words auth sentence, latching once per
        start. An auth drop never auto-reconnects either:
        the GUI treats the OAuth auth markers as fatal
        (_is_fatal_error), and this is the brain side of the
        same rule — switch to local, say so plainly, and do
        not retry the dead client. A start-time auth failure
        (the cloud never connected) fires through the plain
        v5.17 branch, but its reason is the same plain
        sentence, never the raw error.

        v5.44 (B2): `prepared` is the warm-standby session when
        one was pre-loaded during the cloud connect — it is
        started as-is (model already resident, so the switch is
        instant); without one, the session is built fresh, the
        pre-B2 behaviour."""
        with BrainSessionCoreMixin._flag_lock:
            _gen_at_fallback = int(getattr(self, "_stop_gen", 0))
            quota = self._quota_fallback_warranted()
            auth = self._auth_fallback_warranted()
            if not quota and not auth \
                    and not self._fallback_warranted():
                return
            if quota:
                self._quota_fallback_done = True
            elif auth:
                self._auth_fallback_done = True
        if quota:
            reason = quota_fallback_message(
                self._engine.value if self._engine else None)
            # The blocked day is normally recorded already by
            # _forward_status when the quota status arrived;
            # make sure it is persisted even when the flag was
            # set by a caller that bypassed the trampoline.
            # Only Gemini/Groq persist a day block (Phase 11).
            if self._engine in (Engine.GEMINI, Engine.GROQ):
                if self._quota_exhausted_day is not None:
                    _write_quota_blocked_day(
                        self._quota_exhausted_day, self._quota_state_path,
                        provider=self._engine.value)
                else:
                    self._quota_exhausted_day = _pacific_today()
                    self._quota_exhausted_provider = self._engine.value
                    _write_quota_blocked_day(
                        self._quota_exhausted_day, self._quota_state_path,
                        provider=self._engine.value)
        elif auth:
            reason = AUTH_FALLBACK_MESSAGE
        else:
            last = self._last_status if isinstance(
                self._last_status, str) else ""
            # Brain track Phase 3 (3b): a start-time failure is
            # named by the one shared classification, never by a
            # local paraphrase — quota, expired sign-in, dead
            # sign-in, and confirmed-offline each get their own
            # sentence (fallback_message_for_kind). A dead
            # sign-in that failed the cloud start gets the plain
            # sentence, never the raw error — the raw text names
            # SDK internals (a grant, a code) the user cannot
            # act on. An expired sign-in gets SIGN_IN_EXPIRED,
            # verbatim — never the allowance sentence. A
            # network-looking failure is only named offline when
            # the probe confirms the PC cannot reach Google
            # (classify_cloud_failure); otherwise it falls
            # through to the generic sentence below.
            _kind = classify_cloud_failure(
                last,
                offline_probe=getattr(self, "_offline_probe", None))
            if _kind is not None:
                reason = fallback_message_for_kind(
                    _kind,
                    self._engine.value if self._engine else None)
            elif isinstance(last, str) and last.startswith("ERROR:"):
                reason = " ".join(
                    last[len("ERROR:"):].split())[:200]
            elif last == "MISSING_API_KEY":
                reason = last
            else:
                reason = ""
            if not reason:
                reason = "the cloud brain didn't connect"
        # Phase 1 (C03): record the switch durably on the proxy,
        # not just in the transient FALLBACK status string — the
        # GUI truth line and provider_status() read this, so the
        # requested-vs-effective gap survives past the notice.
        self._fallback_reason = reason
        self._emit_status(f"FALLBACK: {reason}")
        if self._stop_gen_now() != _gen_at_fallback:
            return
        try:
            local_inner = prepared if prepared is not None \
                else self._build_local_inner()
            with BrainSessionCoreMixin._flag_lock:
                if int(getattr(self, "_stop_gen", 0)) != _gen_at_fallback:
                    return
                _bump_epoch("brain fallback — session swap")  # v5.48 (item 20)
                self._bind(local_inner)
                self._engine = Engine.LOCAL
        except Exception as exc:  # noqa: BLE001 — both brains failed, say so
            detail = " ".join(str(exc).split())[:200]
            self._fallback_reason = (
                "the cloud brain didn't connect and the on-device "
                "fallback didn't either")
            self._emit_status(
                f"ERROR: The cloud brain didn't connect ({reason}); "
                f"the on-device fallback didn't either ({detail}).")
            return
        # Reset the trampoline's memory so the local session's own
        # last status is readable afterwards (the cloud's is saved
        # in `reason` above).
        self._last_status = None
        self._saw_connected = False
        if self._stop_gen_now() != _gen_at_fallback:
            if self._inner is local_inner:
                try:
                    local_inner.stop()
                except Exception:  # noqa: BLE001
                    pass
            return
        try:
            await local_inner.start(audio_manager)
        except Exception as exc:  # noqa: BLE001 — a raising local fallback emits the both-failed error, never propagates
            self._fallback_reason = (
                "the cloud brain didn't connect and the on-device "
                "fallback didn't either")
            detail = " ".join(str(exc).split())[:200]
            self._emit_status(
                f"ERROR: The cloud brain didn't connect ({reason}); "
                f"the on-device fallback didn't either ({detail}).")
            return
        # v5.26: when BOTH brains fail, say so — both of them. The
        # local session has already emitted its own ERROR (that is
        # what the GUI is showing), but on its own it reads as if
        # the local brain simply broke, when the truth is a chain:
        # the cloud failed first and the fallback failed second.
        # Aayur's field read of exactly this shape was "the local
        # AI and the Gemini key are colliding". A connected fallback
        # (incl. the lite session) never reaches this; a deliberate
        # stop never does either.
        if (self._stop_gen_now() != _gen_at_fallback
                and self._inner is local_inner):
            try:
                local_inner.stop()
            except Exception:  # noqa: BLE001
                pass
            return
        if self._stop_requested:
            return
        if getattr(local_inner, "is_connected", False) is True \
                or getattr(self, "_saw_connected", False):
            return
        local_last = self._last_status or ""
        if not isinstance(local_last, str):
            local_last = ""
        local_reason = ""
        if local_last.startswith("ERROR:"):
            local_reason = " ".join(
                local_last[len("ERROR:"):].split())[:200]
        self._fallback_reason = (
            "the cloud brain didn't connect and the on-device "
            "fallback didn't either")
        detail = f" ({local_reason})" if local_reason else ""
        self._emit_status(
            f"ERROR: The cloud brain didn't connect ({reason}); "
            f"the on-device fallback didn't either{detail}.")

    async def start(self, audio_manager, _arm_gen=None):
        """Picks the engine FRESH from config.brain_engine and runs it."""
        with BrainSessionCoreMixin._flag_lock:
            if (_arm_gen is not None
                    and int(_arm_gen) != int(
                        getattr(self, "_stop_gen", 0))):
                return
            _gen_at_start = int(getattr(self, "_stop_gen", 0))
        _bump_epoch("brain start — session swap")  # v5.48 (item 20)
        with BrainSessionCoreMixin._flag_lock:
            self._stop_requested = False
            self._saw_connected = False
            self._last_status = None
            # Commercial Phase 4: per-start quota state resets here;
            # _quota_exhausted_day deliberately does NOT (it is the
            # cross-start memory behind the blocked-day gate below).
            self._quota_exhausted = False
            self._quota_fallback_done = False
            self._quota_blocked_start = False
            # Brain track Phase 2 (2a): the cap-hit-start flag resets
            # per start (it marks THIS start).
            self._cap_hit_start = False
            # Brain track Phase 3 (3a): the backoff-start flag resets
            # per start (it marks THIS start); _cloud_backoff_until
            # deliberately does NOT — it is the cross-start memory
            # behind the backoff gate below.
            self._cloud_backoff_start = False
            # Phase 18 §5b: per-start auth state resets here too
            # (same rule as the quota flags — one dead sign-in falls
            # back exactly once per start).
            self._auth_failed = False
            self._auth_fallback_done = False
        # Phase 1 (C03/C09): provider identity comes from the one
        # explicit resolver now, and the request is recorded BEFORE
        # any override below can change it — so provider_status()
        # can always say what was asked for vs what is serving.
        # Dispatch itself is unchanged (see provider_identity).
        from ..provider_identity import resolve_provider as _resolve  # Phase 3 B2h: brain hub moved to core/brain/brain.py

        _resolution = _resolve(config.brain_engine, config.cloud_provider)
        self._requested_provider = _resolution["provider"]
        self._fallback_reason = None
        self._frozen_override = False
        engine = _resolution["provider"]
        # v5.56 (Wave 2, SE-6.9 rung 3): a frozen brain refuses
        # cloud engines — the on-device brain answers instead.
        # GAPS-22 (B-V7): fail CLOSED. An unconsultable kill
        # chain reads as FROZEN: the safe direction is local
        # (nothing leaves the machine), and the override is
        # recorded so provider_status() says so. The user set
        # the rung, so no extra announcement is made here; the
        # engine display shows local. (Summariser cloud legs in
        # make_summariser are per-turn helpers, not the dispatch
        # point, and are not gated here.)
        try:
            from ..funnel import kill_chain as _kc  # Phase 3 B2h: brain hub moved to core/brain/brain.py (Phase 3 F2b: kill_chain moved to core/funnel/)

            if engine is not Engine.LOCAL and _kc.brain_frozen():
                # Phase 1 (C03): the override used to be invisible
                # except for the engine display reading "local".
                # It is now recorded: provider_status() reports
                # requested != effective with this flag, and the
                # Settings brain-truth line names it.
                self._frozen_override = True
                self._fallback_reason = (
                    "The cloud brain is frozen by your safety "
                    "setting, so the on-device brain is serving.")
                engine = Engine.LOCAL
        except Exception:  # noqa: BLE001 — fail closed, see above
            if engine is not Engine.LOCAL:
                self._frozen_override = True
                self._fallback_reason = (
                    "The kill-chain state could not be read, so the "
                    "brain was treated as frozen — the on-device brain "
                    "answered instead.")
            engine = Engine.LOCAL
        # GAPS-22 (B-V10): pre-flight — a cloud engine that
        # cannot serve (no key) is discovered here, before any
        # connect attempt, and the session goes straight to local
        # with the honest reason. The outcome is the same as a
        # failed connect + fallback, without the doomed attempt;
        # the fallback net stays in place for a connect that
        # fails after a passing pre-flight. A pre-flight that
        # itself errors is skipped (the old behaviour) — it must
        # never block a start that would have worked.
        if engine is not Engine.LOCAL:
            try:
                _health = can_serve_configured(engine)
            except Exception:  # noqa: BLE001 — pre-flight is advisory
                _health = None
            if _health is not None and not _health["ok"]:
                if engine in TEXT_PROVIDERS:
                    self._fallback_reason = (
                        "No %s key is saved yet, so the on-device "
                        "brain is serving. Save a key in Settings "
                        "> Advanced > Your own model keys, or pick "
                        "Gemini as the cloud service."
                        % engine.value)
                elif engine is Engine.GEMINI:
                    self._fallback_reason = (
                        "You are not signed in with Google yet, so "
                        "the on-device brain is serving. Sign in "
                        "in Settings to use the cloud brain.")
                else:
                    self._fallback_reason = _health["reason"]
                engine = Engine.LOCAL
        # Commercial Phase 4: the cloud quota already ran out
        # today — do not attempt the cloud at all. The session
        # goes straight to local with the quota reason, and the
        # cloud is retried on the next day's first turn, when
        # _cloud_quota_blocked_today() reads False again. A
        # frozen brain or a failed pre-flight above already
        # forced local, so this only ever diverts a cloud start.
        # Never raises: an unreadable block state reads as
        # "not blocked" and the cloud is attempted.
        if engine is not Engine.LOCAL:
            try:
                _blocked = self._cloud_quota_blocked_today(
                    _resolution["provider"].value)
            except Exception:  # noqa: BLE001 — gate is advisory
                _blocked = False
            if _blocked:
                self._quota_blocked_start = True
                self._fallback_reason = quota_fallback_message(
                    _resolution["provider"].value)
                engine = Engine.LOCAL
        # Brain track Phase 3 (3a): a transient 429 backs off
        # before the next cloud attempt — the session goes
        # straight to local with the quota reason while the
        # jittered backoff (60–300 s) is still running, and the
        # cloud is re-attempted once it expires. This is the
        # minutes-scale throttle the day-block gate above is
        # not: the day block only fires after a confirmed
        # day-exhaustion, and a BYOK provider never gets one —
        # the backoff is what keeps a transient BYOK 429 from
        # being hammered. Never raises: an unreadable backoff
        # reads as "no backoff" and the cloud is attempted.
        if engine is not Engine.LOCAL:
            try:
                _backing_off = self._cloud_backoff_active(
                    _resolution["provider"].value)
            except Exception:  # noqa: BLE001 — gate is advisory
                _backing_off = False
            if _backing_off:
                self._cloud_backoff_start = True
                self._fallback_reason = quota_fallback_message(
                    _resolution["provider"].value)
                engine = Engine.LOCAL
        # Brain track Phase 2 (2a): the per-user daily cloud-turn
        # cap — when the ledger says today's Pacific count is at
        # the cap, the session goes straight to local with the
        # cap-hit reason, and the cloud is retried on the next
        # day's first turn, when the Pacific count resets. A
        # frozen brain, a failed pre-flight, a day-block, or a
        # running backoff above already forced local, so this
        # only ever diverts a cloud start. Never raises: an
        # unreadable ledger reads as "not capped" and the cloud
        # is attempted — the inner gates (the Live session-start
        # check, the cloud-text preflight) fail closed on an
        # unreadable ledger, so a broken ledger still cannot
        # spend. The counts come from _daily_cap_status, which
        # reads the ledger through the _cost_ledger_factory seam.
        if engine is Engine.GEMINI:
            try:
                _cap = self._daily_cap_status()
            except Exception:  # noqa: BLE001 — gate is advisory
                _cap = (False, None, None)
            if _cap[0]:
                self._cap_hit_start = True
                self._fallback_reason = cap_hit_message(
                    _cap[1], _cap[2])
                engine = Engine.LOCAL
        if engine is Engine.LOCAL:
            inner = self._build_local_inner()
            self._engine = Engine.LOCAL
        else:
            provider = _resolution["provider"]
            if provider in TEXT_PROVIDERS:
                # Wave 2 Track A (Phase 11, BYOK): one text-chat
                # cloud session, parameterized by provider — a fresh
                # session per start, local/lite style; the provider's
                # key and model are re-read by the session itself at
                # start, so a key saved mid-session applies at the
                # next Connect without a restart.
                from ..voice.cloud_text_client import GroqSession  # Phase 3 V1b: moved to core/voice/

                inner = GroqSession(provider=provider.value)
                self._engine = provider
            else:
                from ..voice.live_client import live_session as gemini_session  # Phase 3 V1b: moved to core/voice/

                inner = gemini_session  # reuse the singleton — never a second one
                self._engine = Engine.GEMINI

        self._bind(inner)
        if self._stop_gen_now() != _gen_at_start:
            if self._inner is inner:
                try:
                    inner.stop()
                except Exception:  # noqa: BLE001
                    pass
            return
        # Companion sessions (2026-11-05): start the holder alongside
        # the primary. Best-effort and guarded inside — a companion
        # failure never breaks the primary start; the pair is simply
        # None and the second-opinion check stays OFF.
        self._start_companion()
        if (self._engine is Engine.LOCAL
                and _resolution["provider"] is not Engine.LOCAL
                and self._fallback_reason):
            self._emit_status(
                f"FALLBACK: {self._fallback_reason}")
            try:
                await inner.start(audio_manager)
            except Exception as exc:
                detail = " ".join(str(exc).split())[:200]
                self._fallback_reason = (
                    "the cloud brain could not serve and the "
                    "on-device fallback didn't either")
                self._emit_status(
                    "ERROR: The on-device fallback didn't "
                    f"connect ({detail}).")
                return
            if not self._stop_requested \
                    and not getattr(self, "_saw_connected", False) \
                    and isinstance(self._last_status, str) \
                    and self._last_status.startswith("ERROR:"):
                local_last = self._last_status or ""
                if not isinstance(local_last, str):
                    local_last = ""
                local_reason = ""
                if local_last.startswith("ERROR:"):
                    local_reason = " ".join(
                        local_last[len("ERROR:"):].split())[:200]
                self._fallback_reason = (
                    "the cloud brain could not serve and the "
                    "on-device fallback didn't either")
                detail = f" ({local_reason})" if local_reason else ""
                self._emit_status(
                    "ERROR: The on-device fallback didn't "
                    f"connect{detail}.")
        elif self._engine in (Engine.GEMINI, *TEXT_PROVIDERS):
            # v5.44 (B2): the cloud start runs with the warm
            # standby alongside; the fallback decision (and the
            # prepared session, if any) is handled inside.
            await self._start_cloud(inner, audio_manager)
        else:
            await inner.start(audio_manager)
        if (self._stop_gen_now() != _gen_at_start
                and self._inner is inner):
            try:
                inner.stop()
            except Exception:  # noqa: BLE001
                pass
