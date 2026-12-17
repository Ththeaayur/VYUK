"""Gemini sign-in — "Continue with Google" (round-3 OAuth build, 2026-11-21).

The first-run wizard no longer asks for a Gemini API key. It offers one
"Continue with Google" button running the standard installed-app OAuth
flow against VYUK's OWN Desktop-app OAuth client (project vyuk-515320).
VYUK stores the access + refresh tokens locally and calls the Gemini
API with Authorization: Bearer instead of an API key.

QUOTA — read this before promising anything (commercial Phase 0,
2026-12-02): the old line here claimed "Quota stays on the user's
own Google account — the same free tier as a key." That is very
likely WRONG. Gemini API quotas are per Google Cloud PROJECT, not
per user/key/account, and VYUK sends no ``x-goog-user-project``
header (see build_bearer_client) — so every user's cloud usage
likely draws from ONE shared free-tier pool owned by project
vyuk-515320, not each user's own allowance. The local brain is
therefore the real product and the cloud brain is a best-effort
bonus; a quota cut must fall back to local, never loop. The
empirical test that settles it (two Google accounts, one project,
watch AI Studio usage) is in COMMERCIAL_PHASE0.md — run it
before writing any cloud promise into user-facing copy.

PROVEN BY THE SPIKE (2026-11-21, SPIKE-EXIT 0; see
r3oauth_signin_work/spike_oauth_paste.py):
  1. The scope set is exactly these six — request all six or the
     exchange fails. The bare generative-language scope is NOT a
     valid OAuth scope (Google Error 400 invalid_scope). Never
     request cloud-platform.
  2. OAUTHLIB_RELAX_TOKEN_SCOPE=1 must be set in-process BEFORE the
     flow runs (Google normalises the userinfo aliases between the
     authorization and token responses).
  3. flow.authorization_url() is called exactly ONCE, inside
     run_local_server() — never separately first.
  4. google-genai does NOT accept OAuth credentials for the Gemini
     Developer API (genai.Client(credentials=creds) raises "No API
     key was provided"; credentials are honoured only for Vertex
     AI). DO NOT route through Vertex AI. The Bearer token is wired
     in by the header swap in build_bearer_client() — proven by a
     real live-session call on both SDK generations (see the probe
     in r3oauth_build_work/probe_bearer_live.py: PROBE-EXIT 0 on
     google-genai 2.33.0 and 3.6.1, REST + a live turn on
     gemini-3.8-live).

REUSE: token storage, refresh-on-load and revoke-on-disconnect are
core/google_services_token.py's parameterized machinery (the same
code Calendar/Gmail use) — separate scope set, separate token file
(data/gemini_token.json, same secrets_store protected envelope).
The spike token file (r3oauth_signin_work/spike_token.json) is spike
evidence, NEVER product state — this module never reads it.

Tokens are NEVER printed or logged. The token file is 0600-equivalent
(protected envelope, atomic tmp + os.replace write — see
google_services_token._save_token_text).
"""

from __future__ import annotations

import base64
import hashlib
import json

from . import google_services_token as _token

# Spike finding 1: exactly these six scopes. The bare
# generative-language scope is invalid (Google 400 invalid_scope);
# cloud-platform is NEVER requested.
#
# A6 — count reconciliation (the spike comment used to say "six"
# with no mapping, which looked like a scope was dropped):
# VYUK asks for NINE scope strings (the nine in
# core/google_signin.VYUK_SCOPES: these six plus
# calendar.events.readonly, calendar.events, gmail.send). The
# Google verification checklist (docs/google-verification/
# console-checklist.md) lists SEVEN rows — the openid row covers
# THREE strings (openid, email, profile), so 9 strings = 7 rows.
# The bare "email" and "profile" aliases are REQUIRED, not
# redundant: the token exchange fails without all six (spike),
# so they must never be "cleaned up" as duplicates of the
# userinfo.* URLs.
GEMINI_SCOPES = [
    "https://www.googleapis.com/auth/generative-language.retriever",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/userinfo.profile",
    "openid",
    "email",
    "profile",
]

GEMINI_TOKEN_FILENAME = "gemini_token.json"

# The SDK's default api_version moved: 2.33.0 defaults to v1beta,
# 3.6.1 defaults to v1 — and the v1 Live websocket endpoint 404s
# (proven by probe_ws_v1.py / probe_live_404.py). Both client
# factories pin v1beta explicitly, for BOTH auth paths.
LIVE_API_VERSION = "v1beta"

