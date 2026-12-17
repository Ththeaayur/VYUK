"""Phase 18 voice surfaces (Wave 3c wiring fix, W-16/W-18/W-19/W-20/W-21;
Wave 4a adds W-70) plus the Wave 4c commercial status read (W-68).

The voice tools the Phase 18 BYOK/accounts surfaces were
missing. Each handler is a thin voice read over a production
seam that already existed — nothing here invents a meter, a key
test, a delete, a disconnect, a connect, or a privacy row; it
only makes the existing one reachable by voice, through the one
funnel.

  get_spend_meter   (W-16, T0 read) — byok_spend_meter
  test_provider_key (W-18, T0 read) — test_provider_key
  delete_api_key    (W-19, T3)      — config.delete_api_key
  disconnect_google (W-20, T3)      — google_signin.disconnect_all
  compare_providers (W-21, T0 read) — provider_privacy_rows
  connect_google    (W-70, T2, Wave 4a) — google_signin.connect_all

  google_connection_status (W-68, T0 read, Wave 4c) —
      google_services_token.is_connected_live: the LIVE
      "Is Google connected?" — a stored token that Google
      revoked answers No here, not Connected.

Tiers (core/funnel/tool_classification.py): the two reads are
reads; delete_api_key is T3 per the owner decision D-19 (the
census change was approved as +1 tool, T3); disconnect_google
is T3 — its revoke reaches Google and cannot be unsent. Both
T3 tools carry an inherent destination there (D-RISK-2), so the
confirm ask always names what it is about.

The cap half of this wave (W-15) needs no tool: the cap keys
live on the app_settings allowlist (core/app_settings.py).
Smart routing (W-17) needs no tool either: it is session
behaviour in core/voice/cloud_text_turn.py.
"""

from __future__ import annotations

#: The BYOK providers, in provider-table order. Gemini is NOT
#: one — its credential is the OAuth sign-in, not a key, and its
#: use is free, so it has no spend meter and no key to test or
#: delete by this module's tools.
BYOK_PROVIDERS: tuple[str, ...] = (
    "groq", "openai", "claude", "xai", "mistral", "deepseek",
)

#: Every provider a voice phrase may name, for the refusal that
#: lists them.
ALL_VOICE_PROVIDERS: tuple[str, ...] = (
    "groq", "openai", "claude", "xai", "mistral", "deepseek",
    "gemini",
)


def _provider_display(provider: str) -> str:
    """The spoken display name for a provider id."""
    from .provider_identity import TEXT_PROVIDER_TABLE

    row = TEXT_PROVIDER_TABLE.get(provider)
    if row is not None:
        return str(row.get("display") or provider)
    return {"gemini": "Gemini"}.get(provider, provider)


def _default_provider() -> str:
    """The provider a bare voice phrase means: the selected cloud
    provider when it is a BYOK provider, else Groq (the default
    cloud provider). Gemini and local never default here — Gemini
    is free (no meter, no key), and local has no provider at all."""
    from .config import config

    selected = config.selected_provider()
    if selected in BYOK_PROVIDERS:
        return selected
    return "groq"


def _resolve_provider(value, *, allow_gemini: bool = False):
    """(provider_id, error) — the provider a voice phrase names.

    Empty means the default provider. A name that is not a
    provider at all is an honest refusal listing the names that
    are. Gemini is refused unless the caller allows it (the key
    test does — the sign-in is its credential; the meter does
    not — Gemini is free and has no meter)."""
    raw = str(value or "").strip().lower()
    if not raw:
        return _default_provider(), None
    # Spoken display names ("Anthropic Claude", "xAI Grok") resolve
    # to their ids, like the app_settings provider matcher.
    from .provider_identity import TEXT_PROVIDER_TABLE

    for pid, row in TEXT_PROVIDER_TABLE.items():
        display = str(row.get("display") or "").strip().lower()
        if raw in (pid, display):
            return pid, None
    if raw == "gemini":
        if allow_gemini:
            return "gemini", None
        return None, (
            "Gemini is free through the Google sign-in — there is "
            "no spend meter for it. The meter covers the BYOK "
            "providers: Groq, OpenAI, Anthropic Claude, xAI Grok, "
            "Mistral, and DeepSeek.")
    if raw == "local":
        return None, (
            "The on-PC brain has no provider and no spend — "
            "nothing to measure. The meter covers the BYOK "
            "providers: Groq, OpenAI, Anthropic Claude, xAI Grok, "
            "Mistral, and DeepSeek.")
    names = ", ".join(_provider_display(pid)
                      for pid in ALL_VOICE_PROVIDERS)
    return None, (f"I don't know a provider called '{value}'. "
                  f"The providers are: {names}.")


