"""Helpers split out of core/voice/cloud_text_client.py (B38 part 1 of 2):
config seams, key/model resolution, transport seam (_post_json /
_get_json), schema conversion, cost-ledger helpers, key validation,
goal-reply parsing, and tool-exchange validation, plus the two small
helper classes (_DeliberationBudget, _GroqTurnError). The GroqSession
class stays in the facade until B39 splits it into its 3 mixins.
"""

from __future__ import annotations

import asyncio
import json
import os
import queue
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable
from typing import Any

from .. import cost_ledger as _cost_ledger_mod  # Phase 3 V1b: moved to core/voice/
from ..memory import episodes  # Phase 3 V1b: moved to core/voice/
from .. import injection  # Phase 3 V1b: moved to core/voice/
from ..taskwake import cancel_waking  # Phase 3 V1b: moved to core/voice/
from ..config import DATA_DIR, config  # Phase 3 V1b: moved to core/voice/
from .. import config_spec
from ..groq_action_journal import GroqActionJournal  # Phase 3 V1b: moved to core/voice/
from ..languages import reply_language_directive  # Phase 3 V1b: moved to core/voice/
from ..memory.memory import memory_store  # Phase 3 V1b: moved to core/voice/
from ..funnel.tools_registry import tools  # Phase 3 V1b: moved to core/voice/; Phase 4 S1b INTENTIONAL: registry split to funnel


def _bump_epoch(reason: str) -> None:
    """v5.48 (programme item 20): advance the session epoch at a
    session end/start seam, voiding any confirmation approval
    still in flight from the previous session (core/session_epoch).
    Guarded: epoch bookkeeping never breaks a session."""
    try:
        from .. import session_epoch  # Phase 3 V1b: moved to core/voice/

        session_epoch.bump_epoch(reason)
    except Exception:  # noqa: BLE001
        pass


GROQ_CHAT_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_MODELS_URL = "https://api.groq.com/openai/v1/models"
DEFAULT_GROQ_MODEL = "llama-3.3-70b-versatile"

MAX_TOOL_ROUNDS = 8        # v5.44 (B7): the cloud default —
                           # core/config.py's cloud_tool_rounds
                           # field (CLOUD_TOOL_ROUNDS) is the live
                           # value; this constant is the fallback
                           # when the field is absent.
HISTORY_WINDOW = 12        # prior messages sent with each request
                           # (parity with local_client's turn window;
                           # here it counts MESSAGES — the hosted
                           # context is generous, the discipline is
                           # the local sessions')
HISTORY_CAP = 24           # messages kept on the instance
CHAT_TIMEOUT_S = 120       # parity with OLLAMA_CHAT_TIMEOUT_S
MODELS_TIMEOUT_S = 30
DEFAULT_TEMPERATURE = 0.6

# Wave 2 Track A (Phase 11, BYOK) — provider-aware resolvers.
# The session, the pre-flight, and the GUI all read the provider
# table (core/provider_identity.py) through these. The key resolver
# is the single source in core/config.py (resolve_provider_key):
# keyring first, envelope fallback — pre-flight and session can
# never disagree about whether a key exists.
from ..provider_identity import (  # noqa: E402 — after the Groq imports
    TEXT_PROVIDER_TABLE,
    text_provider_row,
)


def _provider_id(provider) -> str:
    """A provider id, cleaned, defaulting to groq. An id that
    is not in the table normalizes to groq too — the session
    must never carry an id no row, key, or URL exists for
    (a GroqSession(provider="typo") raised ValueError in
    Engine(...) before this normalization)."""
    cleaned = str(provider or "groq").strip().lower() or "groq"
    if cleaned not in TEXT_PROVIDER_TABLE:
        return "groq"
    return cleaned


def _provider_row(provider) -> dict:
    """The provider-table row, defaulting to the Groq row."""
    return text_provider_row(provider) or TEXT_PROVIDER_TABLE["groq"]


def _provider_display(provider) -> str:
    return _provider_row(provider)["display"]


def _provider_shape(provider) -> str:
    """'openai' (Chat Completions) or 'messages' (Anthropic)."""
    return _provider_row(provider)["shape"]


def _provider_chat_url(provider) -> str:
    return _provider_row(provider)["chat_url"]


def _provider_models_url(provider) -> str:
    return _provider_row(provider)["models_url"]


def _provider_key(provider) -> str:
    """The provider's stored key (keyring first, envelope fallback)."""
    from ..config import resolve_provider_key

    key, _source = resolve_provider_key(_provider_id(provider))
    return key


def _provider_key_source(provider) -> str:
    """'keyring' | 'envelope' | 'missing' — which backend holds it."""
    from ..config import resolve_provider_key

    _key, source = resolve_provider_key(_provider_id(provider))
    return source


def _provider_model(provider) -> str:
    """The provider's configured model, else its table default.
    Defaults are config values, never code constants — a lineup
    change is a setting, not a code change."""
    row = _provider_row(provider)
    raw = (config_spec.env_unregistered(row["model_env"]) or "").strip()
    if not raw:
        try:
            raw = str(getattr(config, row["model_field"], "") or "").strip()
        except Exception:  # noqa: BLE001 — a missing field reads empty
            raw = ""
    return raw or row["default_model"]


def _provider_fast_model(provider) -> str:
    """The provider's fast/cheap model (Phase 18 smart routing's
    pair — Phase 11 provides the pair, Phase 18 routes between it)."""
    row = _provider_row(provider)
    raw = (config_spec.env_unregistered(row["model_env"].replace("_MODEL", "_FAST_MODEL"))
           or "").strip()
    if not raw:
        try:
            raw = str(getattr(
                config, row["model_field"].replace("_model", "_fast_model"),
                "") or "").strip()
        except Exception:  # noqa: BLE001 — a missing field reads empty
            raw = ""
    return raw or row["fast_model"]


def _provider_vision_model(provider) -> str | None:
    """The provider's vision model, or None when it has none
    configured — the vision turn then falls back to OCR."""
    return _provider_row(provider).get("vision_model")


def _provider_vision_enabled(provider) -> bool:
    """Groq keeps its GROQ_VISION escape hatch; other providers
    have vision exactly when the table names a vision model."""
    if _provider_id(provider) == "groq":
        return _groq_vision_enabled()
    return bool(_provider_vision_model(provider))


def _provider_extra_payload(provider) -> dict:
    """Extra request keys for this provider (OpenAI's
    reasoning_effort none — Q-03; empty for everyone else)."""
    return dict(_provider_row(provider).get("extra_payload") or {})


def provider_network_status(provider) -> str:
    """The couldn't-reach line for a provider (Groq keeps its
    pinned v5.15 constant; other providers get the same words
    with their own name)."""
    if _provider_id(provider) == "groq":
        return NETWORK_ERROR_STATUS
    return (f"ERROR: Couldn't reach {_provider_display(provider)} — "
            "check the internet connection and try again.")


def provider_no_key_status(provider) -> str:
    """The exact start-refusal line for a provider with no key."""
    row = _provider_row(provider)
    return (
        f"ERROR: No {row['display']} API key yet — add your "
        f"{row['display']} key in Settings → Advanced, then reconnect "
        f"to use the {row['display']} brain."
    )


def provider_display_name(provider) -> str:
    return _provider_display(provider)

NO_KEY_STATUS = (
    "ERROR: No Groq API key yet — add your Groq key in Settings, "
    "then reconnect to use the Groq brain."
)
NETWORK_ERROR_STATUS = (
    "ERROR: Couldn't reach Groq — check the internet connection "
    "and try again."
)
LOOP_FALLBACK = "Sorry — I got stuck in a loop there."


def _log_line(message: str):
    """Append one line to data/activity.log, prefixed [Groq] (the
    same file live_client writes [Live] lines to). Never raises."""
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with open(DATA_DIR / "activity.log", "a", encoding="utf-8") as fh:
            fh.write(f"[Groq] {message}\n")
    except Exception:  # noqa: BLE001
        pass


# ---------------------------------------------------------------------- #
# Config seams
# ---------------------------------------------------------------------- #

def _groq_api_key() -> str:
    """The user's Groq key: the spec value (config.groq_api_key /
    env GROQ_API_KEY)."""
    key = config_spec.env("GROQ_API_KEY")
    return (key or "").strip()


def _groq_model() -> str:
    model = config_spec.env("GROQ_MODEL")
    return (model or "").strip() or DEFAULT_GROQ_MODEL


# --- Groq vision (v5.45, EYES E5a) --------------------------------------
# The TEXT model above cannot see. Frame turns (send_image_frame)
# go to a vision-capable Groq model instead: Llama 4 Scout, the
# multimodal model in Groq's current lineup (Groq's own model
# page: meta-llama/llama-4-scout-17b-16e-instruct — native image
# input, OpenAI-style image_url content parts). No vision model
# id is referenced anywhere else in the tree or docs, so this
# default stands on the Groq docs; the id is a config field
# (config.groq_vision_model / env GROQ_VISION_MODEL) precisely so
# a lineup change is a setting, not a code change.
DEFAULT_GROQ_VISION_MODEL = "meta-llama/llama-4-scout-17b-16e-instruct"

VISION_FALLBACK_NOTE = (
    "Vision was unavailable for this frame, so it was read with "
    "OCR text instead — mention briefly that vision fell back "
    "to OCR."
)
"""Prepended to the OCR prompt when a vision turn fails: the
fallback must be SAID, never silent (the E5a honesty rule)."""


def _groq_vision_model() -> str:
    model = config_spec.env("GROQ_VISION_MODEL")
    return (model or "").strip() or DEFAULT_GROQ_VISION_MODEL