# The api_key the Bearer client is constructed with. It is a
# placeholder, never sent: build_bearer_client() removes the
# x-goog-api-key header it produces before the client is used —
# a dummy key header alongside a valid Bearer returns 400
# (proven by probe_bearer_plus_key.py), so the removal is load-
# bearing, not cosmetic. The value is deliberately recognisable
# in a debugger and is NOT a real key.
_BEARER_PLACEHOLDER = "OAUTH-BEARER"

# Commercial Phase 1: connect() now delegates to the merged
# consent (core/google_signin.py) and returns ITS message, so
# this verdict is kept only for the loophole-batch-8 suite,
# which asserts on its wording — it is no longer returned
# by any live path.
_CONNECTED_OK = (
    "Signed in with Google — VYUK will think with your Google "
    "account. You can sign out any time in Settings."
)

_NO_CODES = (
    "VYUK's Google sign-in isn't set up in this build — the sign-in "
    "codes weren't included. (Release packaging injects them; see "
    "the OAuth build report.)"
)


def _client_config():
    """The installed-app client config for VYUK's own Desktop-app
    OAuth client (project vyuk-515320). The id/secret come from
    config (env GEMINI_OAUTH_CLIENT_ID / GEMINI_OAUTH_CLIENT_SECRET,
    secret-flagged) — the release packaging injects them; the repo
    must NEVER contain the secret. Returns None when either is
    missing.

    Commercial Phase 0 (2026-12-02): when the env/.env codes are
    absent, fall back to the codes bundled with a frozen release
    build (``core/packaged_oauth.py`` — the freeze step writes
    them from the build machine's secret store). A source run has
    no bundled codes, so it still returns None there — and the
    sign-in button says so instead of failing silently."""
    from .config import config

    client_id = (getattr(config, "gemini_oauth_client_id", "") or "").strip()
    client_secret = (
        getattr(config, "gemini_oauth_client_secret", "") or ""
    ).strip()
    if not client_id or not client_secret:
        try:
            from .packaged_oauth import bundled_oauth_codes

            bundled = bundled_oauth_codes()
        except Exception:  # noqa: BLE001 — no bundled codes = None
            bundled = None
        if bundled is not None:
            client_id = bundled["client_id"]
            client_secret = bundled["client_secret"]
    if not client_id or not client_secret:
        return None
    return {
        "installed": {
            "client_id": client_id,
            "client_secret": client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": ["http://localhost"],
        }
    }


def _run_flow(client_config: dict):
    """Runs the desktop OAuth consent flow and returns the credentials.

    Factored out of connect() so tests can monkeypatch just this step
    (the real one opens the user's browser and waits for consent).
    Delegates to google_services_token._run_flow, which sets
    OAUTHLIB_RELAX_TOKEN_SCOPE=1 first and calls authorization_url()
    exactly once, inside run_local_server() (spike findings 2 and 3).
    """
    return _token._run_flow(client_config, GEMINI_SCOPES)


def connect() -> str:
    """Runs the "Continue with Google" flow and stores the token.

    Commercial Phase 1 (2026-12-03): this is now the ONE
    Google consent — it delegates to core/google_signin.py,
    which runs one browser consent against VYUK's own client
    and saves the token to BOTH token files (Gemini + Google
    Calendar/Mail). The old Gemini-only flow is gone: there
    must never be two "Connect to Google" buttons that do
    different things, and a core caller going through this
    name must get the merged consent too. (Lazy import: the
    sign-in module imports this one, so the import lives
    inside the function, not at module top.)
    """
    from . import google_signin as _signin

    return _signin.connect_all()


def disconnect() -> str:
    """Removes the local Gemini token, and asks Google to revoke it
    too (best-effort — a failed revocation never blocks the
    disconnect; the local delete is what stops VYUK). Phase 18
    §5d: the return is the VERIFIED sentence (keyring + file +
    scan), not the old generic verdict."""
    return _token.disconnect(GEMINI_TOKEN_FILENAME)


def is_signed_in() -> bool:
    """True when a usable Gemini token file exists (parses, and
    either carries a refresh token or its access token hasn't
    expired yet). Pure stdlib — answers correctly even when the
    google libs aren't installed."""
    return _token.is_connected(GEMINI_TOKEN_FILENAME)


def get_credentials():
    """Loads the stored Gemini credentials, refreshing (and
    re-saving) them when expired. Returns None when there is
    nothing usable."""
    return _token._load_credentials(GEMINI_TOKEN_FILENAME, GEMINI_SCOPES)


