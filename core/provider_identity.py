"""Explicit provider identity (Phase 1, C09).

Before this module, provider identity was inferred ad hoc in three
places that could disagree silently:

- ``gui/window_brain.py`` ``_brain_engine`` normalized anything not
  ``gemini``/``local`` to ``gemini``;
- ``core/brain/brain.py`` ``start()`` picked the cloud provider from
  ``config.cloud_provider`` with its own inline ``groq``-else-``gemini``
  rule;
- ``core/config.py`` ``selected_provider()`` (Phase 0, C01) resolved
  the same question a third way.

This module is the single pure resolver. It imports nothing from
the package (no import cycles, no Qt, no config object): callers
pass the two raw config strings and get back one explicit answer.

DISPATCH IS UNCHANGED. An unrecognized cloud-provider value still
resolves to ``gemini`` — that is the pre-existing behaviour of both
``brain.py`` and ``config.selected_provider()``. What changes is
that the normalization is now VISIBLE: ``normalized`` is True
whenever the raw value was not itself a recognized provider, so
callers (and the GUI) can say so instead of silently presenting a
default as if it were the pick. A test pins that this resolver
agrees with ``config.selected_provider()`` across the input matrix,
so the two can never drift apart unnoticed again.

GAPS-22 (B-V3): engine identity is a type, not a bare string.
``Engine`` is a ``str`` enum, so every existing ``== "local"``
comparison and JSON dump keeps working unchanged — but dispatch
and the session surface now compare against ``Engine`` members,
and no caller identifies an engine by a class name.
"""

import enum


class Engine(str, enum.Enum):
    """The one engine identity (GAPS-22, B-V3).

    A ``str`` enum on purpose: ``Engine.GEMINI == "gemini"`` and
    ``json.dumps(Engine.GEMINI)`` both behave exactly like the
    plain strings this module used to return, so every existing
    reader (provider_status, the GUI, the config agreement test)
    is unaffected — while new code dispatches on the type, and
    the four session classes declare which engine they serve
    (see ``core/brain/engine_session.py``).
    """

    GEMINI = "gemini"
    GROQ = "groq"
    LOCAL = "local"
    # Wave 2 Track A (Phase 11, BYOK): one member per text-chat
    # provider. A ``str`` enum on purpose (see the class docstring):
    # ``Engine.OPENAI == "openai"`` and JSON dumps behave exactly
    # like the plain strings dispatch used to carry.
    OPENAI = "openai"
    CLAUDE = "claude"
    XAI = "xai"
    MISTRAL = "mistral"
    DEEPSEEK = "deepseek"

    def __str__(self) -> str:
        # A plain str-Enum str()s as "Engine.GEMINI" — which would
        # break every str(_engine) / f"{provider}" / .lower()
        # consumer (notably the GUI's engine reads). The value
        # is the identity, so str() is the value.
        return self.value


GEMINI = Engine.GEMINI
GROQ = Engine.GROQ
LOCAL = Engine.LOCAL
OPENAI = Engine.OPENAI
CLAUDE = Engine.CLAUDE
XAI = Engine.XAI
MISTRAL = Engine.MISTRAL
DEEPSEEK = Engine.DEEPSEEK

#: Every provider the resolver can return. Anything else in config
#: is a misspelling or a stale value, never a further provider.
PROVIDERS = (GEMINI, GROQ, LOCAL, OPENAI, CLAUDE, XAI, MISTRAL, DEEPSEEK)

#: The text-chat providers — every provider a BYOK key can serve.
#: (Gemini keeps its own live-audio path and is NOT a row here.)
TEXT_PROVIDERS = (GROQ, OPENAI, CLAUDE, XAI, MISTRAL, DEEPSEEK)