def _money(value) -> str:
    """A dollar figure, spoken-friendly: "$4.25", "$10"."""
    return "$%g" % float(value)


# ----------------------------------------------------------------------
# W-16 — the spend meter, read back by voice
# ----------------------------------------------------------------------

def get_spend_meter(provider: str = "") -> str:
    """"How much have I spent?" — spend so far + cap remaining,
    spoken. The figures are the meter's ESTIMATEs (the price
    table's rates, per-provider spend attributed by model
    prefix); a ledger that cannot be read reports spend unknown,
    never spend zero."""
    from .voice.cloud_text_helpers import byok_spend_meter

    pid, error = _resolve_provider(provider)
    if error is not None:
        return error
    meter = byok_spend_meter(pid)
    display = meter.get("display") or _provider_display(pid)
    if meter.get("error") or meter.get("spent_usd") is None:
        detail = meter.get("error") or "the ledger could not be read"
        return (f"I couldn't read the {display} spend meter "
                f"({detail}) — your spend is unknown, not zero.")
    spent = float(meter["spent_usd"])
    cap = meter.get("cap_usd")
    if cap is None:
        return (f"{display}: {_money(spent)} spent this month, "
                "and no cap is set — set one in Settings → "
                "Advanced, or say \"set my "
                f"{display} cap to ten dollars\".")
    remaining = meter.get("remaining_usd")
    if remaining is None:
        remaining = float(cap) - spent
    line = (f"{display}: {_money(spent)} spent this month of a "
            f"{_money(cap)} cap — {_money(remaining)} remaining.")
    projected = meter.get("projected_usd")
    if projected is not None:
        line += (f" At this pace you'd reach about "
                 f"{_money(projected)} by month-end.")
    if meter.get("price_table_stale"):
        line += (" (The price table is stale, so these are rough "
                 "estimates.)")
    return line


# ----------------------------------------------------------------------
# W-18 — the key self-test, by voice
# ----------------------------------------------------------------------

def test_provider_key_voice(provider: str = "") -> str:
    """\"Test my OpenAI key\" — "Key works" / "Key fails:
    <plain-language reason>". The key itself is never spoken,
    logged, or returned: the test resolves it internally, and
    the sentence is the test's own verdict."""
    from .provider_identity import text_provider_row
    from .voice.cloud_text_helpers import test_provider_key

    pid, error = _resolve_provider(provider, allow_gemini=True)
    if error is not None:
        return error
    row = text_provider_row(pid)
    ok, _kind, sentence = test_provider_key(
        pid, provider_row=row or {})
    display = _provider_display(pid)
    if ok:
        return f"{display} key works — {sentence}"
    return f"{display} key fails: {sentence}"


# ----------------------------------------------------------------------
# W-19 — key delete by voice (D-19: approved, T3, confirm-gated)
# ----------------------------------------------------------------------

def delete_provider_key(provider: str = "") -> str:
    """\"Delete my OpenAI key\" — the verified five-step delete
    (config.delete_api_key), confirm-gated by the funnel's T3
    tier. The result is the delete's own sentence: "Deleted —
    verified gone" when every copy is gone, or the sentence
    naming what remains when one survives."""
    from .config import config

    pid, error = _resolve_provider(provider, allow_gemini=True)
    if error is not None:
        return error
    return str(config.delete_api_key(pid))


# ----------------------------------------------------------------------
# W-20 — "Disconnect Google" by voice (T3, confirm-gated)
# ----------------------------------------------------------------------

def disconnect_google() -> str:
    """\"Disconnect Google\" — the verified disconnect of BOTH
    tokens (the Gemini brain sign-in AND the Calendar/Mail
    sign-in), through google_signin.disconnect_all. A
    half-disconnect that leaves one token live is not a
    disconnect, so the tool never offers one. The reply leads
    with the one-word verdict, then the per-token verified
    sentences, so the owner hears the outcome first and the
    proof right after."""
    from . import google_signin as _signin

    return "Disconnected. " + str(_signin.disconnect_all())