def get_access_token() -> str | None:
    """The current access token (refreshing first when expired),
    or None when there is no usable sign-in. The value is NEVER
    logged — callers pass it straight into a header."""
    creds = get_credentials()
    if creds is None:
        return None
    return getattr(creds, "token", None) or None


def signed_in_email() -> str | None:
    """The Google account address, for the "Signed in as …" line
    only. First the stored id_token's email claim (base64 decoded
    WITHOUT signature verification — display only, never used for
    any auth decision). The real flow's saved token carries NO
    id_token (proven by the spike: creds.to_json() has none), so
    the fallback is the userinfo endpoint (GET
    https://openidconnect.googleapis.com/v1/userinfo with the
    access token — a granted scope), cached per sign-in so the
    network call happens at most once per sign-in. The cache key
    is a SHA-256 fingerprint of the refresh token, never the
    token itself, and disconnect clears the cache outright
    (clear_email_cache), so no token material survives a
    disconnect in memory. Returns None when neither yields an
    address."""
    try:
        text = _token._read_token_text(GEMINI_TOKEN_FILENAME)
        if text is None:
            return None
        data = json.loads(text)
        id_token = data.get("id_token") or ""
        parts = str(id_token).split(".")
        if len(parts) == 3:
            payload = parts[1]
            payload += "=" * (-len(payload) % 4)
            claims = json.loads(base64.urlsafe_b64decode(payload))
            email = claims.get("email") if isinstance(claims, dict) else None
            if email:
                return email
        refresh = data.get("refresh_token") or ""
        fingerprint = hashlib.sha256(
            refresh.encode("utf-8")).hexdigest() if refresh else ""
        cached = _EMAIL_CACHE.get("refresh_fingerprint")
        if cached is not None and fingerprint and cached == fingerprint:
            return _EMAIL_CACHE.get("email")
        token = get_access_token()  # refreshes first when expired
        if not token:
            return None
        import urllib.request

        req = urllib.request.Request(
            "https://openidconnect.googleapis.com/v1/userinfo",
            headers={"Authorization": f"Bearer {token}"})
        from . import record_family as _rf

        _rf.record_egress_quiet(
            "google-auth", "sign-in",
            purpose="to read the signed-in account address for "
                    "the Signed in as line, at most once per "
                    "sign-in")
        with urllib.request.urlopen(req, timeout=5) as resp:
            info = json.loads(resp.read().decode("utf-8"))
        email = info.get("email") if isinstance(info, dict) else None
        _EMAIL_CACHE["refresh_fingerprint"] = fingerprint
        _EMAIL_CACHE["email"] = email or None
        return email or None
    except Exception:  # noqa: BLE001 — no id_token/email = no address line
        return None


_EMAIL_CACHE: dict = {}


def clear_email_cache() -> None:
    """Drop the signed-in-email cache whole: the fingerprint and
    the address. Called by every disconnect path so the
    no-trace sentence covers memory too, not just the keyring
    and the token file."""
    _EMAIL_CACHE.clear()


def cached_email() -> str | None:
    try:
        text = _token._read_token_text(GEMINI_TOKEN_FILENAME)
        if text is None:
            return None
        data = json.loads(text)
        id_token = data.get("id_token") or ""
        parts = str(id_token).split(".")
        if len(parts) == 3:
            payload = parts[1]
            payload += "=" * (-len(payload) % 4)
            claims = json.loads(base64.urlsafe_b64decode(payload))
            email = claims.get("email") if isinstance(
                claims, dict) else None
            if email:
                return email
        refresh = data.get("refresh_token") or ""
        fingerprint = hashlib.sha256(
            refresh.encode("utf-8")).hexdigest() if refresh else ""
        if fingerprint and _EMAIL_CACHE.get(
                "refresh_fingerprint") == fingerprint:
            return _EMAIL_CACHE.get("email")
    except Exception:
        return None
    return None


