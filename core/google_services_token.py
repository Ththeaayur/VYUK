"""Part of the core/google_services.py split (B25): google_services_token. Move only — see core/google_services.py for the facade.

Round-3 OAuth build (2026-11-21): the token helpers are PARAMETERIZED
(token_name / scopes / client_config) so core/gemini_oauth.py reuses this
exact machinery for the Gemini sign-in — same envelope storage, same
refresh-on-load, same revoke-on-disconnect — with a separate scope set
and token file (data/gemini_token.json). Every parameter defaults to the
Calendar/Gmail behaviour, so the existing call sites are unchanged."""

import datetime
import json
import os
from functools import partial
from pathlib import Path
from .google_services_helpers import _auth_detail  # Phase 0: full auth errors, not 120-char cuts
from .google_services_helpers import CALENDAR_EVENTS_READONLY_SCOPE, CALENDAR_EVENTS_SCOPE, GMAIL_SEND_SCOPE, _LIBS_MISSING  # INTENTIONAL (B25): SCOPES is built from the scope constants; connect() returns _LIBS_MISSING
from .privacy_copy import CONNECTED_OK as _CONNECTED_OK  # L-32 (batch 8): the verdict sentence lives in privacy_copy.py


# Commercial Phase 1 (2026-12-03): the $0 default scope set.
# gmail.readonly is RESTRICTED (paid annual CASA assessment) and
# is OUT of the default — VYUK cannot read or search mail with
# the one-tap sign-in. calendar.readonly is replaced by the
# narrower calendar.events.readonly. What the default grants:
# read/create/reschedule/cancel calendar events, send mail.
# A token granted with this set has no mail-read scope; the
# gmail read tools surface that honestly (see _granted_scopes /
# _is_scope_error) instead of pretending to be connected.
SCOPES = [
    GMAIL_SEND_SCOPE,
    CALENDAR_EVENTS_READONLY_SCOPE,
    CALENDAR_EVENTS_SCOPE,
]

# The pre-Phase-1 scope set, kept ONLY for the Advanced BYOK
# path (Settings → Your world → Advanced): a user who connects
# with their OWN Google Cloud project can still grant mail
# reading, at the cost of the Cloud Console chore. Never the
# default, never on the first-run path.
BYOK_SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/calendar.readonly",
    GMAIL_SEND_SCOPE,
    CALENDAR_EVENTS_SCOPE,
]

GOOGLE_AUTH_REFRESH_TIMEOUT_S = 30


# L-32 (loophole batch 8): _CONNECTED_OK is imported above
# from core/privacy_copy.py (CONNECTED_OK), shared with the
# Your-world card and the wizard Google-services page so the
# three wordings cannot drift apart. It names the approval
# route ("in the popup, or by voice in a session you have
# proved") instead of promising "your OK each time": the
# connection itself already happens on screen — the OAuth flow
# opens the browser and you approve at Google — so the verdict
# promises nothing about the connection; it states who can
# approve what comes after it.


_DISCONNECTED_OK = "Disconnected — VYUK no longer has access to your Google account."


_NO_CODES = (
    "Add your Google client codes first — open Settings → Your world, "
    "paste the client ID and secret from your Google Cloud project, "
    "then press Connect Google again."
)


def has_client_codes() -> bool:
    """True when the user's own Google OAuth client codes are
    configured (Settings → Your world → Advanced). Commercial
    Phase 0 (2026-12-02): the onboarding page and the world
    card use this to decide whether a Connect button can work
    at all — a button that can only return _NO_CODES is a dead
    button, and dead buttons are hidden until the one-tap
    VYUK sign-in (Phase 1) lands."""
    from .config import config

    client_id = (getattr(config, "google_client_id", "") or "").strip()
    client_secret = (
        getattr(config, "google_client_secret", "") or "").strip()
    return bool(client_id and client_secret)