# Wave 2 Track A (Phase 11, BYOK) — the provider table (data, not
# code). One row per text-chat provider; OpenAI-shaped rows differ
# ONLY in base URL, key, model, and rates — the session, turn loop,
# tool translation, history discipline, timeouts, and error buckets
# are shared verbatim. Claude is the one row with shape "messages"
# (the translator lives in core/voice/cloud_text_helpers.py).
# This table lives HERE, not in the cloud-text family, because four
# modules need it without an import cycle: the cloud-text session,
# config (the single key-resolution source), engine_health
# (pre-flight), and the GUI (provider picker + BYOK card). This
# module imports nothing, so all four can import it safely.
# Model ids and rates are CONFIG / PRICE-TABLE data, not code:
# defaults are config fields (see core/config_spec.py) and rates
# live in core/byok_price_table.json (versioned, dated, sourced);
# the rates below are the runtime values and tests assert they
# agree with the JSON. Prices checked 2026-12-05 at build time
# (see ~/workspace/VYUK-code-gaps/wave2-track-a-build-record.md);
# a price here is a planning figure, never a billing promise.
TEXT_PROVIDER_TABLE = {
    "groq": {
        "display": "Groq",
        "shape": "openai",
        "chat_url": "https://api.groq.com/openai/v1/chat/completions",
        "models_url": "https://api.groq.com/openai/v1/models",
        "key_env": "GROQ_API_KEY",
        "key_field": "groq_api_key",
        "model_env": "GROQ_MODEL",
        "model_field": "groq_model",
        "default_model": "llama-3.3-70b-versatile",
        "fast_model": "llama-3.1-8b-instant",
        "vision_model": "meta-llama/llama-4-scout-17b-16e-instruct",
        "rate_in_per_m": 0.59,
        "rate_out_per_m": 0.79,
        "console_url": "https://console.groq.com",
        "key_url": "https://console.groq.com/keys",
        # Free tier is a rate limit, not a budget — so no monthly
        # cap is required before first use (R-18-4 builder decision
        # D-A3 in the build record).
        "needs_cap": False,
        "cost_line": ("Free tier: rate-limited, no bill (30 requests/min, "
                      "1,000 requests/day). Paid: $0.59/$0.79 per 1M tokens."),
        "data_note": "Prompt text + tool calls go to Groq's servers.",
        "retention": "Groq retains API data per its policy for abuse monitoring.",
        "extra_payload": {},
    },
    "openai": {
        "display": "OpenAI",
        "shape": "openai",
        "chat_url": "https://api.openai.com/v1/chat/completions",
        "models_url": "https://api.openai.com/v1/models",
        "key_env": "OPENAI_API_KEY",
        "key_field": "openai_api_key",
        "model_env": "OPENAI_MODEL",
        "model_field": "openai_model",
        "default_model": "gpt-6.1-terra",
        "fast_model": "gpt-6-luna",
        "vision_model": "gpt-6.1-terra",
        "rate_in_per_m": 1.0,
        "rate_out_per_m": 5.0,
        "console_url": "https://platform.openai.com",
        "key_url": "https://platform.openai.com/api-keys",
        "needs_cap": True,
        "cost_line": "You pay OpenAI directly — $1/$5 per 1M tokens on Terra. Check usage at platform.openai.com.",
        "data_note": "Prompt text + tool calls go to OpenAI's servers.",
        "retention": "OpenAI retains API data per its policy for abuse monitoring.",
        # Q-03 (verified 2026-12-05): GPT-6.1-family tool calling
        # needs the Responses API, or Chat Completions with
        # reasoning_effort none. VYUK sends none so Chat
        # Completions function calling works; a live key must
        # still prove it on Terra at field check.
        "extra_payload": {"reasoning_effort": "none"},
    },
    "claude": {
        "display": "Anthropic Claude",
        "shape": "messages",
        "chat_url": "https://api.anthropic.com/v1/messages",
        "models_url": "https://api.anthropic.com/v1/models",
        "key_env": "CLAUDE_API_KEY",
        "key_field": "claude_api_key",
        "model_env": "CLAUDE_MODEL",
        "model_field": "claude_model",
        "default_model": "claude-sonnet-5-5",
        "fast_model": "claude-haiku-5-5",
        "vision_model": "claude-sonnet-5-5",
        "rate_in_per_m": 2.0,
        "rate_out_per_m": 10.0,
        "console_url": "https://console.anthropic.com",
        "key_url": "https://console.anthropic.com/settings/keys",
        "needs_cap": True,
        "cost_line": "You pay Anthropic directly — $2/$10 per 1M tokens on Sonnet 5.5. Check usage at console.anthropic.com.",
        "data_note": "Prompt text + tool calls go to Anthropic's servers.",
        "retention": "Anthropic retains API data per its policy.",
        "extra_payload": {},
        "api_version": "2023-06-01",
    },
    "xai": {
        "display": "xAI Grok",
        "shape": "openai",
        "chat_url": "https://api.x.ai/v1/chat/completions",
        "models_url": "https://api.x.ai/v1/models",
        "key_env": "XAI_API_KEY",
        "key_field": "xai_api_key",
        "model_env": "XAI_MODEL",
        "model_field": "xai_model",
        "default_model": "grok-4.7",
        "fast_model": "grok-4.3",
        "vision_model": "grok-4.7",
        "rate_in_per_m": 2.0,
        "rate_out_per_m": 6.0,
        "console_url": "https://console.x.ai",
        "key_url": "https://console.x.ai",
        "needs_cap": True,
        "cost_line": ("You pay xAI directly — $2/$6 per 1M tokens on Grok 4.7 "
                      "below 200K prompt tokens; at or above 200K the whole "
                      "request doubles to $4/$12. Check usage at console.x.ai."),
        "data_note": "Prompt text + tool calls go to xAI's servers.",
        "retention": "xAI retains requests/responses 30 days for abuse monitoring.",
        "extra_payload": {},
    },
    "mistral": {
        "display": "Mistral",
        "shape": "openai",
        "chat_url": "https://api.mistral.ai/v1/chat/completions",
        "models_url": "https://api.mistral.ai/v1/models",
        "key_env": "MISTRAL_API_KEY",
        "key_field": "mistral_api_key",
        "model_env": "MISTRAL_MODEL",
        "model_field": "mistral_model",
        "default_model": "mistral-large-latest",
        "fast_model": "mistral-small-latest",
        "vision_model": "mistral-large-latest",
        "rate_in_per_m": 0.7,
        "rate_out_per_m": 2.1,
        "console_url": "https://console.mistral.ai",
        "key_url": "https://console.mistral.ai/api-keys",
        "needs_cap": True,
        "cost_line": "You pay Mistral directly — $0.70/$2.10 per 1M tokens on Large (latest). Check usage at console.mistral.ai.",
        "data_note": "Prompt text + tool calls go to Mistral's servers (EU company).",
        "retention": "Mistral retains API data per its policy.",
        "extra_payload": {},
    },
    "deepseek": {
        "display": "DeepSeek",
        "shape": "openai",
        "chat_url": "https://api.deepseek.com/v1/chat/completions",
        "models_url": "https://api.deepseek.com/v1/models",
        "key_env": "DEEPSEEK_API_KEY",
        "key_field": "deepseek_api_key",
        "model_env": "DEEPSEEK_MODEL",
        "model_field": "deepseek_model",
        "default_model": "deepseek-flash",
        "fast_model": "deepseek-flash",
        "vision_model": "deepseek-flash",
        "rate_in_per_m": 0.3,
        "rate_out_per_m": 1.2,
        "console_url": "https://platform.deepseek.com",
        "key_url": "https://platform.deepseek.com/api_keys",
        "needs_cap": True,
        "cost_line": ("You pay DeepSeek directly — $0.15/$0.60 per 1M tokens "
                      "off-peak, $0.30/$1.20 at peak (Mon–Fri UTC 01:00–04:00 "
                      "& 06:00–10:00). Check usage at platform.deepseek.com."),
        "data_note": "Prompt text + tool calls go to DeepSeek's servers (China — jurisdiction named plainly).",
        "retention": "DeepSeek retains API data per its policy.",
        "extra_payload": {},
    },
}