def resolve_auth():
    """The live session's auth decision, in priority order.

    Returns ("oauth", creds) when a usable sign-in exists;
    ("oauth_expired", None) when a token file exists but the
    sign-in is unusable (expired beyond refresh, revoked, or
    unreadable) — the caller reports "sign-in expired", NOT
    "no API key"; (None, None) when there is no usable sign-in.

    A11: the legacy ("key", api_key) fallback is GONE. VYUK is
    an OAuth-only product (Tier 2 removed the BYOK paste-key
    UI); a stale api_key left in .env from an old install must
    not silently become the cloud brain's auth — the live
    session now requires a Google sign-in, full stop. The
    ("key", …) factory (build_key_client /
    build_client_for_auth) still exists and is still tested, but
    nothing in the product resolves to it any more. Brain track
    Phase 1 (2026-12-07): the TEXT cloud path
    (core/voice_agent.py, core/prompt_tune.py) now resolves
    through this function too (build_oauth_client) — no call
    site reads config.api_key any more. The ("key", …) factory
    stays for the Settings "test key" door (cloud_diag /
    validate_api_key, explicit key passed in) and for a future
    Stage-3 BYOK resolution, which plugs back into
    build_client_for_auth unchanged."""
    if is_signed_in():
        creds, state, _detail = _token._load_credentials_detailed(
            GEMINI_TOKEN_FILENAME, GEMINI_SCOPES)
        if creds is not None:
            return ("oauth", creds)
        if state == "unreachable":
            return ("oauth_unreachable", None)
        return ("oauth_expired", None)
    return (None, None)


def build_bearer_client(creds=None):
    """Builds a google-genai client authenticated with the OAuth
    Bearer token (the header swap, proven by probe_bearer_live.py).

    genai.Client is constructed with a placeholder api_key and an
    explicit v1beta api_version; the x-goog-api-key header the
    placeholder produces is then REMOVED and Authorization: Bearer
    is added in its place. The swap is verified before the client
    is returned — a client that still carried the dummy key header
    would fail every call with 400, so a failed swap raises
    instead of shipping a broken client. The same client serves
    REST (models.get) and Live (the Live connect copies
    http_options.headers verbatim into the websocket handshake).
    """
    from google import genai
    from google.genai import types

    if creds is None:
        creds = get_credentials()
    if creds is None:
        raise ValueError("Not signed in with Google — no OAuth token to use.")
    token = getattr(creds, "token", None)
    if not token:
        raise ValueError("The stored Google sign-in has no access token.")
    client = genai.Client(
        api_key=_BEARER_PLACEHOLDER,
        http_options=types.HttpOptions(api_version=LIVE_API_VERSION),
    )
    try:
        headers = client._api_client._http_options.headers
    except AttributeError:
        # A15: the private header surface moved in a newer SDK —
        # fall back to the public HttpOptions(headers=...) path
        # instead of crashing on the private attribute.
        client = genai.Client(
            api_key=_BEARER_PLACEHOLDER,
            http_options=types.HttpOptions(
                api_version=LIVE_API_VERSION,
                headers={"Authorization": f"Bearer {token}"}),
        )
        try:
            headers = client._api_client._http_options.headers
        except AttributeError:
            # No reachable header surface on this SDK: the public
            # path is the only option — return the client as
            # built (the Bearer header was passed at construction;
            # a dummy key header, if the SDK still adds one,
            # would fail at call time, not here).
            return client
    headers.pop("x-goog-api-key", None)
    headers["Authorization"] = f"Bearer {token}"
    if "x-goog-api-key" in headers or "Authorization" not in headers:
        raise RuntimeError("The Bearer header swap did not take effect.")
    return client


def build_key_client(api_key: str):
    """Builds a google-genai client authenticated with a legacy API
    key — the same construction as before, plus the explicit v1beta
    api_version (the SDK's default moved to v1 in 3.6.1, and the
    v1 Live websocket endpoint 404s)."""
    from google import genai
    from google.genai import types

    return genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(api_version=LIVE_API_VERSION),
    )


def build_client_for_auth(auth_kind, auth_value):
    """The Gemini client for a resolved auth method — the Bearer
    header-swap client for ("oauth", creds), the key client
    (explicit v1beta) for ("key", api_key). The live session calls
    this at both client-build sites (the first build and the
    proxy retry), so the two sites can never disagree about auth.
    Callers resolve fresh credentials first (resolve_auth refreshes
    on load); this function uses the credentials as given."""
    if auth_kind == "oauth":
        return build_bearer_client(auth_value)
    if auth_kind == "key":
        return build_key_client(auth_value)
    raise ValueError(f"Unknown auth method: {auth_kind!r}")


# Brain track Phase 1 (2026-12-07): the refusal wording every
# non-Live Gemini caller returns when there is no usable
# sign-in. One wording, shared by the voice-agent speech gather
# and the prompt-tune LM calls — never three paraphrases, and
# never "no API key" (the key fallback is gone, A11).
NOT_SIGNED_IN_REFUSAL = (
    "refused: not signed in with Google — sign in in Settings "
    "first. VYUK never guesses at credentials. Nothing was sent.")