def _groq_vision_enabled() -> bool:
    """Escape hatch: config.groq_vision / env GROQ_VISION set to
    0/false/no/off restores the pre-E5a OCR-only frame path."""
    raw = config_spec.env("GROQ_VISION")
    if isinstance(raw, bool):
        return raw
    return str(raw).strip().lower() not in ("0", "false", "no", "off")


def groq_vision_payload(image_bytes: bytes, mime_type: str,
                        question: str,
                        history: list[dict[str, Any]] | None = None,
                        system_prompt: str = "") -> dict[str, Any]:
    """The OpenAI-style vision request for one frame (pure — the
    suite pins its shape): system prompt (when given), the recent
    TEXT history (string-content messages only — an old image
    part must never ride along), then ONE user message whose
    content is a text part (the user's question/context) plus an
    image_url part carrying the frame as a base64 data URI. No
    tools are offered: the vision turn answers the frame; tool
    work continues on the text model."""
    import base64

    mime = (mime_type or "image/jpeg").strip() or "image/jpeg"
    data_uri = (f"data:{mime};base64,"
                + base64.b64encode(image_bytes).decode("ascii"))
    messages: list[dict[str, Any]] = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    for msg in history or []:
        # Tool plumbing never rides along: a bare role:"tool"
        # message without its tool_call_id is an orphan the API
        # rejects (400), and an assistant message carrying
        # tool_calls but no text content has nothing to show.
        # The vision turn answers the frame; tool work
        # continues on the text model.
        if msg.get("role") == "tool" or msg.get("tool_calls"):
            continue
        if isinstance(msg.get("content"), str):
            messages.append({"role": msg.get("role", "user"),
                             "content": msg["content"]})
    messages.append({
        "role": "user",
        "content": [
            {"type": "text", "text": question},
            {"type": "image_url", "image_url": {"url": data_uri}},
        ],
    })
    return {
        "model": _groq_vision_model(),
        "messages": messages,
        "temperature": _groq_temperature(),
        "stream": False,
    }


def _groq_tool_router_enabled() -> bool:
    """B8 (v5.45): the toolbox router for Groq, default ON.
    Escape hatch to the old full-list behaviour: config field
    groq_tool_router or env GROQ_TOOL_ROUTER set to 0/false."""
    raw = config_spec.env("GROQ_TOOL_ROUTER")
    if isinstance(raw, bool):
        return raw
    if str(raw).strip().lower() in ("0", "false", "no", "off"):
        return False
    return True


def groq_offered_declarations() -> list[dict[str, Any]]:
    """The declarations a Groq request offers (B8): with the
    router on, the resident CORE set + use_toolbox in the
    toolbox's router order (router_declarations is the
    Gemini-shaped source; openai_tools adapts the shape);
    off, the full registry exactly as before."""
    if _groq_tool_router_enabled():
        try:
            from ..funnel import toolbox as _tb  # Phase 3 V1b: moved to core/voice/; Phase 3 F2a: toolbox moved to core/funnel/

            return _tb.router_declarations(tools)
        except Exception as e:  # noqa: BLE001 — fall back to full
            _log_line(f"Router unavailable ({e}); offering full list.")
    return tools.get_declarations()


def _max_tool_rounds() -> int:
    """Tool rounds allowed in one Groq turn (v5.44, B7):
    config.cloud_tool_rounds (default 8, env CLOUD_TOOL_ROUNDS),
    the module constant as fallback. Never non-positive."""
    try:
        value = int(getattr(config, "cloud_tool_rounds",
                            MAX_TOOL_ROUNDS))
    except (TypeError, ValueError):
        value = MAX_TOOL_ROUNDS
    return value if value > 0 else MAX_TOOL_ROUNDS


class _DeliberationBudget:
    """Phase 2 (audit 6 B09): the deliberation-repair budget,
    INDEPENDENT of the tool-round budget. A deliberation
    retry consumes one unit here and never a tool round, so a
    repair loop cannot eat the turn's tool budget and tool
    rounds cannot starve repairs. Limit 1 (the single
    corrective retry the v5.52 guard already allowed)."""

    LIMIT = 1

    def __init__(self) -> None:
        self.used = 0

    def try_consume(self) -> bool:
        """True (and charged) when a repair attempt remains."""
        if self.used >= self.LIMIT:
            return False
        self.used += 1
        return True

    @property
    def remaining(self) -> int:
        return self.LIMIT - self.used


def _ambient_packet_text() -> str:
    """The NOSE ambient packet for session start (v5.44, N4),
    lazily imported (house style): missing/failing ambient
    degrades to "" — today's behaviour — never an error."""
    try:
        from ..brain import ambient  # Phase 3 V1b: moved to core/voice/

        return ambient.ambient_packet() or ""
    except Exception:  # noqa: BLE001 — ambient is a nicety
        return ""


def _call_signature(call: dict[str, Any]) -> str:
    """A stable identity for one OpenAI tool_call (name +
    canonical arguments) — the no-progress breaker's key (B7).
    Unparseable arguments signature on their raw text."""
    fn = call.get("function") or {}
    name = fn.get("name", "")
    raw = fn.get("arguments")
    args: Any = raw
    if isinstance(raw, str):
        try:
            args = json.loads(raw) if raw.strip() else {}
        except ValueError:
            args = raw
    try:
        return name + "|" + json.dumps(args or {}, sort_keys=True,
                                       default=str)
    except (TypeError, ValueError):
        return name + "|" + repr(args)


# MN-2.8 (v5.66): cost-ledger hooks. The ledger is stdlib-only
# and local-only; every call here is guarded so a ledger failure
# never breaks a turn. Caps are opt-in via VYUK_COST_* env vars
# (CostLedger.from_env); with no caps set the preflight always
# allows and behaviour is unchanged.
_COST_LEDGER: Any = None


def _cost_ledger() -> Any:
    """The process-wide env-configured ledger (lazy: importing
    this module must not touch the ledger file)."""
    global _COST_LEDGER
    if _COST_LEDGER is None:
        _COST_LEDGER = _cost_ledger_mod.CostLedger.from_env()
    return _COST_LEDGER