# ----------------------------------------------------------------------
# W-21 — the provider-privacy screen, read by voice (tool-only)
# ----------------------------------------------------------------------

def compare_providers() -> str:
    """\"Compare the providers\" — the provider-privacy rows,
    spoken. The rows are the privacy copy (what leaves the
    machine, where it goes, what it costs, what is stored),
    not marketing copy.

    Shape (W-21 open question, decided): TOOL-ONLY. No Settings
    screen renders the rows — the voice read is the gap's proof,
    and a Qt render is unverifiable on this machine. The tool
    result carries every row in full, so a Settings render can
    reuse it later without re-deriving the copy."""
    from .privacy_copy import provider_privacy_rows
    from .provider_identity import TEXT_PROVIDER_TABLE

    rows = provider_privacy_rows(registry=TEXT_PROVIDER_TABLE)
    lines = ["Here's how the providers compare on privacy:"]
    for row in rows:
        lines.append(
            f"{row.get('display')}: {row.get('what')}. "
            f"Where it goes: {row.get('where')}. "
            f"Cost: {row.get('cost')}. "
            f"Stored: {row.get('stored')}.")
    return " ".join(lines)


# ----------------------------------------------------------------------
# W-68 — "Is Google connected?" — the LIVE answer (Wave 4c)
# ----------------------------------------------------------------------

def google_connection_status() -> str:
    """\"Is Google connected?\" — the LIVE answer, not the stored
    token's word for it. The probe is forced fresh (no cache):
    when the owner asks, the answer must be true now. Three
    outcomes, each spoken plainly: connected (with the account
    when it is known); a token stored but dead at Google
    (revoked, or a Testing sign-in past its 7 days) — "No —
    reconnect", never "Connected"; nothing stored at all."""
    from . import google_services_token as _token

    if _token.is_connected_live(force=True):
        try:
            from . import google_signin as _signin

            email = _signin.current_account_email()
            mismatched = _signin.accounts_mismatched()
        except Exception:
            email = None
            mismatched = False
        if mismatched:
            named = f" as {email}" if email else ""
            return ("Yes - Google is connected, but the cloud "
                    f"brain{named} and your calendar and mail "
                    "are signed in to different Google "
                    "accounts. Reconnect Google in Settings "
                    "to put both on one account.")
        if email:
            return (f"Yes — Google is connected as {email}. Your "
                    "calendar and mail are on.")
        return ("Yes — Google is connected. Your calendar and mail "
                "are on.")
    if _token.is_connected():
        return ("No — your Google sign-in no longer works at "
                "Google. It was revoked, or the Testing sign-in "
                "expired — reconnect it in Settings → Your world.")
    return ("No — Google isn't connected. Reconnect it in "
            "Settings → Your world.")


# W-70 — "Connect Google" by voice (Wave 4a; T2, confirm-gated)
# ----------------------------------------------------------------------

def connect_google() -> str:
    """\"Connect Google\" — runs the one Google consent (both the
    Gemini brain sign-in AND the Calendar/Mail sign-in) through
    google_signin.connect_all. Voice connect never silently
    replaces an account: when Google is already connected it
    says so, naming the account, and the owner disconnects first
    (W-20) and then connects to switch. The reply is the
    connect's own sentence — the consent page opens in the
    system browser, and the owner picks the account and approves
    once."""
    from . import google_signin as _signin

    if _signin.any_connected():
        email = _signin.current_account_email()
        if email and not _signin.accounts_mismatched():
            return ("Google is already connected as %s. To sign in "
                    "as a different account, disconnect Google "
                    "first, then connect again." % email)
        return ("Google is already connected. To sign in as a "
                "different account, disconnect Google first, then "
                "connect again.")
    return str(_signin.connect_all())


# ----------------------------------------------------------------------
# Registration
# ----------------------------------------------------------------------