def _token_path(token_name="google_token.json") -> Path:
    """Where the OAuth token lives: the project data dir, next to the
    memory DB (see core/config.py DATA_DIR). token_name selects the
    file — "google_token.json" for Calendar/Gmail, "gemini_token.json"
    for the Gemini sign-in (same envelope, separate token)."""
    from .config import DATA_DIR

    return DATA_DIR / token_name


def _save_token_text(text: str, token_name="google_token.json") -> None:
    """Writes the token file with its content protected (v5.47,
    programme item 14): what lands on disk is the secrets_store
    envelope of the token JSON, via the same tmp + os.replace
    atomic-write discipline as before. Round-3 OAuth build: the
    file is also chmod 0600 (best-effort — a token file must not
    be world-readable where the platform supports it). The temp
    file is created with mode 0600 — after unlinking any stale
    temp file, so a leftover's looser mode can't survive —
    BEFORE any bytes are written (A12): the old code wrote the
    temp file with default permissions and only chmodded the
    final path, leaving a world-readable window on a shared
    umask. The envelope is keyed to the token name (S3), so
    re-saving the same token overwrites its keyring entry
    instead of minting a new one per refresh."""
    from . import secrets_store

    path = _token_path(token_name)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    try:
        tmp.unlink(missing_ok=True)
    except OSError:
        pass  # best-effort; os.open(O_EXCL) below will complain
    protected = secrets_store.protect_text(
        text, key_id=f"token:{token_name}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(fd, protected.encode("utf-8"))
    finally:
        os.close(fd)
    secrets_store.tighten_windows_file_acl(tmp)
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except Exception:  # noqa: BLE001 — perms are best-effort
        pass
    secrets_store.tighten_windows_file_acl(path)


def _read_token_text(token_name="google_token.json") -> str | None:
    """The token JSON text, or None when there is no usable token
    (v5.47, programme item 14) — the ONE read path for the token
    file, so no caller can accidentally parse the envelope (or,
    worse, ship it somewhere) as if it were the token.

    A protected file is unprotected here; an unprotected file is
    legacy plaintext (pre-v5.47): it is used AND rewritten
    protected via _save_token_text (first-run migration — the
    rewrite is best-effort; a read-only data dir keeps the legacy
    file working, just unmigrated). A protected file that cannot
    be unprotected returns None, exactly like a missing file."""
    from . import secrets_store

    path = _token_path(token_name)
    try:
        raw = path.read_text(encoding="utf-8")
    except Exception:  # noqa: BLE001 — missing/unreadable = no token
        return None
    if secrets_store.looks_protected(raw.strip()):
        try:
            return secrets_store.unprotect_text(raw.strip())
        except Exception:  # noqa: BLE001 — corrupt/tampered/key lost
            return None
    try:
        _save_token_text(raw, token_name)
    except Exception:  # noqa: BLE001 — migration is best-effort
        pass
    return raw


def _save_credentials(creds, token_name="google_token.json") -> None:
    _save_token_text(creds.to_json(), token_name)


def is_connected(token_name="google_token.json") -> bool:
    """True when a usable token file exists: it parses, and it either
    carries a refresh token (the normal case — access can always be
    renewed) or its access token hasn't expired yet. Pure stdlib: this
    must answer correctly even when the google libs aren't installed.
    """
    text = _read_token_text(token_name)
    if text is None:
        return False
    try:
        data = json.loads(text)
    except Exception:  # noqa: BLE001 — missing/corrupt token = not connected
        return False
    if not isinstance(data, dict):
        return False
    if data.get("refresh_token"):
        return True
    expiry = data.get("expiry")
    if expiry:
        try:
            when = datetime.datetime.fromisoformat(
                str(expiry).replace("Z", "+00:00")
            )
            if when.tzinfo is None:
                when = when.replace(tzinfo=datetime.timezone.utc)
            return when > datetime.datetime.now(datetime.timezone.utc)
        except Exception:  # noqa: BLE001
            return False
    return False


def _run_flow(client_config: dict, scopes=None):
    """Runs the desktop OAuth consent flow and returns the credentials.

    Factored out of connect() so tests can monkeypatch just this step
    (the real one opens the user's browser and waits for consent).

    Round-3 OAuth spike, finding 2: OAUTHLIB_RELAX_TOKEN_SCOPE=1 is
    set in-process BEFORE the flow runs — Google normalises the
    userinfo aliases between the authorization and token responses,
    and without it oauthlib refuses the exchange with "Scope has
    changed". The Calendar/Gmail flow never hits this (it requests
    no userinfo scopes), and the setting is a no-op for it.

    Spike finding 3: flow.authorization_url() is called exactly
    ONCE, inside run_local_server() — never call it separately
    first, or the redirect fails the state check (two states).

    Commercial Phase 1 (2026-12-03): the loopback PKCE flow.
    google-auth-oauthlib (>=1.2, pinned 1.5.0) auto-generates a
    per-attempt code_verifier and sends the S256 code_challenge
    in authorization_url(), then passes the verifier in
    fetch_token() — no code of ours has to mint or carry the
    verifier, and there is no client secret in the authorization
    request. run_local_server() is called with:
    - host="127.0.0.1", port=0 — redirect is
      http://127.0.0.1:<ephemeral port>/ (loopback, per RFC 8252;
      a Desktop client may use any loopback address).
    - prompt="consent" — the user always sees the consent screen
      and can pick the account, instead of a silent re-grant.
    - include_granted_scopes="true" — a reconnect adds the new
      scopes to the old grant instead of replacing it.
    - access_type="offline" — passed explicitly (A9), not left
      to the library default (google-auth-oauthlib 1.5.0 does
      default to it in authorization_url, verified against the
      installed library — but the default is the whole reason a
      refresh token is issued, so it is stated, not assumed).
      Without it the sign-in works once and then dies at the
      first expiry, which is exactly the failure the old flow
      assumed away.
    - timeout_seconds=600 — the consent wait is bounded (A9):
      if the user closes the browser tab, the flow raises
      WSGITimeoutError after 10 minutes instead of blocking
      the worker thread forever on "Waiting for Google…".
    """
    from google_auth_oauthlib.flow import InstalledAppFlow

    os.environ["OAUTHLIB_RELAX_TOKEN_SCOPE"] = "1"
    flow = InstalledAppFlow.from_client_config(
        client_config, list(scopes) if scopes is not None else SCOPES
    )
    return flow.run_local_server(
        host="127.0.0.1", port=0, prompt="consent",
        include_granted_scopes="true", access_type="offline",
        timeout_seconds=600)


def connect(client_config=None, scopes=None, token_name="google_token.json",
            connected_ok=None, no_codes=None) -> str:
    """Connects VYUK to the user's Google account with the $0
    scope set (calendar read/write + send mail; no mail reading
    — see SCOPES) — or, when the caller passes scopes, with
    that set instead (the Advanced BYOK path passes
    BYOK_SCOPES, which still includes gmail.readonly).

    Uses the client id/secret the user saved in Settings
    (BYOK / Advanced path); opens the system browser for
    Google's consent page; stores the resulting token at
    data/google_token.json. The one-tap VYUK sign-in does NOT
    come through here — it is core/google_signin.py, which
    runs the same flow against VYUK's own client and saves
    the token to both token files at once.

    Parameterized for reuse (core/gemini_oauth.py passes its own
    client_config, scopes and token_name for the Gemini sign-in);
    every default is the Calendar/Gmail behaviour.
    """
    from .config import config

    if client_config is None:
        client_id = (getattr(config, "google_client_id", "") or "").strip()
        client_secret = (getattr(config, "google_client_secret", "") or "").strip()
        if not client_id or not client_secret:
            return no_codes if no_codes is not None else _NO_CODES
        client_config = {
            "installed": {
                "client_id": client_id,
                "client_secret": client_secret,
                "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                "token_uri": "https://oauth2.googleapis.com/token",
                "redirect_uris": ["http://localhost"],
            }
        }
    try:
        creds = _run_flow(client_config, scopes)
    except ImportError:
        return _LIBS_MISSING + " (google-auth-oauthlib is missing)."
    except Exception as e:  # noqa: BLE001
        return f"Couldn't connect to Google ({_auth_detail(e)})."
    try:
        _save_credentials(creds, token_name)
    except Exception as e:  # noqa: BLE001
        return f"Google said yes, but VYUK couldn't save the sign-in ({_auth_detail(e)})."
    return connected_ok if connected_ok is not None else _CONNECTED_OK


# The two token files of the merged one-tap sign-in (A1):
# the Gemini brain and Calendar/Mail hold the SAME credential,
# saved to both files at once (core/google_signin.connect_all).
_OTHER_TOKEN_FILE = {
    "google_token.json": "gemini_token.json",
    "gemini_token.json": "google_token.json",
}


def _read_refresh_token(token_name="google_token.json") -> str:
    """The stored refresh token for one token file, or "" when
    there is none / the file can't be read."""
    try:
        text = _read_token_text(token_name)
        data = json.loads(text) if text is not None else None
        if isinstance(data, dict):
            return str(data.get("refresh_token") or "")
    except Exception:  # noqa: BLE001
        return ""
    return ""


def _other_token_shares_refresh(token_name="google_token.json") -> bool:
    """True when the OTHER token file holds the same refresh token
    as this one — the merged one-tap sign-in saved one credential
    to both files, so revoking here would silently kill the other
    side too."""
    other = _OTHER_TOKEN_FILE.get(token_name)
    if other is None:
        return False
    mine = _read_refresh_token(token_name)
    if not mine:
        return False
    return _read_refresh_token(other) == mine


def disconnect(token_name="google_token.json", disconnected_ok=None) -> str:
    """Removes the local token, and asks Google to revoke it too
    (best-effort — a failed revocation never blocks the disconnect;
    the local delete is what stops VYUK).

    A1 (shared refresh token): the merged one-tap sign-in saves
    ONE credential to BOTH token files, so the two files hold the
    same refresh token. Revoking it here would silently kill the
    other side — signing out of the cloud brain would disconnect
    Calendar/Mail, and vice versa — contradicting the documented
    independence of the two disconnects. When the other file
    holds the same refresh token, this side deletes its local
    file WITHOUT revoking, and says so: the other side stays
    connected until it is disconnected too."""
    path = _token_path(token_name)
    token_value = _read_refresh_token(token_name)
    shared = bool(token_value) and _other_token_shares_refresh(token_name)
    if token_value and not shared:
        try:
            import urllib.parse
            import urllib.request

            body = urllib.parse.urlencode({"token": token_value}).encode()
            req = urllib.request.Request(
                "https://oauth2.googleapis.com/revoke", data=body
            )
            urllib.request.urlopen(req, timeout=3).close()
        except Exception:  # noqa: BLE001 — revocation is a nice-to-have
            pass
    try:
        path.unlink(missing_ok=True)
    except Exception:  # noqa: BLE001
        pass
    if shared:
        return (
            "Disconnected this part of VYUK — your other Google "
            "connection uses the same sign-in, so it stays "
            "connected until you disconnect it too."
        )
    return disconnected_ok if disconnected_ok is not None else _DISCONNECTED_OK


_credential_failure_logged = False


def _log_credential_failure(exc: Exception) -> None:
    """Surface a credential-load failure ONCE per process (v4.6,
    audit F12): the old broad except swallowed the reason whole, so
    a revoked token failed silently forever while the tools blamed
    a connection that Settings showed as healthy."""
    global _credential_failure_logged
    if _credential_failure_logged:
        return
    _credential_failure_logged = True
    print(f"[Google] stored sign-in couldn't be loaded ({_auth_detail(exc)}) "
          "— the world tools will ask the user to reconnect.")


def _credentials_from_token_text(credentials_cls, text: str, scopes=None,
                                 token_name="google_token.json"):
    """Builds google-auth Credentials from unprotected token JSON
    text (v5.47, programme item 14). Prefers the library's
    from_authorized_user_info (the same parse the file variant
    performs, minus the file). Credential classes WITHOUT that
    constructor — hand-rolled test doubles are the known case —
    fall back to a short-lived temp file holding the plaintext,
    removed immediately after the call: the on-disk store stays
    protected; the temp file exists only for the duration of the
    constructor call, in the token's own directory."""
    info_loader = getattr(credentials_cls, "from_authorized_user_info",
                          None)
    # When no scope set is passed, keep the scopes the token file
    # itself records (the set granted at consent time) instead of
    # silently re-stamping the default SCOPES: a BYOK token saved
    # with gmail.readonly must still carry it after a refresh
    # re-save, or the read-scope gate would wrongly block it.
    # An explicit scopes argument (Gemini sign-in, tests) wins.
    if scopes is not None:
        _scopes = list(scopes)
    else:
        _scopes = list(SCOPES)
        try:
            saved = json.loads(text)
            stored = saved.get("scopes") if isinstance(saved, dict) else None
            if isinstance(stored, list) and stored and all(
                    isinstance(s, str) for s in stored):
                _scopes = list(stored)
        except Exception:  # noqa: BLE001 — unparseable = default
            pass
    if callable(info_loader):
        return info_loader(json.loads(text), _scopes)
    import tempfile

    fd, tmp_name = tempfile.mkstemp(
        dir=str(_token_path(token_name).parent), suffix=".token.tmp")
    try:
        # A13: restrict the temp file the moment it exists — the
        # old code wrote the plaintext token into it with default
        # permissions and only unlinked it afterwards.
        try:
            os.fchmod(fd, 0o600)
        except Exception:  # noqa: BLE001 — perms are best-effort
            pass
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        return credentials_cls.from_authorized_user_file(tmp_name, _scopes)
    finally:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass


_UNRECOVERABLE_REFRESH_ERRORS = (
    "invalid_grant",       # revoked by the user, or a Testing-mode
                           # token past its 7 days
    "invalid_client",      # the OAuth client itself is gone/wrong —
                           # e.g. the 3 Dec 2026 secret rotation
                           # (old client secret disabled, then
                           # deleted) leaves frozen builds bundling
                           # the old secret failing refresh this way
    "unauthorized_client",
    "deleted_client",
)


def _is_unrecoverable_refresh_error(exc: Exception) -> bool:
    """True when a refresh failure can never heal by retrying.

    Commercial Phase 1 (2026-12-03): ``invalid_grant`` means the
    refresh token is dead — revoked by the user at
    myaccount.google.com, or expired because the OAuth app is
    still in Testing (Google kills Testing refresh tokens after
    7 days). ``invalid_client`` / ``unauthorized_client`` /
    ``deleted_client`` are equally unrecoverable — the client
    itself is dead, not the token — and this is the live scenario
    after the 3 Dec secret rotation. Retrying any of them, and
    keeping the file, only produces the same failure forever
    while Settings shows "Connected". Network errors, timeouts
    and 5xx responses are NOT unrecoverable — the token may be
    fine and the next attempt may succeed, so the file stays.
    """
    text = str(exc).lower()
    return any(marker in text for marker in _UNRECOVERABLE_REFRESH_ERRORS)


def _is_client_error(exc: Exception) -> bool:
    """True when the refresh failed because the OAuth CLIENT is
    dead (invalid/unauthorized/deleted client) rather than the
    token — the fix may be an app update, not just a re-sign-in."""
    text = str(exc).lower()
    return any(marker in text for marker in (
        "invalid_client", "unauthorized_client", "deleted_client"))


def _delete_token_file(token_name="google_token.json") -> None:
    """Deletes a token file (best-effort) — the local half of
    "this sign-in is dead". The caller phrases the message."""
    try:
        _token_path(token_name).unlink(missing_ok=True)
    except Exception:  # noqa: BLE001 — delete is best-effort
        pass


def _load_credentials_detailed(token_name="google_token.json", scopes=None):
    """(credentials, state, detail) — WHY loading did or didn't work.

    States: "ok"; "not_connected" (no token file); "libs_missing"
    (the google packages aren't installed); "auth" (a token file
    exists but the sign-in was rejected — expired beyond refresh,
    revoked, or unreadable — so it needs renewing).

    Commercial Phase 1 (2026-12-03): an unrecoverable refresh
    failure (``invalid_grant`` — revoked, or a Testing-mode
    token past its 7 days) DELETES the token file and says so
    in the detail. The old behaviour kept the dead file, so
    is_connected() kept reporting "Connected" and every load
    failed the same way forever. Recoverable failures (network,
    timeout) leave the file alone."""
    path = _token_path(token_name)
    if not path.exists():
        return None, "not_connected", ""
    try:
        from google.oauth2.credentials import Credentials
    except ImportError as e:  # noqa: BLE001 — ModuleNotFoundError included
        return None, "libs_missing", _auth_detail(e)
    # v5.47 (programme item 14): the file on disk is a protected
    # envelope, so the credentials are built from the UNPROTECTED
    # JSON text (_read_token_text), never by handing the file to
    # google-auth. A protected file that cannot be unprotected
    # reads as no token at all — the not-connected path.
    text = _read_token_text(token_name)
    if text is None:
        return None, "not_connected", ""
    try:
        creds = _credentials_from_token_text(Credentials, text, scopes,
                                             token_name)
        if creds is not None and creds.expired and creds.refresh_token:
            from google.auth.transport.requests import Request

            creds.refresh(partial(
                Request(), timeout=GOOGLE_AUTH_REFRESH_TIMEOUT_S))
            try:
                _save_credentials(creds, token_name)
            except Exception as save_e:  # noqa: BLE001 — A8: the
                # refresh SUCCEEDED; only the re-save failed. The
                # old code let this land in the generic except
                # below, which discarded the valid refreshed
                # credentials and misreported "auth". Return the
                # refreshed credentials with the save failure as a
                # warning — the next load refreshes again.
                return creds, "ok", (
                    "The sign-in was refreshed, but VYUK couldn't "
                    "save the refreshed sign-in — it will need "
                    "refreshing again next time. "
                    f"({_auth_detail(save_e)})")
    except ImportError as e:  # noqa: BLE001 — google.auth missing mid-refresh
        return None, "libs_missing", _auth_detail(e)
    except Exception as e:  # noqa: BLE001 — rejected / revoked / corrupt
        _log_credential_failure(e)
        if _is_unrecoverable_refresh_error(e):
            _delete_token_file(token_name)
            detail = (
                "The stored Google sign-in was revoked or expired "
                "beyond recovery, so it has been removed — sign in "
                "again.")
            if _is_client_error(e):
                detail += (
                    " If signing in again fails the same way, the "
                    "app's Google client has changed — update or "
                    "reinstall VYUK.")
            return None, "auth", f"{detail} ({_auth_detail(e)})"
        return None, "auth", _auth_detail(e)
    if creds is None:
        _log_credential_failure(ValueError("stored sign-in read as empty"))
        return None, "auth", "the stored sign-in couldn't be read"
    if creds.expired and not creds.refresh_token:
        # A7: an expired credential with no refresh token used to
        # fall through to "ok" while is_connected() for the same
        # file returns False — callers then used a dead access
        # token. An expired token with nothing to refresh from is
        # an auth failure, not a working sign-in.
        _log_credential_failure(
            ValueError("stored sign-in expired with no refresh token"))
        return None, "auth", (
            "The stored Google sign-in has expired and has no "
            "refresh token — sign in again.")
    return creds, "ok", ""


def _load_credentials(token_name="google_token.json", scopes=None):
    """Loads the stored credentials, refreshing (and re-saving) them
    when expired. Returns None when there is nothing usable."""
    creds, _state, _detail = _load_credentials_detailed(token_name, scopes)
    return creds