def _cost_prompt_text(messages: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for msg in messages or []:
        content = msg.get("content") if isinstance(msg, dict) else None
        if isinstance(content, str):
            parts.append(content)
    return "\n".join(parts)


def _record_spend_cap(ledger, verdict, provider, model) -> None:
    """One "spend-cap" audit-chain entry for a cap refusal
    (Phase 18 §4a, D-CAP-3): the ledger (§1) shows the refusal
    next to the egress it prevented. Best-effort — a chain
    failure must never turn a refused call into a broken turn.
    ``spent_usd`` is the spend the binding cap measures: the
    month's total for the monthly cap, today's for the daily
    cap, this turn's estimate for a per-turn refusal (the
    refusal is about the turn, not a total)."""
    try:
        from .. import record_family as _rf
    except Exception:  # noqa: BLE001 — no chain: nothing to record
        return
    try:
        binding = verdict.get("binding_cap_usd")
        if binding is None:
            return
        spent = verdict.get("spend_month_usd", 0.0)
        if binding == getattr(ledger, "daily_cap_usd", None):
            spent = verdict.get("spend_today_usd", 0.0)
        elif binding != getattr(ledger, "monthly_cap_usd", None):
            spent = verdict.get("estimated_cost_usd", 0.0)
        _rf.record_spend_cap(provider, float(binding),
                             float(spent), model=model)
    except Exception:  # noqa: BLE001 — never break the refusal
        pass


def _cost_preflight_or_raise(model: str, prompt_text: str,
                             provider: str = "groq",
                             billable: bool = False) -> None:
    """Fail-closed cap gate for a discrete cloud call: at/over
    a configured cap, cloud spend proceeds ONLY if the
    ledger's confirm callback explicitly approves it (no
    callback = refusal). Warn-level projections pass through;
    the caller surfaces the warning via the activity log.

    ``provider`` is the BYOK provider serving the call (Phase
    11): the per-provider monthly cap gate (Phase 18 D-CAP-2/3,
    R-18-4) runs first INSIDE this function — a billing provider
    with no cap set, or a cap already reached, is refused here
    before any request, and a cap-hit refusal is recorded in
    the audit chain (kind "spend-cap", D-CAP-3) before the
    refusal is raised. This is the single choke point: every
    cloud-text caller reaches the gate through this function.
    ``billable`` is the provider table's ``needs_cap`` — a
    billable provider's first passing call shows the D-CAP-5
    first-use warning (one plain sentence, activity log) here;
    free tiers never warn. This tree's built-ins are not
    billable, so the hook is dormant until a BYOK provider
    passes one. Merge wiring: the per-provider gate
    (_byok_cap_preflight_or_raise, Phase 11) passes its row's
    needs_cap as ``billable``. The global ledger caps below
    still apply on top.

    A cap check that cannot READ the ledger fails closed too
    (round-3 section C fix queue item 10): the turn is refused
    with a plain-words message naming the ledger file and the
    cause — the spend must not proceed without a cap check.
    The failure is logged and marked degraded (the C3-F6 shape)
    so the Activity feed shows why cloud-text turns are paused.
    """
    # Phase 11 (BYOK) per-provider cap — the hard stop (D-CAP-3)
    # and the cap-required-before-first-use rule (R-18-4).
    try:
        _byok_cap_preflight_or_raise(provider, model, prompt_text)
    except _GroqTurnError:
        raise
    except Exception as exc:  # noqa: BLE001 — a cap check that
        # cannot read its own state fails closed, like the ledger
        # check below: the spend must not proceed without a cap
        # check. (The _byok helper only raises _GroqTurnError for
        # refusals; anything else is a bug in the check itself.)
        raise _GroqTurnError(
            "Cost cap check unavailable — the BYOK cap check "
            "could not run (%s: %s); cloud-text turns are paused "
            "until it is repaired."
            % (type(exc).__name__, str(exc).strip())) from exc
    # Phase 11 §3d.1: a Grok prompt at/above 200K tokens reprices
    # the WHOLE request at double — warn in the activity log
    # before sending, never a silent bill. The estimate is
    # chars/4, so the sentence says "about".
    if _provider_id(provider) == "xai":
        _est = _cost_ledger_mod.estimate_tokens(prompt_text)
        if _est >= 200_000:
            _log_line(
                f"Cost warning: this Grok prompt is about {_est} "
                f"tokens — at or above 200K the whole request "
                f"bills at double the Grok rate.")
    try:
        ledger = _cost_ledger()
        prompt_tokens = _cost_ledger_mod.estimate_tokens(prompt_text)
        verdict = ledger.preflight(
            "cloud_text", model,
            prompt_tokens=prompt_tokens,
            completion_tokens=_cost_ledger_mod.FIRST_USE_TOKENS_OUT)
        if verdict["warning"]:
            _log_line(f"Cost ledger: {verdict['warning']}")
        if not verdict["allowed"]:
            if not (verdict["requires_confirm"]
                    and ledger.confirm_cloud_spend(
                        verdict["warning"] or "")):
                _record_spend_cap(ledger, verdict, provider, model)
                raise _GroqTurnError(
                    "Cost cap reached — cloud spend refused until"
                    " explicitly confirmed (MN-2.8 ledger).")
        if str(provider or "").strip().lower() == "gemini":
            _gate_fn = getattr(ledger, "pool_call_gate", None)
            if callable(_gate_fn):
                _gate = _gate_fn("cloud_text", provider="gemini",
                                 count=True)
                if not _gate.get("allowed"):
                    raise _GroqTurnError(_gate.get("warning") or "")
            else:
                _count_fn = getattr(
                    ledger, "cloud_request_status", None)
                if callable(_count_fn):
                    _count = _count_fn()
                    if _count.get("action") == "over":
                        from ..brain.cloud_failure import (
                            cap_hit_message as _cap_hit_message)
                        raise _GroqTurnError(_cap_hit_message(
                            _count.get("requests_today"),
                            _count.get("budget")))
    except _GroqTurnError:
        raise
    except Exception as exc:  # noqa: BLE001 — a cap check that
        # cannot read the ledger FAILS CLOSED (item 10): the turn
        # must not proceed without a cap check. The spend is
        # refused, the failure is logged and the ledger is marked
        # degraded so the user can see why cloud-text turns are
        # paused. (The write side is unchanged: a failed cost
        # WRITE still never breaks a turn — C3-F6.)
        try:
            _log_line(
                "Cost cap check unavailable: the cost ledger could "
                "not be read (%s: %s) — ledger %s; cloud-text "
                "turns are paused until the ledger is repaired."
                % (type(exc).__name__, str(exc).strip(),
                   _cost_ledger_db_path()))
        except Exception:  # noqa: BLE001 - the log must never raise
            pass
        try:
            _cost_ledger_mod.note_preflight_failure("cloud_text", exc)
        except Exception:  # noqa: BLE001 - the note must never raise
            pass
        raise _GroqTurnError(
            "Cost cap check unavailable — the cost ledger could "
            "not be read (%s: %s); cloud-text turns are paused "
            "until the ledger is repaired (ledger %s)."
            % (type(exc).__name__, str(exc).strip(),
               _cost_ledger_db_path())) from exc
    # Phase 18 §4a (D-CAP-5): the first-use warning fires here,
    # after the gates pass — the first call that MAY go out is
    # the first use, so the warning is shown before the first
    # billable call, once per provider. Never breaks the turn.
    try:
        sentence = _cost_ledger().first_use_warning(
            provider, model, billable=billable)
        if sentence:
            _log_line(sentence)
    except Exception:  # noqa: BLE001 — never break the turn
        pass


def _cost_ledger_db_path() -> str:
    """The ledger file the record sites write to, for the loss
    log line. Never raises: falls back to the default filename
    when the ledger itself cannot be built."""
    try:
        return str(_cost_ledger().db_path)
    except Exception:  # noqa: BLE001
        return _cost_ledger_mod.DEFAULT_DB_FILENAME


def _ledger_egress(destination: str, what: str, purpose: str = "",
                   n_chars: int = 0) -> str:
    """One privacy-ledger entry for a cloud call (Phase 18 §1,
    D-LED-1/2): the egress is recorded at the call site that
    sends it, through record_family.record_egress, in the same
    turn as the cost row. Never raises and never breaks a turn:
    a ledger failure is logged, never fatal (the cost ledger's
    C3-F6 shape — a lost row undercounts, so the loss is
    visible in the activity log, not swallowed)."""
    try:
        from .. import record_family as _rf
        from .. import privacy_copy as _pc
    except Exception:  # noqa: BLE001 — ledger unreadable: log once
        try:
            _log_line("Privacy ledger unavailable: the egress "
                      "entry could not be recorded.")
        except Exception:  # noqa: BLE001
            pass
        return ""
    try:
        return _rf.record_egress(
            destination, what, purpose=purpose,
            bytes_band=_pc.egress_bytes_band(n_chars))
    except Exception as exc:  # noqa: BLE001 — never break a turn
        try:
            _log_line("Privacy ledger entry lost: %s: %s"
                      % (type(exc).__name__, str(exc).strip()))
        except Exception:  # noqa: BLE001
            pass
        return ""


def _byok_monthly_cap_usd(provider: str) -> float | None:
    """The user's per-provider monthly cap in USD, or None when
    no cap is set. Read from the config field
    ``<provider>_monthly_cap_usd`` (Settings → Advanced), else
    the ``<PROVIDER>_MONTHLY_CAP_USD`` env var. A set cap must
    be a positive number; anything else reads as unset."""
    row = _provider_row(provider)
    raw = None
    try:
        raw = getattr(config, row["model_field"].replace(
            "_model", "_monthly_cap_usd"), None)
    except Exception:  # noqa: BLE001 — a missing field reads unset
        raw = None
    if raw in (None, ""):
        raw = config_spec.env_unregistered(
            row["key_env"].replace("_API_KEY", "_MONTHLY_CAP_USD"))
    if raw in (None, ""):
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def _byok_cap_preflight_or_raise(provider: str, model: str,
                                 prompt_text: str) -> None:
    """Phase 11 (BYOK) per-provider cap gate — the R-18-4 rule
    (a billing provider's first cloud call requires a monthly
    cap to be set) AND the D-CAP-3 hard stop (a cap already
    reached refuses BEFORE the call, with a plain sentence).
    No cap set = the call is refused before it is made (a
    refused call costs nothing). Groq's free tier cannot bill,
    so it is exempt. Raises _GroqTurnError on refusal; returns
    None when the call may proceed. A ledger that cannot be read
    raises its own error — the caller fails closed on it."""
    provider = _provider_id(provider)
    if not _provider_row(provider).get("needs_cap"):
        return
    cap = _byok_monthly_cap_usd(provider)
    if cap is None:
        name = _provider_display(provider)
        raise _GroqTurnError(
            f"{name} needs a monthly spending cap before its first "
            f"call — set one in Settings → Advanced (any amount, "
            f"even a high one), so a surprise bill is impossible. "
            f"The on-PC brain serves until then.")
    spent = _cost_ledger().spend_month_for_provider(provider)
    if spent >= cap:
        name = _provider_display(provider)
        raise _GroqTurnError(
            f"{name} monthly cap of ${cap:.2f} is reached "
            f"(${spent:.2f} spent this month) — the on-PC brain "
            f"serves until next month, or raise the cap in "
            f"Settings → Advanced.")


def _price_table_is_stale(checked: str, today=None) -> bool:
    """R-18-6: a price table is stale when its newest checked row
    is more than 90 days old. An unparseable or missing date reads
    as stale — a table whose freshness cannot be proven is not
    trusted. Pure (``today`` is the seam tests pin)."""
    from datetime import datetime, timezone

    if not checked:
        return True
    try:
        checked_date = datetime.strptime(str(checked), "%Y-%m-%d").date()
    except ValueError:
        return True
    day = today if today is not None else datetime.now(timezone.utc).date()
    return (day - checked_date).days > 90


def byok_spend_meter(provider: str, now=None) -> dict:
    """The live spend meter for a BYOK provider (Phase 18 D-CAP-2
    data; the UI renders it, Doctor reads the staleness flag).
    spent/cap/remaining/projected — every figure is an ESTIMATE
    (rates come from the versioned price table; per-provider
    spend is attributed by model prefix, so a custom model id
    outside its provider's prefix is missing from `spent`).
    ``price_table_checked`` is the table's checked date;
    ``price_table_stale`` follows R-18-6 (stale when the newest
    row is > 90 days old — the same rule Doctor warns on).
    Never raises: a ledger that cannot be read reports
    spent_usd None + an error (spend unknown is never shown as
    spend zero)."""
    from datetime import datetime, timezone
    from pathlib import Path

    pid = _provider_id(provider)
    meter: dict[str, Any] = {
        "provider": pid,
        "display": _provider_display(pid),
        "spent_usd": None,
        "cap_usd": _byok_monthly_cap_usd(pid),
        "remaining_usd": None,
        "projected_usd": None,
        "measurement": "ESTIMATE",
        "price_table_checked": None,
        "price_table_stale": True,
        "error": None,
    }
    try:
        import sys

        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            base = Path(meipass)
            if sys.platform == "darwin":
                base = base / "_internal"
            table_path = base / "core" / "byok_price_table.json"
        else:
            table_path = (Path(__file__).resolve().parent.parent
                          / "byok_price_table.json")
        table = json.loads(table_path.read_text(encoding="utf-8"))
        checked = str(table.get("checked_date") or "")
        if checked:
            meter["price_table_checked"] = checked
            meter["price_table_stale"] = _price_table_is_stale(checked)
    except Exception:  # noqa: BLE001 — unreadable table: stale
        pass
    try:
        spent = _cost_ledger().spend_month_for_provider(pid)
    except Exception as exc:  # noqa: BLE001 — spend unknown, not zero
        meter["error"] = (f"cost ledger could not be read "
                          f"({type(exc).__name__}: {str(exc).strip()})")
        return meter
    meter["spent_usd"] = float(spent)
    cap = meter["cap_usd"]
    if cap is not None:
        meter["remaining_usd"] = float(max(0.0, cap - spent))
    try:
        import calendar as _calendar

        today = datetime.now(timezone.utc).date()
        days_in_month = _calendar.monthrange(today.year,
                                             today.month)[1]
        if today.day > 0 and days_in_month > 0:
            meter["projected_usd"] = float(
                spent * days_in_month / today.day)
    except Exception:  # noqa: BLE001 — no projection, not a failure
        pass
    return meter


def _cost_record(parsed: Any, model: str, prompt_text: str,
                 provider: str = "groq") -> None:
    """One ledger row per completed cloud-text call: exact when the
    reply carried a usage block, estimated otherwise. ``provider``
    selects the rate rule (xAI 200K, DeepSeek peak/off-peak,
    Haiku long-prompt — Phase 11 §3d, wired with the ledger work)."""
    try:
        if not isinstance(parsed, dict):
            return
        usage = parsed.get("usage")
        completion_text = ""
        choices = parsed.get("choices") or []
        if choices and isinstance(choices[0], dict):
            msg = choices[0].get("message") or {}
            if isinstance(msg.get("content"), str):
                completion_text = msg["content"]
        _cost_ledger().record_from_usage(
            "cloud_text", model, usage, prompt_text, completion_text,
            provider=provider,
            pool_reserved=str(provider or "").strip().lower()
            == "gemini")
    except Exception as exc:  # noqa: BLE001 — ledger failure
        # never breaks a turn. C3-F6: a lost row means the cap
        # totals undercount, so the loss is logged and the
        # ledger is marked degraded — the Activity feed surfaces
        # it (same shape as the Live hook, field-check fix #2).
        try:
            _log_line(
                "Cloud-text cost row lost: the turn's spend was "
                "not recorded (%s: %s) — ledger %s; the cost cap "
                "totals undercount until this is fixed."
                % (type(exc).__name__, str(exc).strip(),
                   _cost_ledger_db_path()))
        except Exception:  # noqa: BLE001 - the log must never raise
            pass
        try:
            _cost_ledger_mod.note_record_failure("cloud_text", exc)
        except Exception:  # noqa: BLE001 - the note must never raise
            pass


# ---------------------------------------------------------------------- #
# Smart routing (Phase 18 §4b, D-ROUTE-1..4): cheap/fast vs strong.
# One pure decision function, driven by an injected fast/strong
# pair — the pair comes from the Phase 11 provider registry
# (fast_model / default_model per provider); this module names
# no provider's models. The caller (the cloud-text session's
# model selection) passes the pair, the difficulty tag (see
# core/brain/task_coordinator_classify.routing_difficulty),
# and whether the fast model already failed on this task.
# Routing never overrides the cap or the ladder (D-ROUTE-4):
# the chosen model still passes _cost_preflight_or_raise, and
# a strong call that would breach the cap is refused there
# and falls back to local — never silently downgraded to fast.
# The reply wiring (D-ROUTE-3: the reply carries the choice
# line, spoken in voice turns) rides the parameterized session
# (Phase 11): _brain_turn picks the model once per turn through
# routed_model_for_turn() (below), _chat_completion honours the
# pick, and _brain_turn appends the returned line to its reply.
# Wave 3c (W-17) is the fix that made this comment true — audit 4
# found zero callers of route_choice anywhere in core/; the real
# seam is GroqSessionTurnMixin._brain_turn /
# _chat_completion in core/voice/cloud_text_turn.py.
# ---------------------------------------------------------------------- #

FAST_MODEL_LINE = "Used the fast model."
STRONG_MODEL_LINE = "Used the strong model — this needed the bigger one."
ESCALATED_MODEL_LINE = (
    "The fast model couldn't do this, so I used the strong one.")


def route_choice(difficulty, fast_model, strong_model, *,
                 failed_on_fast=False):
    """Pick the model for one cloud turn: (model, choice_line).

    * "multi-step" / "long-context" -> strong (the task needs
      it).
    * "simple" -> fast. An unknown/empty difficulty also routes
      fast: the cheap rung is the fail-closed default for
      spend (a wrong route to fast costs less; the escalation
      rule below is the correction path).
    * failed_on_fast=True -> strong (one retry on fast, then
      escalate — the escalation is itself a routing decision,
      and the choice line says so, so a wrong route stays
      visible instead of silent).
    The choice line is the D-ROUTE-3 line: the reply carries
    it, and the cost ledger records which model answered, so
    the meter and the choice can never disagree.
    """
    fast = (fast_model or "").strip()
    strong = (strong_model or "").strip()
    if not fast:
        return strong, STRONG_MODEL_LINE
    if not strong:
        return fast, FAST_MODEL_LINE
    if failed_on_fast:
        return strong, ESCALATED_MODEL_LINE
    if str(difficulty or "").strip().lower() in (
            "multi-step", "multi_step", "long-context",
            "long_context"):
        return strong, STRONG_MODEL_LINE
    return fast, FAST_MODEL_LINE


def routed_model_for_turn(provider, text: str, *,
                          failed_on_fast: bool = False):
    """The cloud session's per-turn model pick: (model, choice_line).

    Wave 3c (W-17) — the session seam the build record claimed
    existed but did not: the difficulty comes from the planner's
    own classification (routing_difficulty over classify_turn —
    the ONLY difficulty signal the router reads, D-ROUTE-2) and
    the fast/strong pair from the provider table, so a hard turn
    routes strong and a simple turn routes cheap, and the
    returned choice line is the D-ROUTE-3 line the reply carries
    (spoken in voice turns). The cap preflight still runs on the
    chosen model downstream (_chat_completion) — routing never
    overrides the cap or the ladder (D-ROUTE-4).
    ``failed_on_fast`` is the escalation input (one retry on
    fast, then strong); the session does not retry a failed fast
    call today, so it defaults False and the escalation path is
    exercised by the router's own tests, not by a live retry.
    """
    from ..brain.task_coordinator_classify import (
        classify_turn, routing_difficulty)

    difficulty = routing_difficulty(
        classify_turn(text or ""), text or "")
    return route_choice(
        difficulty,
        _provider_fast_model(provider),
        _provider_model(provider),
        failed_on_fast=failed_on_fast)


def _groq_temperature() -> float:
    raw = config_spec.env("GROQ_TEMPERATURE")
    try:
        return float(raw) if raw not in (None, "") else DEFAULT_TEMPERATURE
    except (TypeError, ValueError):
        return DEFAULT_TEMPERATURE


# Phase 18 §4c (D-KEY-5): hosts a key-bearing request may go
# to. Default is this tree's only text provider (Groq); the
# Phase 11 registry extends it at startup via
# set_key_endpoint_hosts() with the chat/models hosts from
# TEXT_PROVIDER_TABLE. The Live (Gemini) path is out of scope
# here: it uses the google-genai SDK with an OAuth token, not
# a key-bearing urllib request, so no API key can be
# redirected through this seam.
_KEY_ENDPOINT_HOSTS: set[str] = {"api.groq.com"}


def key_endpoint_hosts() -> frozenset:
    """A copy of the key-endpoint allowlist (D-KEY-5)."""
    return frozenset(_KEY_ENDPOINT_HOSTS)


def set_key_endpoint_hosts(hosts) -> None:
    """Replace the key-endpoint allowlist (D-KEY-5). The caller
    is the provider registry's startup wiring; an empty host or
    an empty list is refused (a broken allowlist must fail
    loud, never silently open)."""
    cleaned = set()
    for host in (hosts or []):
        name = str(host or "").strip().lower()
        if not name:
            raise ValueError(
                "key endpoint allowlist: an empty host is not "
                "an endpoint.")
        cleaned.add(name)
    if not cleaned:
        raise ValueError(
            "key endpoint allowlist: refusing an empty list — "
            "no key would ever be sent.")
    global _KEY_ENDPOINT_HOSTS
    _KEY_ENDPOINT_HOSTS = cleaned


# ---------------------------------------------------------------------- #
# Transport seam — the ONLY urllib call sites in this module.
# _post_json(url, key, payload) -> (status, parsed) and its sibling
# _get_json(url, key) -> (status, parsed). HTTP error statuses are
# RETURNED (status + parsed body) so callers classify them; transport
# failures (URLError / OSError) RAISE so callers can tell "Groq said
# no" from "Groq couldn't be reached". A body that isn't valid JSON
# parses to None. Tests fake these two functions and nothing else.
# ---------------------------------------------------------------------- #

class _KeySafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old = urllib.parse.urlsplit(req.full_url)
        new = urllib.parse.urlsplit(newurl)
        if new.scheme.lower() not in ("http", "https"):
            raise urllib.error.URLError(
                "the redirect was refused: unsupported scheme")
        if old.scheme.lower() == "https" \
                and new.scheme.lower() == "http":
            raise urllib.error.URLError(
                "the redirect was refused: it would drop the "
                "secure connection to plain http")
        if (new.hostname or "").lower() != (old.hostname or "").lower():
            raise urllib.error.URLError(
                "the redirect was refused: it would send this "
                "request to a different host")
        chain = list(getattr(req, "_vyuk_redirect_chain", ()) or ())
        if newurl in chain or len(chain) >= 5:
            raise urllib.error.URLError(
                "the redirect chain loops or is too long")
        new_req = super().redirect_request(
            req, fp, code, msg, headers, newurl)
        if new_req is not None:
            new_req._vyuk_redirect_chain = chain + [req.full_url]
        return new_req


def _build_opener(url=None):
    try:
        from ..senses_wifi import (_BypassProxyHandler,
                                   _clean_proxies, _proxy_for_url)

        clean = _clean_proxies()
        if url is not None and not _proxy_for_url(url):
            clean = {}
        if clean:
            return urllib.request.build_opener(
                _BypassProxyHandler(clean), _KeySafeRedirectHandler())
    except Exception:
        pass
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}), _KeySafeRedirectHandler())