def register_all(registry) -> None:
    """Register the six Wave 3c/4a tools on a registry (the
    resume_tools coordinator pattern: the module owns its
    catalogue, the pack only wires it in)."""
    registry.register(
        name="get_spend_meter",
        description=(
            "How much have I spent on a cloud brain this month? "
            "Reads the BYOK spend meter for one provider (spend so "
            "far + cap remaining, both estimates from the price "
            "table). Use for 'how much have I spent?', 'what's my "
            "OpenAI spend?'. Provider is optional — without one it "
            "reads the current cloud brain (Groq when none is "
            "selected). Gemini has no meter (free through the "
            "Google sign-in) and local has no spend — both say so "
            "honestly instead of reporting a number."),
        parameters={"type": "object", "properties": {
            "provider": {"type": "string",
                         "description": "The provider to read "
                         "(groq, openai, claude, xai, mistral, "
                         "deepseek); empty = the current cloud "
                         "brain"},
        }, "required": []},
        handler=get_spend_meter,
    )
    registry.register(
        name="test_provider_key",
        description=(
            "Test whether a provider's saved key works, with one "
            "cheap validation call — no key is ever spoken, typed "
            "or returned. Use for 'test my OpenAI key', 'is my "
            "Claude key still good?'. Answers 'Key works' or 'Key "
            "fails: <plain-language reason>'. Provider is "
            "optional — without one it tests the current cloud "
            "brain. Gemini tests the Google sign-in, not a key."),
        parameters={"type": "object", "properties": {
            "provider": {"type": "string",
                         "description": "The provider whose key "
                         "to test (groq, openai, claude, xai, "
                         "mistral, deepseek, gemini); empty = the "
                         "current cloud brain"},
        }, "required": []},
        handler=test_provider_key_voice,
    )
    registry.register(
        name="delete_api_key",
        description=(
            "Delete one provider's saved API key, verified — "
            "keyring + settings + in-memory copies, then a scan "
            "that proves no trace remains. IRREVERSIBLE: the key "
            "must be re-entered in Settings to use that provider "
            "again, and the key cannot be revoked here — delete it "
            "in the provider's dashboard to kill it everywhere. "
            "Always asks first. Use for 'delete my OpenAI key'."),
        parameters={"type": "object", "properties": {
            "provider": {"type": "string",
                         "description": "The provider whose key "
                         "to delete (gemini, groq, openai, "
                         "claude, xai, mistral, deepseek)"},
        }, "required": ["provider"]},
        handler=delete_provider_key,
    )
    registry.register(
        name="disconnect_google",
        description=(
            "Disconnect Google entirely — signs out of BOTH the "
            "Gemini brain sign-in AND the Calendar/Mail sign-in, "
            "revoking and deleting both tokens, verified. Always "
            "asks first. Use for 'disconnect Google'. After this, "
            "the cloud brain and Gmail/Calendar are unavailable "
            "until you sign in again."),
        parameters={"type": "object", "properties": {}},
        handler=disconnect_google,
    )
    registry.register(
        name="connect_google",
        description=(
            "Connect Google — sign in once for BOTH the Gemini "
            "brain sign-in AND the Calendar/Mail sign-in. Opens "
            "the system browser for Google's consent page; you "
            "pick the account and approve once. Always asks "
            "first. Use for 'connect Google', 'sign in to "
            "Google'. If Google is already connected it says "
            "so, naming the account — to switch accounts, "
            "disconnect Google first, then connect again."),
        parameters={"type": "object", "properties": {}},
        handler=connect_google,
    )
    registry.register(
        name="compare_providers",
        description=(
            "Compare the cloud providers on privacy — what leaves "
            "the machine, where it goes, what it costs, and what "
            "is stored, for the on-PC brain, Gemini, and every "
            "BYOK provider. Use for 'compare the providers', 'how "
            "do the providers handle my data?'. This is the "
            "privacy copy, not marketing copy."),
        parameters={"type": "object", "properties": {}},
        handler=compare_providers,
    )
    registry.register(
        name="google_connection_status",
        description=(
            "Is Google connected — the LIVE answer, not the stored "
            "token's word for it. Probes Google fresh on every "
            "call: a sign-in revoked at Google answers No here, "
            "never 'Connected'. Use for 'is Google connected?', "
            "'am I still signed in to Google?'. Answers Yes with "
            "the account when known, or No with the reconnect "
            "step when the sign-in is gone or dead at Google."),
        parameters={"type": "object", "properties": {}},
        handler=google_connection_status,
    )