def text_provider_row(provider: str) -> dict | None:
    """The provider-table row for a text provider id, or None
    when the id names no text provider (Gemini / local / unknown)."""
    return TEXT_PROVIDER_TABLE.get(str(provider or "").strip().lower())


def is_text_provider(provider: str) -> bool:
    """True when the id names a BYOK text-chat provider."""
    return text_provider_row(provider) is not None


def ledger_destination(provider: str) -> str:
    """The privacy-ledger destination enum for a cloud turn on
    this provider. Groq and Gemini have their own enum values;
    every BYOK provider rides the "byok:<provider>" form the
    ledger sentence table already knows, so a BYOK turn is
    labelled with the provider it actually went to instead of
    rendering as unlabelled egress. An empty id reads as groq,
    the cloud-text default."""
    pid = str(provider or "").strip().lower() or "groq"
    if pid in ("groq", "gemini"):
        return pid + "-cloud"
    return "byok:" + pid


def _clean(value) -> str:
    return str(value or "").strip().lower()


def resolve_provider(engine, cloud_provider) -> dict:
    """Resolve (engine, cloud_provider) to one explicit provider.

    Returns a dict with:

    - ``provider``: an ``Engine`` member (``LOCAL`` | ``GROQ`` |
      ``GEMINI`` | ``OPENAI`` | ``CLAUDE`` | ``XAI`` | ``MISTRAL`` |
      ``DEEPSEEK``) — a ``str`` enum, so ``== "local"`` and JSON
      dumps behave exactly as before.
    - ``normalized``: True when the raw inputs did not themselves
      name the returned provider (an unrecognized cloud value fell
      back to gemini, or a non-local engine value rode the cloud
      path). False when the inputs named the provider directly.
    - ``raw_engine`` / ``raw_cloud_provider``: the cleaned inputs,
      so a diagnostic can name what was actually configured.
    - ``requested_cloud``: True when the engine asked for a cloud
      brain at all (engine != local), regardless of which one.
    """
    raw_engine = _clean(engine)
    raw_cloud = _clean(cloud_provider)
    if raw_engine == LOCAL:
        return {
            "provider": LOCAL,
            "normalized": False,
            "raw_engine": raw_engine,
            "raw_cloud_provider": raw_cloud,
            "requested_cloud": False,
        }
    if raw_cloud == GROQ:
        provider, normalized = GROQ, False
    elif raw_cloud == GEMINI:
        provider, normalized = GEMINI, False
    elif raw_cloud in ("openai", "claude", "xai", "mistral", "deepseek"):
        # Wave 2 Track A (Phase 11): a value naming a real BYOK
        # provider resolves to it directly — it is NOT silently
        # substituted. A missing key for it is a pre-flight /
        # fallback matter (honest reason, local serves), never a
        # quiet switch to Gemini (plan reconciliation R-FALLBACK /
        # issue A-02: silent-normalize survives ONLY for values
        # that were never a provider name).
        provider, normalized = Engine(raw_cloud), False
    else:
        # Unrecognized cloud value: dispatch keeps serving gemini
        # (the pre-existing rule), but the caller must be able to
        # see that a default was substituted for a bad value.
        provider, normalized = GEMINI, True
    return {
        "provider": provider,
        "normalized": normalized,
        "raw_engine": raw_engine,
        "raw_cloud_provider": raw_cloud,
        "requested_cloud": True,
    }