def _request_json(method: str, url: str, key: str,
                  payload: dict[str, Any] | None,
                  timeout: float,
                  headers: dict[str, str] | None = None) -> tuple[int, Any]:
    """One HTTP call. ``headers`` replaces the default Bearer
    header set entirely when given — Claude authenticates with
    ``x-api-key`` + ``anthropic-version`` instead of Bearer, so
    its callers pass the full header set. The default (no headers
    given) is the Bearer <redacted> every OpenAI-shaped provider uses.
    The key travels ONLY to the URL the provider table names —
    the transport takes its URL from the table, never from user
    input, tool output, or model output (Phase 18 provenance)."""
    # Phase 18 §4c (D-KEY-5): a key is sent only to its own
    # provider's endpoints. A key-bearing request to any other
    # host is refused HERE, before any bytes leave — never in
    # policy alone. The refusal names the host only, never the
    # key; a keyless request (no key to protect) is unaffected.
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    if (key or "").strip() and host not in _KEY_ENDPOINT_HOSTS:
        raise ValueError(
            "Refusing to send an API key to %s — it is not on "
            "the provider endpoint allowlist."
            % (host or "an unparseable URL"))
    if headers is None:
        headers = {
            "Authorization": f"Bearer {key}",
            "Accept": "application/json",
        }
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers = dict(headers)
        headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=headers,
                                 method=method)
    opener = _build_opener(url)
    from ..senses_wifi import (captive_portal_line,
                               looks_like_captive_portal,
                               read_capped_deadline)

    content_type = ""
    try:
        with opener.open(req, timeout=timeout) as resp:
            status = resp.getcode()
            content_type = resp.headers.get("Content-Type", "") \
                if getattr(resp, "headers", None) else ""
            raw = read_capped_deadline(
                resp, 8 * 1024 * 1024,
                max(30.0, float(timeout) * 2)).decode(
                    "utf-8", "replace")
    except urllib.error.HTTPError as e:
        status = e.code
        try:
            content_type = e.headers.get("Content-Type", "") \
                if getattr(e, "headers", None) else ""
            raw = read_capped_deadline(
                e, 1024 * 1024, 30.0).decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            raw = ""
        finally:
            e.close()
    if looks_like_captive_portal(raw, content_type):
        raise ConnectionError(captive_portal_line(
            "The provider answer"))
    try:
        parsed = json.loads(raw) if raw.strip() else None
    except ValueError:
        parsed = None
    return status, parsed if isinstance(parsed, (dict, list)) else None