SIGN_IN_EXPIRED_REFUSAL = (
    "refused: your Google sign-in has expired or was revoked — "
    "sign in again in Settings. Nothing was sent.")
SIGN_IN_UNREACHABLE_REFUSAL = (
    "refused: VYUK could not reach Google to renew your sign-in - "
    "check this PC's internet connection and try again. Your "
    "sign-in has not been removed. Nothing was sent.")


def sign_in_expired_refusal() -> str:
    """The expired-sign-in refusal, with the Testing expiry
    sentence appended while VYUK ships in Google Testing
    (Batch 6): the weekly expiry is expected there, and the
    brain should say so instead of reporting a fault. The
    sentence is ASCII-only, as this line is brain-facing."""
    from .google_release import testing_expiry_sentence

    sentence = testing_expiry_sentence()
    if not sentence:
        return SIGN_IN_EXPIRED_REFUSAL
    return SIGN_IN_EXPIRED_REFUSAL + " " + sentence


def build_oauth_client(client_factory=None):
    """The ONE entry point for non-Live Gemini calls (brain track
    Phase 1): resolve the OAuth sign-in and build the client for
    it, or refuse up front. Returns (client, None) on success;
    (None, refusal) when there is no usable sign-in — the caller
    returns the refusal and never spends a call that cannot work.

    `client_factory`, when given, is called as
    client_factory(auth_kind, auth_value) — the same shape as
    build_client_for_auth, so a test injects a fake client with
    no network and no credentials, and a future ("key", …)
    resolution (Stage-3 BYOK) plugs back into the same
    dispatcher unchanged. Production passes None and gets
    build_client_for_auth. A factory that raises is a refusal,
    never a crash: the sign-in could not be used."""
    kind, value = resolve_auth()
    if kind == "oauth":
        factory = client_factory or build_client_for_auth
        try:
            return factory(kind, value), None
        except Exception as exc:  # noqa: BLE001 — unusable sign-in
            return None, (
                "refused: the Google sign-in could not be "
                "used. Nothing was sent. Sign in again, then "
                "try again.")
    if kind == "oauth_expired":
        return None, sign_in_expired_refusal()
    if kind == "oauth_unreachable":
        return None, SIGN_IN_UNREACHABLE_REFUSAL
    return None, NOT_SIGNED_IN_REFUSAL


def validate_token(model=None) -> tuple[bool, str, str]:
    """Cheapest real validation of the stored Google sign-in.

    One metadata GET (client.models.get) proves the token
    authenticates AND the model exists, without opening a Live
    session; the returned Model's supported_actions then answers
    the Live door (cloud_diag.live_support_from_model — an absent
    list is "unknown", never a failure). Returns (ok, kind,
    message) with kind one of: "ok" | "auth" | "model" | "quota" |
    "network" | "library" | "unknown" — the same contract as
    live_client_helpers.validate_api_key, so the two doors report
    failures in the same words. Sync — call it off the UI thread.
    """
    from .config import config
    from .voice.live_client_error_cost import _classify_key_error
    from .voice.cloud_diag import live_support_from_model

    if model is None:
        model = getattr(config, "model_name", "") or "gemini-3.8-live"
    if not is_signed_in():
        return (False, "auth", "Not signed in with Google yet.")
    try:
        from google import genai  # noqa: F401 — presence check only
    except ImportError:
        return (False, "library",
                "Part of VYUK needed for the cloud brain is "
                "missing. Reinstall VYUK, then test again.")
    try:
        client = build_bearer_client()
        info = client.models.get(model=model)
    except Exception as exc:  # noqa: BLE001
        _creds, _state, _detail = _token._load_credentials_detailed(
            GEMINI_TOKEN_FILENAME, GEMINI_SCOPES)
        if _state == "unreachable":
            return (False, "network",
                    "VYUK could not reach Google to renew the "
                    "sign-in. Check this PC's internet "
                    "connection and try again. Your sign-in "
                    "has not been removed.")
        if not _creds:
            from .google_release import testing_expiry_sentence

            sentence = testing_expiry_sentence()
            message = ("The Google sign-in has expired or was "
                       "revoked — sign in again.")
            if sentence:
                message += " " + sentence
            return (False, "auth", message)
        from .google_services_helpers import _auth_detail

        return (False, _classify_key_error(exc), _auth_detail(exc))
    live = live_support_from_model(info)
    if live == "not_supported":
        return (False, "model",
                "That voice option does not support live "
                "voice. Pick another voice option, or sign "
                "in again.")
    return (True, "ok", "Sign-in works. Live voice is "
            "available.")