def _post_json(url: str, key: str,
               payload: dict[str, Any],
               headers: dict[str, str] | None = None) -> tuple[int, Any]:
    """POSTs `payload` as JSON with the Bearer key. See the seam
    contract above."""
    return _request_json("POST", url, key, payload, CHAT_TIMEOUT_S,
                         headers=headers)


def _get_json(url: str, key: str,
                  timeout: float = MODELS_TIMEOUT_S,
                  headers: dict[str, str] | None = None) -> tuple[int, Any]:
    """GETs with the Bearer <redacted> See the seam contract above.
    ``timeout`` is the self-test's override (D-ERR-2: the key
    test budgets < 5 s); the default is the models timeout.
    ``headers`` replaces the Bearer set when given (Claude)."""
    return _request_json("GET", url, key, None, timeout,
                         headers=headers)


def _claude_headers(key: str) -> dict[str, str]:
    """Anthropic's auth headers (x-api-key + version, no Bearer)."""
    row = TEXT_PROVIDER_TABLE["claude"]
    return {
        "x-api-key": key,
        "anthropic-version": row.get("api_version", "2023-06-01"),
        "Accept": "application/json",
    }


def _error_detail(parsed: Any) -> str:
    """Groq's own words for a failure, when the body carries them."""
    if isinstance(parsed, dict):
        err = parsed.get("error")
        if isinstance(err, dict) and err.get("message"):
            return str(err["message"])
        if isinstance(err, str) and err:
            return err
        if parsed.get("message"):
            return str(parsed["message"])
    return ""


def _classify_http_error(status: int, parsed: Any,
                         provider: str = "groq") -> str:
    """The exact ERROR status line for an HTTP-level failure,
    the provider's own detail appended when there is any, capped
    at 300 chars overall (parity with live_client's ERROR cap).
    ``provider`` names the provider in the sentence — a failure
    is reported with its real cause, never paraphrased into a
    generic failure (10b honesty rule)."""
    name = _provider_display(provider)
    detail = _error_detail(parsed)
    if status == 401:
        line = (f"ERROR: {name} rejected that API key — it looks "
                "invalid or revoked. Check the key in Settings → Advanced.")
    elif status == 402:
        line = (f"ERROR: {name} says this key is out of credit — "
                "add credit at the provider, or switch to the on-PC brain.")
    elif status == 403:
        line = (f"ERROR: {name} refused that request — the key "
                "may not have access to this model.")
    elif status == 404:
        line = (f"ERROR: The model isn't served by {name} any more — "
                "pick a current model in Settings → Advanced.")
    elif status == 429:
        if _provider_id(provider) == "groq":
            line = ("ERROR: The Groq allowance is used up for now. "
                    "The free daily limit may be used up. "
                    "The on-PC brain serves until tomorrow.")
        else:
            line = (f"ERROR: The {name} allowance is used up for now. Too many "
                    "requests right now. Give it a moment and try again.")
    elif status >= 500:
        line = (f"ERROR: {name} is having trouble right now. "
                "This is not your connection or your key. "
                "Try again in a little while.")
    elif status == 200:
        line = (f"ERROR: {name} sent back a reply I couldn't read — "
                "nothing was run; try again.")
    else:
        line = (f"ERROR: {name} refused that request. Check "
                "the key and voice option in Settings, then "
                "try again.")
    if detail and status != 200:
        from ..plain_errors import sanitize_error_text

        clean = sanitize_error_text(detail, limit=160)
        if clean:
            line += f" {name} said: {clean}"
    return line[:300]


# ---------------------------------------------------------------------- #
# Plain-language provider errors (Phase 18 §4e, D-ERR-1/3).
# _classify_http_error above is the TURN's exact status line
# (pinned verbatim); this translator is the USER-facing layer:
# (kind, sentence, fix) in plain words, with no provider code
# in the sentence and the fix naming the next step. Kinds are
# the existing set (auth / model / quota / network / library /
# unknown) — no new kinds. The per-provider error map is the
# Phase 11 registry's (provider_row carries display +
# console_url); the built-in Groq/Gemini shapes below are the
# defaults, so the translator works before the registry
# lands. Translation happens at the provider boundary, once —
# the spoken error, the shown error and the logged error are
# the same sentence.
# ---------------------------------------------------------------------- #

# A 429 is ambiguous until the provider's error body names it:
# "insufficient_quota" is out of credit; "rate_limit_*" is a
# rate limit. A bare 429 says both, honestly.
_QUOTA_CREDIT_CODES = ("insufficient_quota", "quota_exceeded",
                       "billing", "out_of_credit")
_QUOTA_RATE_CODES = ("rate_limit_exceeded", "rate_limit_error",
                     "rate_limit", "too_many_requests")
_AUTH_CODES = ("invalid_api_key", "authentication_error",
               "unauthenticated", "invalid_key")
_MODEL_CODES = ("model_not_found", "not_found_error",
                "invalid_model", "model_not_available")


def _provider_error_code(parsed) -> str:
    """The provider's error code out of a parsed error body, or
    "". OpenAI-shaped bodies carry error.code / error.type;
    Anthropic carries error.type; Gemini carries error.status.
    A code the table does not know returns "" — the caller
    falls back to the status, never to a guessed kind."""
    if not isinstance(parsed, dict):
        return ""
    err = parsed.get("error")
    if isinstance(err, dict):
        for key in ("code", "type", "status"):
            value = err.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip().lower()
    value = parsed.get("type")
    if isinstance(value, str) and value.strip():
        return value.strip().lower()
    return ""


def _console_host(provider_row) -> str | None:
    """The provider console's hostname for a fix sentence
    ("add credit at platform.openai.com"), or None when the
    row carries no console URL. A raw URL is never spoken."""
    try:
        url = (provider_row or {}).get("console_url") or ""
        host = urllib.parse.urlparse(str(url)).hostname or ""
        return host.lower() or None
    except Exception:  # noqa: BLE001 — unparseable: no host
        return None


def translate_provider_error(provider, error, *, parsed=None,
                             model=None, provider_row=None):
    """(kind, sentence, fix) for a provider failure, in plain
    words. ``error`` is an HTTP status (int), a transport
    exception (URLError / OSError / TimeoutError), or an
    already-classified kind (str: "auth" | "model" | "quota" |
    "network" | "library" | "unknown" — e.g. from
    validate_token). ``parsed`` is the provider's error body
    when there is one (its error code distinguishes a 429 rate
    limit from out-of-credit). ``provider_row`` is the Phase 11
    registry row (display / console_url); without one the
    built-in Groq/Gemini wording is used. The sentence never
    contains a provider code (no "401"), never contains the
    key, and the fix never contains a raw URL (the row's URLs
    are for the GUI to link, not to speak)."""
    row = provider_row or {}
    pid = str(provider or "").strip().lower()
    display = (row.get("display") or "").strip()
    if not display:
        display = {"groq": "Groq", "gemini": "Gemini"}.get(pid) or pid \
            or "the provider"
    kind = "unknown"
    detail = ""
    if isinstance(error, bool):
        kind = "unknown"
    elif isinstance(error, int):
        if error in (401, 403):
            kind = "auth"
        elif error == 429:
            kind = "quota"
        elif error == 404:
            kind = "model"
        elif error >= 500:
            kind = "network"
        else:
            kind = "unknown"
    elif isinstance(error, (urllib.error.URLError, OSError,
                            TimeoutError)):
        kind = "network"
    elif isinstance(error, Exception):
        kind = "unknown"
    elif isinstance(error, str):
        if error.strip().lower() in (
                "auth", "model", "quota", "network", "library",
                "unknown"):
            kind = error.strip().lower()
    code = _provider_error_code(parsed)
    if code in _AUTH_CODES:
        kind = "auth"
    elif code in _MODEL_CODES:
        kind = "model"
    elif code in _QUOTA_CREDIT_CODES:
        kind = "quota"
        detail = "credit"
    elif code in _QUOTA_RATE_CODES:
        kind = "quota"
        detail = "rate"
    if kind == "auth":
        return (kind,
                "Your %s key was rejected — it looks invalid or "
                "revoked." % display,
                "Check the key in Settings → Advanced, or test it "
                "with one tap.")
    if kind == "quota" and detail == "credit":
        host = _console_host(row)
        where = "at %s" % host if host else "on %s's website" % display
        return (kind,
                "Out of credit on this %s key." % display,
                "Add credit %s, or switch to the local brain."
                % where)
    if kind == "quota":
        if detail == "rate":
            sentence = ("The %s rate limit was hit — too many "
                        "requests right now." % display)
        else:
            sentence = ("Too many requests, or out of credit, on "
                        "this %s key." % display)
        return (kind, sentence,
                "Give it a moment and try again — if it keeps "
                "failing, check the key in Settings → Advanced.")
    if kind == "model":
        name = (model or "").strip()
        sentence = ("The model '%s' doesn't exist on this key."
                    % name) if name else (
                        "That model doesn't exist on this key.")
        return (kind, sentence,
                "Pick another model in Settings → Advanced.")
    if kind == "network" and isinstance(error, int) and error >= 500:
        return (kind,
                "%s is having trouble right now - this is not "
                "your connection or your key." % display,
                "Try again in a little while, or switch to the "
                "local brain.")
    if kind == "network":
        return (kind,
                "Couldn't reach %s — check your connection and "
                "try again." % display,
                "Check the internet connection and try again.")
    if kind == "library":
        return (kind,
                "The %s connection broke on this PC." % display,
                "Restart VYUK and try again — if it keeps "
                "failing, the install needs repair.")
    if isinstance(error, int) and error == 200:
        return ("unknown",
                "The provider sent back a reply I couldn't read — "
                "nothing was run.",
                "Try again.")
    return ("unknown",
            "Something went wrong with %s — I don't know what."
            % display,
            "Try again, or switch to the local brain.")


class _GroqTurnError(Exception):
    """A brain turn failed at the HTTP layer; carries the exact
    status line the session should emit for it."""

    def __init__(self, status_line: str):
        super().__init__(status_line)
        self.status_line = status_line


# ---------------------------------------------------------------------- #
# Declaration translation: registry (Gemini-shaped) → OpenAI functions
# ---------------------------------------------------------------------- #

_TYPE_MAP = {
    "OBJECT": "object", "STRING": "string", "NUMBER": "number",
    "INTEGER": "integer", "BOOLEAN": "boolean", "ARRAY": "array",
}


def _convert_schema(node: Any) -> Any:
    """Recursively rewrites Gemini-style schema types to JSON-Schema
    case anywhere a "type" key appears — the same conversion
    core.local_client._convert_schema performs for Ollama. Every
    other field (description / enum / required / items / nested
    properties) passes through untouched."""
    if isinstance(node, dict):
        out = {}
        for key, value in node.items():
            if key == "type" and isinstance(value, str):
                out[key] = _TYPE_MAP.get(value.upper(), value.lower())
            else:
                out[key] = _convert_schema(value)
        return out
    if isinstance(node, list):
        return [_convert_schema(item) for item in node]
    return node


def openai_tools(declarations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Translates tools.get_declarations() into OpenAI
    function-calling format — a pure function.

    Field mapping, exactly: each declaration's `name` and
    `description` carry over verbatim; `parameters` is the
    declaration's schema after _convert_schema (Gemini's UPPERCASE
    schema types become JSON-Schema lowercase), with `type` /
    `properties` defaulted to an empty object schema when the
    declaration omits them; the wrapper adds {"type": "function",
    "function": {...}}. NOTHING else is dropped or renamed — enum,
    required, nested items and property descriptions all survive.
    """
    converted = []
    for decl in declarations:
        params = _convert_schema(
            decl.get("parameters") or {"type": "object", "properties": {}})
        if isinstance(params, dict):
            params.setdefault("type", "object")
            params.setdefault("properties", {})
        converted.append({
            "type": "function",
            "function": {
                "name": decl["name"],
                "description": decl.get("description", ""),
                "parameters": params,
            },
        })
    return converted


# ---------------------------------------------------------------------- #
# Claude translator (Phase 11) — the only non-OpenAI shape in v1.
# Anthropic's Messages API differs in four places; this is a pair of
# PURE functions at the boundary: the turn loop keeps consuming the
# OpenAI shape it already knows, and is never forked. A tool the
# translator cannot carry is a LOUD error at session start (a
# dropped tool is never silent). Request bodies are never logged —
# they contain prompt text (same rule as every provider, §5).
# ---------------------------------------------------------------------- #

ANTHROPIC_VERSION = "2023-06-01"


_ANTHROPIC_SCHEMA_TYPES = frozenset(
    ("string", "number", "integer", "boolean", "array", "object",
     "null"))


def _validate_anthropic_schema(schema: Any, tool_name: str) -> None:
    """Walk a tool's input schema and refuse any JSON Schema
    shape Anthropic cannot carry (a type outside the JSON
    Schema set — e.g. "function" — or a non-dict schema node).
    Recursive through properties/items. The translator's
    contract is loud errors, never a silently dropped tool."""
    if not isinstance(schema, dict):
        raise ValueError(
            f"Claude translator: tool {tool_name!r} has a "
            f"non-object schema — refusing to send it to Anthropic.")
    type_value = schema.get("type")
    if type_value is not None:
        types = (type_value if isinstance(type_value, list)
                 else [type_value])
        for value in types:
            if value not in _ANTHROPIC_SCHEMA_TYPES:
                raise ValueError(
                    f"Claude translator: tool {tool_name!r} uses "
                    f"schema type {value!r}, which Anthropic's "
                    f"Messages API cannot carry — refusing to send "
                    f"it rather than drop it silently.")
    for prop in (schema.get("properties") or {}).values():
        _validate_anthropic_schema(prop, tool_name)
    items = schema.get("items")
    if isinstance(items, dict):
        _validate_anthropic_schema(items, tool_name)
    elif isinstance(items, list):
        for item in items:
            _validate_anthropic_schema(item, tool_name)


def anthropic_tools(openai_tool_list: list[dict[str, Any]]
                    ) -> list[dict[str, Any]]:
    """OpenAI function tools → Anthropic's tools array (same JSON
    Schema, re-keyed: name / description / input_schema)."""
    out = []
    for tool in openai_tool_list or []:
        fn = tool.get("function") or {}
        name = fn.get("name", "")
        if not isinstance(name, str) or not name.strip():
            raise ValueError(
                "Claude translator: a tool definition has no name — "
                "refusing to send a nameless tool to Anthropic.")
        params = fn.get("parameters") or {}
        if not isinstance(params, dict):
            raise ValueError(
                f"Claude translator: tool {name!r} has no object schema — "
                "refusing to send it to Anthropic.")
        _validate_anthropic_schema(params, name)
        params = dict(params)
        params.setdefault("type", "object")
        params.setdefault("properties", {})
        out.append({"name": name,
                    "description": fn.get("description", ""),
                    "input_schema": params})
    return out


def _openai_content_to_blocks(content: Any) -> list[dict[str, Any]]:
    """One OpenAI message content → Anthropic content blocks."""
    if isinstance(content, str):
        return [{"type": "text", "text": content}] if content else []
    if isinstance(content, list):
        blocks: list[dict[str, Any]] = []
        for part in content:
            if not isinstance(part, dict):
                continue
            if part.get("type") == "text" and part.get("text"):
                blocks.append({"type": "text", "text": part["text"]})
            elif part.get("type") == "image_url":
                url = (part.get("image_url") or {}).get("url") or ""
                if url.startswith("data:") and ";base64," in url:
                    header, b64 = url.split(";base64,", 1)
                    mime = header[5:] or "image/jpeg"
                    blocks.append({"type": "image",
                                   "source": {"type": "base64",
                                              "media_type": mime,
                                              "data": b64}})
        return blocks
    return []


def openai_to_anthropic(messages: list[dict[str, Any]],
                        tools: list[dict[str, Any]] | None = None
                        ) -> tuple[str, list[dict[str, Any]],
                                   list[dict[str, Any]]]:
    """OpenAI messages (+ tools) → (system text, Anthropic messages,
    Anthropic tools). System messages become the top-level system
    field; assistant tool_calls become tool_use blocks; role:tool
    messages become role:user tool_result blocks. Pure."""
    system_parts: list[str] = []
    anthropic_msgs: list[dict[str, Any]] = []
    for msg in messages or []:
        role = msg.get("role")
        if role == "system":
            blocks = _openai_content_to_blocks(msg.get("content"))
            system_parts.extend(b["text"] for b in blocks
                                if b.get("type") == "text")
            continue
        if role == "assistant" and msg.get("tool_calls"):
            blocks = _openai_content_to_blocks(msg.get("content"))
            for call in msg["tool_calls"]:
                fn = call.get("function") or {}
                args = fn.get("arguments") or {}
                if isinstance(args, str):
                    try:
                        args = json.loads(args) if args.strip() else {}
                    except ValueError:
                        args = {}
                blocks.append({"type": "tool_use",
                               "id": call.get("id", ""),
                               "name": fn.get("name", ""),
                               "input": args if isinstance(args, dict)
                               else {}})
            anthropic_msgs.append({"role": "assistant",
                                   "content": blocks})
            continue
        if role == "tool":
            anthropic_msgs.append({
                "role": "user",
                "content": [{"type": "tool_result",
                             "tool_use_id": msg.get("tool_call_id", ""),
                             "content": msg.get("content") or ""}]})
            continue
        anthropic_msgs.append({
            "role": "user" if role == "user" else "assistant",
            "content": _openai_content_to_blocks(msg.get("content"))})
    return ("\n\n".join(system_parts), anthropic_msgs,
            anthropic_tools(tools or []))


def anthropic_to_openai(parsed: Any) -> dict[str, Any] | None:
    """A Claude Messages response → the OpenAI shape the turn loop
    consumes (choices[0].message.{content, tool_calls},
    finish_reason, usage.{prompt_tokens, completion_tokens}).
    None when the body is not a readable Messages response."""
    if not isinstance(parsed, dict):
        return None
    content = parsed.get("content")
    if not isinstance(content, list):
        return None
    text_parts: list[str] = []
    tool_calls: list[dict[str, Any]] = []
    for block in content:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "text" and block.get("text"):
            text_parts.append(block["text"])
        elif block.get("type") == "tool_use":
            tool_calls.append({
                "id": block.get("id", ""),
                "type": "function",
                "function": {
                    "name": block.get("name", ""),
                    "arguments": json.dumps(block.get("input") or {}),
                }})
    stop = str(parsed.get("stop_reason") or "")
    finish = "tool_calls" if stop == "tool_use" else "stop"
    usage = parsed.get("usage") or {}
    return {
        "choices": [{
            "message": {
                "role": "assistant",
                "content": "".join(text_parts) if text_parts else None,
                "tool_calls": tool_calls or None,
            },
            "finish_reason": finish,
        }],
        "usage": {
            "prompt_tokens": usage.get("input_tokens"),
            "completion_tokens": usage.get("output_tokens"),
        },
    }


def anthropic_vision_payload(image_bytes: bytes, mime_type: str,
                             question: str,
                             history: list[dict[str, Any]] | None = None,
                             system_prompt: str = "") -> dict[str, Any]:
    """The Messages-API vision request for one frame: system prompt
    (when given), recent TEXT history, then one user message with a
    text part + an Anthropic image block carrying the frame. No
    tools are offered — the vision turn answers the frame."""
    import base64

    mime = (mime_type or "image/jpeg").strip() or "image/jpeg"
    _system, msgs, _tools = openai_to_anthropic(
        ([{"role": "system", "content": system_prompt}]
         if system_prompt else [])
        + [{"role": m.get("role", "user"), "content": m.get("content")}
           for m in (history or [])
           if isinstance(m.get("content"), str)])
    msgs.append({
        "role": "user",
        "content": [
            {"type": "text", "text": question},
            {"type": "image",
             "source": {"type": "base64", "media_type": mime,
                        "data": base64.b64encode(image_bytes).decode(
                            "ascii")}},
        ],
    })
    payload: dict[str, Any] = {
        "model": _provider_model("claude"),
        "messages": msgs,
        "max_tokens": 1024,
    }
    if _system:
        payload["system"] = _system
    return payload


def _result_text(result: Any) -> str:
    """tools.execute() result → the string a tool message carries.
    core.local_client._result_to_text, imported lazily (the lite
    session's pattern — this module's own import stays cheap)."""
    from .local_client import _result_to_text

    return _result_to_text(result)


def _state_guard_for(user_text: str | None):
    """The brain guard's class->tool resolution, shared with the
    local brain (v5.43, B11): ONE map for every text brain, so a
    class can never widen on one engine and not the others.
    core.local_client._state_guard_for, imported lazily like
    _result_text above."""
    from .local_client import _state_guard_for as _shared

    return _shared(user_text)


# ---------------------------------------------------------------------- #
# Key validation (mirrors live_client.validate_api_key's contract)
# ---------------------------------------------------------------------- #

def validate_provider_key(provider: str, key: str,
                          model: str | None = None
                          ) -> tuple[bool, str, str]:
    """Cheapest real validation of a provider key.

    Returns (ok, kind, message) with kind one of
    "ok" | "auth" | "model" | "quota" | "network" | "http" — the
    same contract shape as live_client.validate_api_key. One GET
    /models where the provider has one. Claude (Q-05): try GET
    /v1/models first; when Anthropic answers 404 (no list-models
    endpoint), fall back to a minimal Messages call (max_tokens 1,
    one word) — the cheapest validation that proves the key, and
    the test NEVER sends real prompt text. Sync — call it off the
    UI thread. The key is never logged."""
    provider = _provider_id(provider)
    name = _provider_display(provider)
    key = (key or "").strip()
    if not key:
        return (False, "auth", "No API key to test.")
    model = (model or "").strip() or _provider_model(provider)
    row = _provider_row(provider)
    if _provider_shape(provider) == "messages":
        return _validate_claude_key(key, model, name, row)
    try:
        status, parsed = _get_json(row["models_url"], key)
    except (urllib.error.URLError, OSError) as e:
        return (False, "network",
                f"Couldn't reach {name} to test the key: {str(e)[:200]}")
    if status == 200 and isinstance(parsed, dict):
        ids = [m.get("id") for m in (parsed.get("data") or [])
               if isinstance(m, dict)]
        if model in ids:
            return (True, "ok",
                    f"{name} key works — {model} is available on this key.")
        return (True, "ok",
                f"{name} key works — but {model} isn't in the list this "
                f"key can use ({len(ids)} models listed), so pick "
                f"another {name} model in Settings.")
    if status in (401, 403):
        return (False, "auth",
                f"{name} rejected this key ({status}) — it looks "
                f"invalid or revoked.")
    if status == 429:
        return (False, "quota",
                f"{name} rate-limited the key test ({status}) — the key "
                f"may be fine; try again in a moment.")
    detail = _error_detail(parsed)
    message = f"{name} answered the key test with HTTP {status}."
    if detail:
        message += f" {name} said: {detail}"
    return (False, "http", message[:300])


def test_provider_key(provider, *, provider_row=None,
                      timeout: float = 5.0):
    """One-tap key self-test (Phase 18 §4e, D-ERR-2): the
    provider's cheapest real validation, one call, one
    sentence — (ok, kind, sentence) in the same words a real
    failure would use, so the test result is what the user
    pastes to support (kind + sentence, never the key).
    Gemini: validate_token (one metadata GET, proves the token
    authenticates and the model exists, no Live session).
    Groq: validate_groq_key's contract, verbatim (its kinds are
    ok / auth / network / http — the text door's existing set;
    the translator's plain-words kinds apply to the generic
    providers and the boundary, not to Groq's pinned test).
    Every other OpenAI-shaped provider: one GET on the models
    list — the key works when the list comes back, and the
    sentence names whether the provider's default model is on
    it. ``provider_row`` is the Phase 11 registry row (display
    / models_url / key_env / default_model); without one only
    the built-ins (gemini, groq) can be tested. The key is resolved here, never taken as
    an argument, never logged — and the test's request is
    recorded only as a ``key-test`` egress entry (§1), never
    as a cost-ledger turn. The entry records the test ATTEMPT
    (a credential existed and the test ran), not a proven byte
    count: a network failure or an allowlist refusal still
    records the attempt, since the attempt is itself the
    auditable event; no credential, no entry (nothing was
    sent, nothing ran). Budget: one call, < 5 s (a timeout
    reports as `network`, never a hang). Sync — call it off
    the UI thread."""
    row = provider_row or {}
    pid = str(provider or "").strip().lower()
    display = (row.get("display") or "").strip()
    if not display:
        display = {"groq": "Groq", "gemini": "Gemini"}.get(pid) or pid
    if pid == "gemini":
        try:
            from .. import gemini_oauth as _go
        except Exception:  # noqa: BLE001 — no Gemini door
            return (False, "library",
                    "The Google sign-in isn't available in this "
                    "build.")
        if not _go.is_signed_in():
            return (False, "auth", "Not signed in with Google yet.")
        # A credential exists and the test runs: the attempt is
        # the egress entry (the test's request, §1 key-test) —
        # recorded whether the GET itself succeeds or not. No
        # credential, no entry: nothing was sent.
        _ledger_egress("key-test", "key-test",
                       purpose="key self-test")
        return _go.validate_token()
    if pid == "groq":
        key = _groq_api_key()
        if not key:
            return (False, "auth", "No API key to test.")
        _ledger_egress("key-test", "key-test",
                       purpose="key self-test")
        try:
            return validate_groq_key(key)
        except ValueError as exc:
            # D-KEY-5: the allowlist refused the host (a wiring
            # bug, not a key problem) — a plain sentence, never
            # a traceback out of the test button.
            return (False, "unknown", str(exc)[:300])
    models_url = (row.get("models_url") or "").strip()
    key_env = (row.get("key_env") or "").strip()
    if not models_url or not key_env:
        return (False, "unknown",
                "No key test is wired for %s yet." % display)
    # The row's key_env is a registry env name, not necessarily
    # a spec key in this tree (the merged tree's spec carries
    # it) — so this read goes through config_spec.env_unregistered
    # (which never raises for a non-spec key). The C-V5 closure
    # (tests/test_gaps21.py) forbids a direct os.environ read in
    # this module. .env values are loaded into os.environ at
    # startup, so this sees them too.
    key = (config_spec.env_unregistered(key_env) or "").strip()
    if not key:
        return (False, "auth",
                "No %s key saved — add one in Settings → Advanced."
                % display)
    _ledger_egress("key-test", "key-test",
                   purpose="key self-test")
    try:
        status, parsed = _get_json(models_url, key, timeout)
    except ValueError as exc:
        # D-KEY-5: the allowlist refused the host (a wiring
        # bug, not a key problem) — a plain sentence, never a
        # traceback out of the test button.
        return (False, "unknown", str(exc)[:300])
    except (urllib.error.URLError, OSError) as exc:
        _kind, sentence, _fix = translate_provider_error(
            pid, exc, provider_row=row)
        return (False, _kind, sentence)
    if status == 200 and isinstance(parsed, dict):
        ids = [m.get("id") for m in (parsed.get("data") or [])
               if isinstance(m, dict)]
        default = (row.get("default_model") or "").strip()
        if default and default in ids:
            return (True, "ok",
                    "%s key works — %s is available on this key."
                    % (display, default))
        if default:
            return (True, "ok",
                    "%s key works — but %s isn't in the list this "
                    "key can use (%d models listed), so pick "
                    "another model in Settings."
                    % (display, default, len(ids)))
        return (True, "ok",
                "%s key works — %d models listed on this key."
                % (display, len(ids)))
    _kind, sentence, _fix = translate_provider_error(
        pid, status, parsed=parsed, provider_row=row)
    return (False, _kind, sentence)
def _validate_claude_key(key: str, model: str, name: str,
                         row: dict) -> tuple[bool, str, str]:
    """Claude key validation: GET /v1/models first (Q-05 — whether
    Anthropic serves one is decided by the answer, not by this
    plan), else a minimal Messages call."""
    headers = _claude_headers(key)
    try:
        status, parsed = _get_json(row["models_url"], key,
                                   headers=headers)
    except (urllib.error.URLError, OSError) as e:
        return (False, "network",
                f"Couldn't reach {name} to test the key: {str(e)[:200]}")
    if status == 200 and isinstance(parsed, dict):
        ids = [m.get("id") for m in (parsed.get("data") or [])
               if isinstance(m, dict)]
        if not ids or model in ids:
            return (True, "ok",
                    f"{name} key works — {model} is available on this key.")
        return (True, "ok",
                f"{name} key works — but {model} isn't in the list this "
                f"key can use ({len(ids)} models listed), so pick "
                f"another {name} model in Settings.")
    if status in (401, 403):
        return (False, "auth",
                f"{name} rejected this key ({status}) — it looks "
                f"invalid or revoked.")
    if status != 404:
        detail = _error_detail(parsed)
        message = f"{name} answered the key test with HTTP {status}."
        if detail:
            message += f" {name} said: {detail}"
        return (False, "http", message[:300])
    # 404: no list-models endpoint — minimal Messages call.
    try:
        status, parsed = _post_json(
            row["chat_url"], key,
            {"model": model, "max_tokens": 1,
             "messages": [{"role": "user", "content": "ping"}]},
            headers=headers)
    except (urllib.error.URLError, OSError) as e:
        return (False, "network",
                f"Couldn't reach {name} to test the key: {str(e)[:200]}")
    if status == 200:
        return (True, "ok",
                f"{name} key works — {model} answered the test call.")
    if status in (401, 403):
        return (False, "auth",
                f"{name} rejected this key ({status}) — it looks "
                f"invalid or revoked.")
    if status == 429:
        return (False, "quota",
                f"{name} rate-limited the key test ({status}) — the key "
                f"may be fine; try again in a moment.")
    detail = _error_detail(parsed)
    message = f"{name} answered the key test with HTTP {status}."
    if detail:
        message += f" {name} said: {detail}"
    return (False, "http", message[:300])


def validate_groq_key(key: str,
                      model: str | None = None) -> tuple[bool, str, str]:
    """Cheapest real validation of a Groq key: one GET /models.
    Kept as the Groq spelling of validate_provider_key (existing
    callers + tests) — same (ok, kind, message) contract."""
    return validate_provider_key("groq", key, model)


def _parse_groq_goal_reply(content: str) -> dict[str, Any] | None:
    """Parse ONE run_goal action from a Groq content reply
    (v5.49, programme item 29).

    JSON-in-text tolerant (a raw_decode scan over every "{" —
    prose and code fences around the object are fine): the first
    decisive object wins — {"done": summary} ends the goal,
    {"tool"/"name": ..., "arguments"/"args": {...}} (optionally
    with a free-text "expect") is the next action. An object that
    NAMES a tool is decisive: an unknown name returns None (the
    planner then stops honestly). Plain speech / unparseable
    replies return None."""
    if not content:
        return None
    try:
        valid_names: set[str] | None = {
            decl["name"] for decl in tools.get_declarations()}
    except Exception:  # noqa: BLE001 — the planner validates too
        valid_names = None

    def _from_obj(obj: Any) -> tuple[dict[str, Any] | None, bool]:
        if not isinstance(obj, dict):
            return None, False
        if obj.get("done"):
            return {"done": str(obj["done"])}, True
        name = obj.get("tool") or obj.get("name")
        if not isinstance(name, str) or not name:
            return None, False
        if valid_names is not None and name not in valid_names:
            return None, True  # unknown tool → None, per item 29
        args = obj.get("arguments", obj.get("args", {}))
        if isinstance(args, str):
            try:
                args = json.loads(args) if args.strip() else {}
            except ValueError:
                return None, True
        if args is None:
            args = {}
        if not isinstance(args, dict):
            return None, True
        action: dict[str, Any] = {"tool": name, "args": args}
        expect = obj.get("expect")
        if isinstance(expect, str) and expect.strip():
            action["expect"] = expect
        return action, True

    decoder = json.JSONDecoder()
    for start, ch in enumerate(content):
        if ch != "{":
            continue
        try:
            obj, _end = decoder.raw_decode(content[start:])
        except ValueError:
            continue
        parsed, decisive = _from_obj(obj)
        if decisive:
            return parsed
    return None


# ---------------------------------------------------------------------- #
# The session
# ---------------------------------------------------------------------- #

def _validate_tool_exchanges(msgs: list[dict[str, Any]]
                             ) -> list[dict[str, Any]]:
    """Turn-truthfulness (6th-B04): drop partial tool exchanges whole.

    Walks messages in order. An assistant message's tool calls are
    kept only when the immediately following tool messages cover
    EXACTLY its tool_call_ids (multiset equality — every call gets
    its response, no stray extras). A leading orphan tool message,
    a call group missing any response, or a group with stray extra
    responses is dropped whole — never half-retained — and
    validation continues after it. Plain user/assistant messages
    pass through untouched; a complete exchange passes through
    byte-identical.

    Distinct from the fifth audit's retracted trimming claim:
    that retraction stands for _cap_history orphans as a reported
    bug. This is the completeness validation both trimmers now
    enforce, so no outgoing request can carry a tool call without
    all of its required responses.
    """
    out: list[dict[str, Any]] = []
    i = 0
    while i < len(msgs):
        msg = msgs[i]
        role = msg.get("role")
        if role == "tool":
            # Orphan: its call is gone; drop, never keep alone.
            i += 1
            continue
        calls = msg.get("tool_calls") if role == "assistant" else None
        if not calls:
            out.append(msg)
            i += 1
            continue
        ids = [c.get("id", "") for c in calls]
        following: list[dict[str, Any]] = []
        j = i + 1
        while j < len(msgs) and msgs[j].get("role") == "tool":
            following.append(msgs[j])
            j += 1
        fids = [m.get("tool_call_id", "") for m in following]
        if sorted(fids) == sorted(ids):
            out.append(msg)
            out.extend(following)
        # Else: drop the assistant message AND its partial/stray
        # tool messages — the whole exchange, never half of it.
        i = j
    return out
