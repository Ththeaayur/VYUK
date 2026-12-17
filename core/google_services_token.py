"""Part of the core/google_services.py split (B25): google_services_token. Move only — see core/google_services.py for the facade.

Round-3 OAuth build (2026-11-21): the token helpers are PARAMETERIZED
(token_name / scopes / client_config) so core/gemini_oauth.py reuses this
exact machinery for the Gemini sign-in — same envelope storage, same
refresh-on-load, same revoke-on-disconnect — with a separate scope set
and token file (data/gemini_token.json). Every parameter defaults to the
Calendar/Gmail behaviour, so the existing call sites are unchanged."""

import datetime
import hashlib
import json
import os
import time
from functools import partial
from pathlib import Path
from .google_services_helpers import _auth_detail  # Phase 0: full auth errors, not 120-char cuts
from .google_services_helpers import CALENDAR_EVENTS_READONLY_SCOPE, CALENDAR_EVENTS_SCOPE, GMAIL_COMPOSE_SCOPE, GMAIL_READONLY_SCOPE, GMAIL_SEND_SCOPE, _LIBS_MISSING  # INTENTIONAL (B25): SCOPES is built from the scope constants; connect() returns _LIBS_MISSING
from . import store_base
from .privacy_copy import CONNECTED_OK as _CONNECTED_OK  # L-32 (batch 8): the verdict sentence lives in privacy_copy.py


# Phase 14 (14a, 2026-12-05): the default scope set, after the
# owner reversed the gmail.readonly exclusion. gmail.readonly
# is RESTRICTED (paid annual CASA assessment for public
# release) and gmail.compose is RESTRICTED too (drafts.create
# needs it; gmail.send alone does not reach drafts — D-A42).
# Both are in the default because the app IS in Testing today,
# where requesting them for listed test users is lawful; the
# public gate is the release checklist (verification + CASA, or
# a written on-device exemption), not the request. A token
# granted with an older set has no mail-read scope; the gmail
# read tools surface that honestly (see _read_scope_failure /
# _is_scope_error) instead of pretending to be connected.
# calendar.readonly is replaced by the narrower
# calendar.events.readonly. What the default grants:
# read/search mail, save drafts, read/create/reschedule/cancel
# calendar events, send mail.
SCOPES = [
    GMAIL_READONLY_SCOPE,
    GMAIL_COMPOSE_SCOPE,
    GMAIL_SEND_SCOPE,
    CALENDAR_EVENTS_READONLY_SCOPE,
    CALENDAR_EVENTS_SCOPE,
]

# The pre-Phase-1 scope set, kept ONLY for the Advanced BYOK
# path (Settings → Your world → Advanced): a user who connects
# with their OWN Google Cloud project can still grant mail
# reading, at the cost of the Cloud Console chore. Never the
# default, never on the first-run path. Phase 14 (14a) adds
# gmail.compose so BYOK users can save drafts too.
BYOK_SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.compose",
    "https://www.googleapis.com/auth/calendar.readonly",
    GMAIL_SEND_SCOPE,
    CALENDAR_EVENTS_SCOPE,
]

# Phase 18 §5d (D-TOK-2): least privilege, enforced in code.
# A connect call may request ONLY scopes from these two known
# sets — the $0 default, or the Advanced own-project set. A
# scope outside both is refused before any browser opens: a
# sign-in must never silently gain a scope the product did not
# name (least privilege is a code rule, not a Console habit).
# The Advanced path names itself by passing BYOK_SCOPES
# explicitly (gui/window_brain_services.py); nothing else may
# pass scopes at all.
FROZEN_GOOGLE_SCOPES = [
    "https://www.googleapis.com/auth/generative-language.retriever",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/userinfo.profile",
    "openid",
    "email",
    "profile",
    CALENDAR_EVENTS_READONLY_SCOPE,
    CALENDAR_EVENTS_SCOPE,
    GMAIL_SEND_SCOPE,
    GMAIL_READONLY_SCOPE,
    GMAIL_COMPOSE_SCOPE,
]

_KNOWN_SCOPES = frozenset(FROZEN_GOOGLE_SCOPES) | frozenset(BYOK_SCOPES)


def _unknown_scopes(scopes) -> list:
    return [s for s in (scopes or []) if s not in _KNOWN_SCOPES]


def _scope_gate_refusal(scopes) -> str | None:
    unknown = _unknown_scopes(scopes)
    if not unknown:
        return None
    return (
        "Couldn't connect - the sign-in asked for a scope "
        f"VYUK doesn't use ({unknown[0]}). VYUK signs in "
        "with its verified Google scope set, or the Advanced "
        "own-project set - nothing else.")

GOOGLE_AUTH_REFRESH_TIMEOUT_S = 30

# Wave 4c (W-69, 2026-12-06): the revoke call's timeout. Was 3 s
# — short enough that a slow connection timed out the revoke and
# the disconnect reported "Google could not be reached" when the
# revoke would have completed a few seconds later. 10 s: a revoke
# is one small POST; ten seconds is ample for it on a bad link,
# and a disconnect that hangs is still bounded.
GOOGLE_REVOKE_TIMEOUT_S = 10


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
    """Where the OAuth token lives: the active profile's data dir,
    next to the memory DB (with no profiles registry, the project
    data dir — see core/config.py DATA_DIR). token_name selects the
    file — "google_token.json" for Calendar/Gmail, "gemini_token.json"
    for the Gemini sign-in (same envelope, separate token)."""
    from core.profiles import effective_data_dir

    return Path(effective_data_dir()) / token_name


# Phase 18 §5d (D-TOK-1): the token's one store is the OS
# keyring — service "VYUK", one username per token file. The
# username is the SLOT, not the account email: VYUK holds
# exactly one Google account per token file (core/google_signin:
# no multi-account support — a second sign-in replaces the
# first), so the slot IS the account, and the email is a UI
# display value (current_account_email()), not part of the key
# name. Deriving the name from the email would need a network
# call at every save/load — including the refresh re-save, which
# has no account context — and the save, load and delete paths
# would disagree about the name. The slot never disagrees.
_KEYRING_SERVICE = "VYUK"
_TOKEN_KEYRING_USERS = {
    "google_token.json": "google:default",
    "gemini_token.json": "gemini:default",
}


def _active_profile_slug() -> str:
    try:
        from .config import DATA_DIR
        from .profiles import active_profile

        return str(active_profile(DATA_DIR) or "owner")
    except Exception:
        return "owner"


def _token_keyring_username(token_name="google_token.json",
                            slug=None) -> str:
    known = _TOKEN_KEYRING_USERS.get(token_name)
    base = known if known is not None else \
        f"{Path(token_name).stem}:default"
    who = _active_profile_slug() if slug is None else str(slug)
    if who in ("", "owner"):
        return base
    return base.replace(":default", f":{who}")


def _token_key_id(token_name="google_token.json", slug=None) -> str:
    who = _active_profile_slug() if slug is None else str(slug)
    if who in ("", "owner"):
        return f"token:{token_name}"
    return f"token:{who}:{token_name}"


def account_fingerprint(token_name="google_token.json") -> str:
    try:
        text = _peek_token_text(token_name)
        data = json.loads(text) if text is not None else None
        refresh = ""
        if isinstance(data, dict):
            refresh = str(data.get("refresh_token") or "")
    except Exception:
        refresh = ""
    if not refresh:
        return ""
    return hashlib.sha256(refresh.encode("utf-8")).hexdigest()[:16]


def _account_local_state_paths() -> list:
    from .config import DATA_DIR
    from .profiles import profile_store_path

    return [
        profile_store_path(
            "connector_sync_state.json",
            legacy=Path(DATA_DIR) / "connector_sync_state.json"),
        profile_store_path(
            "email_snoozed.json",
            legacy=Path(DATA_DIR) / "email_snoozed.json"),
    ]


def clear_account_local_state() -> bool:
    cleared = False
    for path in _account_local_state_paths():
        try:
            if path.exists():
                _overwrite_then_unlink(path)
                cleared = True
        except Exception:
            pass
    return cleared


def delete_profile_token_stores(slug) -> None:
    who = str(slug or "").strip().lower()
    if who in ("", "owner"):
        return
    for token_name in ("google_token.json", "gemini_token.json"):
        try:
            store = _keyring_store()
            if store is not None:
                store.delete_secret(
                    _KEYRING_SERVICE,
                    _token_keyring_username(token_name, slug=who))
        except Exception:
            pass
        try:
            from . import secrets_store

            secrets_store.delete_protected(
                key_id=_token_key_id(token_name, slug=who))
        except Exception:
            pass


def _keyring_store():
    """The keyring driver surface: core.desktop.keyring_store's
    module-level set/get/delete — the DEFAULT engine, so the
    frozen build uses the real OS store and tests can inject a
    backend via set_backend(). A fresh KeyringStore() would
    bypass that override (it builds the real backend directly).
    None when the module cannot load at all. Engine
    unavailability is NOT None here — it is a per-call answer
    from the store ("engine_unavailable"), so the callers below
    treat it as "no keyring", never as a crash.
    """
    try:
        from .desktop import keyring_store as _ks

        return _ks
    except Exception:  # noqa: BLE001 — no store, no keyring
        return None


def _keyring_token_read(token_name="google_token.json") -> str | None:
    """The token JSON from the keyring, or None when there is no
    entry (or no usable engine). Never raises."""
    store = _keyring_store()
    if store is None:
        return None
    try:
        res = store.get_secret(
            _KEYRING_SERVICE, _token_keyring_username(token_name))
    except Exception:  # noqa: BLE001 — a broken store reads as empty
        return None
    if isinstance(res, dict) and res.get("ok"):
        value = res.get("secret")
        return value if isinstance(value, str) else None
    return None


def _keyring_token_write(token_name="google_token.json",
                        text: str = "") -> bool:
    """Store the token JSON in the keyring. False when the engine
    is unavailable or the write did not read back — the caller
    falls back to the envelope file, so a failed write NEVER
    loses the token."""
    store = _keyring_store()
    if store is None:
        return False
    try:
        res = store.set_secret(
            _KEYRING_SERVICE, _token_keyring_username(token_name),
            text)
    except Exception:  # noqa: BLE001 — a broken store is a failed write
        return False
    return bool(isinstance(res, dict) and res.get("ok"))


def _keyring_token_delete(token_name="google_token.json"
                          ) -> tuple[bool, str | None]:
    """Delete the keyring entry, verified by read-back (the
    store's own guarantee). Returns (gone, detail): a missing
    entry is already gone (True, None) — disconnect must not
    fail on an entry that was never there. engine_unavailable
    is (False, reason) — the caller reports it, never hides it.
    """
    store = _keyring_store()
    if store is None:
        return False, "the keyring module could not be loaded"
    try:
        res = store.delete_secret(
            _KEYRING_SERVICE, _token_keyring_username(token_name))
    except Exception as e:  # noqa: BLE001 — a broken store
        return False, f"the keyring delete failed ({e})"
    if isinstance(res, dict) and res.get("ok"):
        return True, None
    reason = str(res.get("reason", "")) if isinstance(res, dict) else ""
    if "no secret is stored" in reason:
        return True, None
    if reason == "engine_unavailable":
        # No usable engine means nothing could ever have been
        # stored through it on this machine — there is nothing
        # to delete, and the verification read below agrees.
        return True, None
    return False, reason or "the keyring delete failed"


def token_store_location(token_name="google_token.json") -> str:
    """Where a token lives right now: "keyring", "envelope-file",
    or "none". Doctor reports this verbatim (Phase 18 §5d,
    D-TOK-1 — the fallback must be visible, never silent)."""
    if _keyring_token_read(token_name) is not None:
        return "keyring"
    if _token_path(token_name).exists():
        return "envelope-file"
    return "none"


def _overwrite_then_unlink(path: Path) -> bool:
    """Overwrite a file's bytes with random bytes of the same
    length, then unlink it (Phase 18 §4d, D-DEL-1). An unlinked
    file's bytes survive on disk until overwritten — a delete
    that only unlinks leaves the secret readable. Best-effort
    and never raising: a failed overwrite still attempts the
    unlink, and a failed unlink still reports False. Returns
    True only when the path is absent afterwards."""
    try:
        size = path.stat().st_size
    except OSError:
        return not path.exists()
    try:
        with open(path, "r+b") as f:
            f.write(os.urandom(size))
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass  # fsync is a durability nicety, never a failure
    except OSError:
        pass  # overwrite failed: the unlink below still runs
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass
    return not path.exists()


def _remove_stale_token_file(token_name="google_token.json") -> None:
    """Remove a token file that the keyring has superseded
    (best-effort, never raising): when the keyring holds the
    token, a file copy is a stale second copy, and a second copy
    is a second thing to delete."""
    try:
        path = _token_path(token_name)
    except Exception:  # noqa: BLE001 — no path, nothing stale
        return
    if path.exists():
        _overwrite_then_unlink(path)


def _save_token_text(text: str, token_name="google_token.json") -> None:
    """Writes the token, protected (v5.47, programme item 14).

    Phase 18 §5d (D-TOK-1): the token lives in the OS keyring
    when a usable engine exists — the file is then not written
    at all, and a stale file copy is removed. When no engine is
    usable the envelope file is the fallback (what lands on disk
    is the secrets_store envelope of the token JSON, via the same
    tmp + os.replace atomic-write discipline as before, chmod
    0600 best-effort), and Doctor names it as such. A failed
    keyring write NEVER loses the token: the file is written
    instead.
    """
    if _keyring_token_write(token_name, text):
        _remove_stale_token_file(token_name)
        try:
            from . import secrets_store

            secrets_store.delete_protected(
                key_id=_token_key_id(token_name))
        except Exception:
            pass
        return
    from . import secrets_store

    path = _token_path(token_name)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    try:
        tmp.unlink(missing_ok=True)
    except OSError:
        pass  # best-effort; os.open(O_EXCL) below will complain
    protected = secrets_store.protect_text(
        text, key_id=_token_key_id(token_name))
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


def _token_shape(text) -> tuple[bool, object]:
    try:
        data = json.loads(text)
    except Exception:
        return False, None
    if not isinstance(data, dict):
        return False, None
    usable = bool(
        (isinstance(data.get("refresh_token"), str)
         and data["refresh_token"].strip())
        or (isinstance(data.get("token"), str)
            and data["token"].strip()))
    expiry = None
    raw_expiry = data.get("expiry")
    if raw_expiry:
        try:
            expiry = datetime.datetime.fromisoformat(
                str(raw_expiry).replace("Z", "+00:00"))
            if expiry.tzinfo is None:
                expiry = expiry.replace(
                    tzinfo=datetime.timezone.utc)
        except Exception:
            expiry = None
    return usable, expiry


def _file_token_is_newer(file_text, keyring_text) -> bool:
    if not file_text or file_text == keyring_text:
        return False
    file_usable, file_expiry = _token_shape(file_text)
    if not file_usable:
        return False
    keyring_usable, keyring_expiry = _token_shape(keyring_text)
    if not keyring_usable:
        return True
    if file_expiry is not None and keyring_expiry is None:
        return True
    return bool(file_expiry is not None
                and keyring_expiry is not None
                and file_expiry > keyring_expiry)


def _read_token_file_text(token_name="google_token.json",
                          migrate=True) -> str | None:
    """The token JSON from the envelope file only — no keyring,
    no migration. The file half of _read_token_text, kept
    separate so the disconnect path can read the token for
    revocation without migrating (and then deleting) it first.

    A protected file is unprotected here; an unprotected file is
    legacy plaintext (pre-v5.47): a usable token is used AND
    rewritten protected via _save_token_text (first-run
    migration — the rewrite is best-effort; a read-only data
    dir keeps the legacy file working, just unmigrated). A
    file that is not a usable token is left exactly as found:
    migration must never convert or delete data it cannot
    recognise. A protected file that cannot be unprotected
    returns None, exactly like a missing file."""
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
    if migrate and _token_shape(raw)[0]:
        try:
            _save_token_text(raw, token_name)
        except Exception:  # noqa: BLE001 — migration is best-effort
            pass
    return raw


def _read_token_text(token_name="google_token.json") -> str | None:
    """The token JSON text, or None when there is no usable token
    (v5.47, programme item 14) — the ONE read path for the token,
    so no caller can accidentally parse the envelope (or, worse,
    ship it somewhere) as if it were the token.

    Phase 18 §5d (D-TOK-1): the keyring is the primary store.
    When only the envelope file holds the token — no usable
    engine, or a pre-migration install — the file is read; if
    the engine IS usable, the token is moved to the keyring
    (verified by read-back) and the file is
    overwritten-then-unlinked, so the migration is one-time and
    leaves no copy behind. A failed move keeps the file as the
    source: migration never breaks auth.

    When BOTH stores hold a token, the newer one wins by
    expiry. A file token can reappear after the keyring move
    when an older build ran again and signed in afresh, or a
    backup was restored; deleting it unread would destroy the
    current sign-in and resurrect the stale keyring one. A
    usable file token that is older or identical beside a
    usable keyring token is the stale copy and is removed; an
    unusable file is left in place, never converted or deleted
    by a read.
    """
    keyring_text = _keyring_token_read(token_name)
    file_text = _read_token_file_text(token_name, migrate=False)
    if keyring_text is not None and file_text is not None:
        if _file_token_is_newer(file_text, keyring_text):
            if _keyring_token_write(token_name, file_text):
                _overwrite_then_unlink(_token_path(token_name))
                try:
                    from . import secrets_store

                    secrets_store.delete_protected(
                        key_id=_token_key_id(token_name))
                except Exception:
                    pass
            return file_text
        if _token_shape(keyring_text)[0] and (
                _token_shape(file_text)[0] or not file_text.strip()):
            _remove_stale_token_file(token_name)
            return keyring_text
        return keyring_text
    if keyring_text is not None:
        return keyring_text
    if file_text is None:
        return None
    if not _token_shape(file_text)[0]:
        return file_text
    text = _read_token_file_text(token_name)
    if text is None:
        return None
    if _keyring_token_write(token_name, text):
        _overwrite_then_unlink(_token_path(token_name))
        try:
            from . import secrets_store

            secrets_store.delete_protected(
                key_id=_token_key_id(token_name))
        except Exception:
            pass
    return text


def _peek_token_text(token_name="google_token.json") -> str | None:
    keyring_text = _keyring_token_read(token_name)
    file_text = _read_token_file_text(token_name, migrate=False)
    if keyring_text is not None and file_text is not None:
        if _file_token_is_newer(file_text, keyring_text):
            return file_text
        return keyring_text
    if keyring_text is not None:
        return keyring_text
    return file_text


def _save_credentials(creds, token_name="google_token.json") -> None:
    _save_token_text(creds.to_json(), token_name)


def _snapshot_token_store(token_name="google_token.json") -> dict:
    path = _token_path(token_name)
    file_raw = None
    if path.exists():
        file_raw = path.read_text(encoding="utf-8",
                                  errors="surrogateescape")
    return {"keyring": _keyring_token_read(token_name),
            "file": file_raw}


def _restore_token_store(token_name, snapshot: dict) -> bool:
    keyring_old = snapshot.get("keyring")
    file_old = snapshot.get("file")
    ok = True
    if keyring_old is None:
        gone, _detail = _keyring_token_delete(token_name)
        ok = ok and gone
    else:
        ok = ok and _keyring_token_write(token_name, keyring_old)
    try:
        path = _token_path(token_name)
        if file_old is None:
            ok = ok and _overwrite_then_unlink(path)
        else:
            store_base.atomic_write(
                path, file_old.encode(
                    "utf-8", errors="surrogateescape"))
            try:
                os.chmod(path, 0o600)
            except Exception:
                pass
            from . import secrets_store

            secrets_store.tighten_windows_file_acl(path)
    except Exception:
        ok = False
    try:
        path = _token_path(token_name)
        file_now = (path.read_text(encoding="utf-8",
                                   errors="surrogateescape")
                    if path.exists() else None)
    except Exception:
        file_now = object()
    keyring_now = _keyring_token_read(token_name)
    if keyring_old is not None and keyring_now != keyring_old:
        ok = False
    if keyring_old is None and keyring_now is not None:
        ok = False
    if file_now != file_old:
        ok = False
    return ok


def is_connected(token_name="google_token.json", *, probe=False,
                 force_probe=False) -> bool:
    """True when a usable token file exists: it parses, and it either
    carries a refresh token (the normal case — access can always be
    renewed) or its access token hasn't expired yet. Pure stdlib: this
    must answer correctly even when the google libs aren't installed.

    That is the LOCAL answer — "a usable token is stored here".
    A token revoked at Google still answers True until its access
    token expires and a refresh fails, so a caller that needs the
    truth at Google passes probe=True (Wave 4c, W-68): the live
    probe asks Google and caches the answer (see
    _probe_connected_live). probe=False stays the default because
    the local check is what the hot paths need — _resolve_service
    calls this on every Gmail/Calendar tool call, and a network
    round-trip there would tax every mail read. force_probe
    bypasses the probe cache: the voice status tool passes it,
    because when the owner ASKS "is Google connected?" the answer
    must be true now, not true five minutes ago.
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
    local = False
    if data.get("refresh_token"):
        local = True
    else:
        expiry = data.get("expiry")
        if expiry:
            try:
                when = datetime.datetime.fromisoformat(
                    str(expiry).replace("Z", "+00:00")
                )
                if when.tzinfo is None:
                    when = when.replace(tzinfo=datetime.timezone.utc)
                local = when > datetime.datetime.now(
                    datetime.timezone.utc)
            except Exception:  # noqa: BLE001
                local = False
    if not local:
        return False
    if not probe:
        return True
    return _probe_connected_live(token_name, force=force_probe)


def is_connected_live(token_name="google_token.json", *,
                      force=False) -> bool:
    """The LIVE answer to "is Google connected?": the local token
    check plus a real probe at Google (Wave 4c, W-68). True only
    when a token is stored AND Google still honours it. False when
    there is no token, or when Google says the token is dead
    (revoked, or a Testing token past its 7 days). The voice
    status tool (google_connection_status) calls this with
    force=True; anything else that needs the live answer and can
    tolerate a cached one within _LIVE_PROBE_TTL_S passes
    force=False. Never raises; a probe that cannot tell (network
    down, timeout) falls back to the local answer — a network
    failure is not evidence of revocation."""
    return is_connected(token_name, probe=True, force_probe=force)


# ---------------------------------------------------------------------------
# Wave 4c (W-68): the live connectivity probe
#
# Caching shape (the plan's open question, decided here): the probe
# is cached per token file for _LIVE_PROBE_TTL_S (300 s), keyed by
# a fingerprint of the token text — a local disconnect or reconnect
# changes the fingerprint and invalidates the cache at once, so a
# cached answer can never outlive the token it probed. The cache
# serves the frequent status reads (GUI pages, the briefing) that
# must not pay a network round-trip each time. A probe that cannot
# tell (network error, timeout, an unexpected HTTP status) is NOT
# cached and falls back to the local answer: an unknown is not a
# "no", and a network blip must not pin "connected" or "not
# connected" for five minutes.
# ---------------------------------------------------------------------------

# The probe call: Gmail users/me/profile — the smallest
# authenticated GET every scope set we issue carries
# (gmail.readonly in SCOPES/BYOK_SCOPES; gmail.send alone would
# not reach it, but no token we issue carries send without
# readonly). The access token travels in the Authorization
# header, never in the URL.
_GOOGLE_PROFILE_PROBE_URL = (
    "https://gmail.googleapis.com/gmail/v1/users/me/profile")
_GOOGLE_LIVE_PROBE_TIMEOUT_S = 10
_LIVE_PROBE_TTL_S = 300
# token_name -> (token-text fingerprint, live?, probed_at monotonic)
_LIVE_PROBE_CACHE: dict[str, tuple[str, bool, float]] = {}


def _probe_google_live(token_name="google_token.json"):
    """The probe itself: True when Google still honours the stored
    token, False when Google says it is dead, None when the probe
    could not tell. Loads the credentials (refreshing when expired
    — an unrecoverable refresh already deletes the dead file in
    _load_credentials_detailed, so that case reads False here
    without a probe call), then one light GET. 200 = live. 401 =
    dead at Google. 403 = Google knows the token but a scope is
    missing — the sign-in is live, the permission is the problem,
    so that still reads live. Any other HTTP status, a network
    error, or a timeout reads None (unknown), never False."""
    creds, _state, _detail = _load_credentials_detailed(token_name)
    if creds is None:
        return False
    access = getattr(creds, "token", "") or ""
    if not access:
        return False
    try:
        import urllib.error
        import urllib.request

        req = urllib.request.Request(
            _GOOGLE_PROFILE_PROBE_URL,
            headers={"Authorization": f"Bearer {access}"})
        with urllib.request.urlopen(
                req, timeout=_GOOGLE_LIVE_PROBE_TIMEOUT_S):
            pass  # any 2xx is "live" — the body is never read
        from . import record_family as _rf

        _rf.record_egress_quiet(
            "google-auth", "sign-in",
            purpose="to check your Google sign-in is live, "
                    "at most one entry an hour",
            dedupe_seconds=3600)
        return True
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            return False  # dead at Google: revoked / expired
        if exc.code == 403:
            # Live token, missing scope — the sign-in is live,
            # the permission is the problem, so still "connected".
            return True
        return None  # any other status: unknown, never a verdict
    except Exception:  # noqa: BLE001 — network/timeout: unknown
        return None


def _probe_connected_live(token_name="google_token.json", *,
                          force=False) -> bool:
    """The cached live probe: False fast when no token is stored,
    the cached verdict when fresh (same token text, within TTL),
    else a fresh probe. An unknown probe falls back to the local
    answer and is never cached."""
    text = _read_token_text(token_name)
    if text is None:
        return False
    fingerprint = hashlib.sha256(text.encode("utf-8")).hexdigest()
    now = time.monotonic()
    if not force:
        cached = _LIVE_PROBE_CACHE.get(token_name)
        if (cached is not None and cached[0] == fingerprint
                and now - cached[2] <= _LIVE_PROBE_TTL_S):
            return cached[1]
    live = _probe_google_live(token_name)
    if live is None:
        return is_connected(token_name)
    _LIVE_PROBE_CACHE[token_name] = (fingerprint, live, now)
    return live


# 10b #10 (Tier 3 A9): the consent wait is bounded — after this
# many seconds with no redirect the flow times out (plain-words
# TimeoutError, nothing connected) instead of waiting forever.
_CONSENT_TIMEOUT_S = 300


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
    - access_type="offline" — passed EXPLICITLY (10b #10, Tier 3
      A9), not relied on as authorization_url()'s setdefault:
      it is what makes Google issue a refresh token. Without
      it the sign-in works once and then dies at the first
      expiry, which is exactly the failure the old flow
      assumed away.
    - timeout_seconds=300 — the wait for the consent redirect
      is BOUNDED (10b #10): after 5 minutes with no response
      the flow raises TimeoutError in plain words and nothing
      is connected, instead of waiting forever. Cancel path:
      the library offers no cancel callback, and closing the
      browser tab does NOT cancel the wait — the timeout is
      the cancel path. A user who walks away waits at most
      5 minutes, never forever.
    """
    requested = list(scopes) if scopes is not None else list(SCOPES)
    refusal = _scope_gate_refusal(requested)
    if refusal is not None:
        raise ValueError(refusal)
    from google_auth_oauthlib.flow import InstalledAppFlow
    try:
        from google_auth_oauthlib.flow import (
            WSGITimeoutError as _FlowTimeout,
        )
    except ImportError:  # noqa: BLE001 — old library: no timeout error
        _FlowTimeout = None

    os.environ["OAUTHLIB_RELAX_TOKEN_SCOPE"] = "1"
    flow = InstalledAppFlow.from_client_config(
        client_config, requested
    )
    try:
        creds = flow.run_local_server(
            host="127.0.0.1", port=0, prompt="consent",
            include_granted_scopes="true",
            access_type="offline",
            timeout_seconds=_CONSENT_TIMEOUT_S)
        from . import record_family as _rf

        _rf.record_egress_quiet(
            "google-auth", "sign-in",
            purpose="to sign you in to Google")
        return creds
    except Exception as e:  # noqa: BLE001 — timeout is reworded, rest re-raised
        if _FlowTimeout is not None and isinstance(e, _FlowTimeout):
            raise TimeoutError(
                "the Google sign-in timed out after 5 minutes — "
                "nothing was connected. Try again when you are "
                "ready to approve it in the browser.") from e
        raise


def connect(client_config=None, scopes=None, token_name="google_token.json",
            connected_ok=None, no_codes=None) -> str:
    """Connects VYUK to the user's Google account with the default
    scope set (calendar read/write + send mail + read mail and
    save drafts in Testing — see SCOPES) — or, when the caller
    passes scopes, with that set instead (the Advanced BYOK path
    passes BYOK_SCOPES, which also carries gmail.readonly and
    gmail.compose).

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
    try:
        from .config import DATA_DIR
        from .profiles import google_allowed

        verdict = google_allowed(DATA_DIR)
    except Exception:
        return ("I could not check whether this profile may "
                "connect a Google account, so nothing was "
                "connected. Try again.")
    if not verdict.get("allowed"):
        return str(verdict.get("reason") or
                   "Google is not allowed for this profile.")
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
    if scopes is not None:
        refusal = _scope_gate_refusal(scopes)
        if refusal is not None:
            return refusal
    try:
        creds = _run_flow(client_config, scopes)
    except ImportError:
        return _LIBS_MISSING + " (google-auth-oauthlib is missing)."
    except Exception as e:  # noqa: BLE001
        return f"Couldn't connect to Google ({_auth_detail(e)})."
    previous_fingerprint = account_fingerprint(token_name)
    try:
        previous = _snapshot_token_store(token_name)
    except Exception as e:
        return (
            "Google said yes, but VYUK could not read the current "
            f"sign-in to protect it ({_auth_detail(e)}) - no "
            "sign-in was kept.")
    try:
        _save_credentials(creds, token_name)
    except Exception as e:
        restored = _restore_token_store(token_name, previous)
        kept = ("no sign-in was kept" if restored else
                "the previous sign-in could not be fully restored")
        return (
            "Google said yes, but VYUK couldn't save the sign-in "
            f"({_auth_detail(e)}) - {kept}.")
    if not is_connected(token_name):
        restored = _restore_token_store(token_name, previous)
        kept = ("no sign-in was kept" if restored else
                "the previous sign-in could not be fully restored")
        return (
            "Google said yes, but the saved sign-in didn't verify "
            f"- {kept}. Try connecting again.")
    if (token_name == "google_token.json" and previous_fingerprint
            and account_fingerprint(token_name)
            != previous_fingerprint):
        clear_account_local_state()
    from .google_release import note_signin

    note_signin()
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

def _clear_token_memory_caches(token_name="google_token.json") -> None:
    """Step (4) of the verified delete, shared with the
    dead-token cleanup: drop every in-memory cache keyed by or
    derived from token material — this module's live-probe
    fingerprint for the slot, and the signed-in-email cache.
    Never raises."""
    _LIVE_PROBE_CACHE.pop(token_name, None)
    try:
        from . import gemini_oauth as _gemini_oauth

        _gemini_oauth.clear_email_cache()
    except Exception:  # noqa: BLE001 — cache clear never blocks
        pass


def _token_label(token_name="google_token.json") -> str:
    """The plain-words name of a token slot for sentences."""
    if token_name == "gemini_token.json":
        return "the Gemini sign-in"
    return "the Google sign-in"

def disconnect(token_name="google_token.json") -> str:
    """Removes ONE local token, verified (Phase 18 §5d D-TOK-4 /
    §4d D-DEL-1 — the same five steps, in the same order, as
    "Delete this key"):

    (1) revoke at Google (best-effort — a failed revocation
    never blocks the disconnect; the local wipe is what stops
    VYUK, and the sentence says when Google could not be
    reached); (2) delete from the keyring, verified by read-back
    (a missing entry is already gone, not a failure); (3)
    overwrite the old file's bytes, then unlink it; (4) clear
    in-memory copies — the live-probe cache entry for this
    token (a token-text fingerprint) and the signed-in-email
    cache in core/gemini_oauth (Batch 6, F-42: it held the
    refresh token itself as its key and survived disconnect,
    contradicting the no-trace sentence). The Credentials
    objects are per-call locals that drop when the caller
    drops them, and the next load re-reads the store and finds
    nothing; (5) verify by scanning — the keyring entry's
    absence + the file's absence + the self-scan over the
    logs.

    The result is a sentence, not a return code (D-DEL-2): a
    step that fails names the step and what remains, so a delete
    that reports success while a copy survives cannot happen.

    A1 (shared refresh token): the merged one-tap sign-in saves
    ONE credential to BOTH token files, so the two files hold the
    same refresh token. Revoking it here would silently kill the
    other side — signing out of the cloud brain would disconnect
    Calendar/Mail, and vice versa. When the other file holds the
    same refresh token, this side deletes its local file WITHOUT
    revoking, and says so: the other side stays connected until
    it is disconnected too.
    """
    label = _token_label(token_name)
    # (1) revoke at Google — best-effort. The token value is
    # read WITHOUT migrating it first (keyring read, then the
    # file read): migrating a token about to be deleted would
    # write a copy that step (2) then has to delete again.
    token_text = _keyring_token_read(token_name)
    file_text = _read_token_file_text(token_name, migrate=False)
    if file_text and (not token_text
                      or _file_token_is_newer(file_text, token_text)):
        token_text = file_text
    token_value = ""
    try:
        data = json.loads(token_text) if token_text is not None else None
        if isinstance(data, dict):
            token_value = (data.get("refresh_token")
                           or data.get("token") or "")
    except Exception:  # noqa: BLE001 — no readable token
        token_value = ""
    # A1: when the other token file holds the same refresh token,
    # revoking would silently kill the other side — skip the
    # revoke and say so; the local verified delete still runs.
    shared = bool(token_value) and _other_token_shares_refresh(token_name)
    revoked = False
    if token_value and not shared:
        try:
            import urllib.parse
            import urllib.request

            body = urllib.parse.urlencode({"token": token_value}).encode()
            req = urllib.request.Request(
                "https://oauth2.googleapis.com/revoke", data=body
            )
            urllib.request.urlopen(
                req, timeout=GOOGLE_REVOKE_TIMEOUT_S).close()
            revoked = True
            from . import record_family as _rf

            _rf.record_egress_quiet(
                "google-auth", "sign-in",
                purpose="to disconnect your Google sign-in")
        except Exception:  # noqa: BLE001 — revocation is a nice-to-have
            pass
    # (2) keyring delete (verified by the store's own read-back).
    keyring_gone, keyring_detail = _keyring_token_delete(token_name)
    try:
        from . import secrets_store

        raw_envelope = None
        try:
            raw_envelope = _token_path(token_name).read_text(
                encoding="utf-8")
        except Exception:
            raw_envelope = None
        if not secrets_store.delete_protected(
                key_id=_token_key_id(token_name), envelope=raw_envelope):
            keyring_gone = False
            keyring_detail = "the protected token copy remains"
    except Exception:
        keyring_gone = False
        keyring_detail = "the protected token copy remains"
    # (3) overwrite the file's bytes, then unlink it.
    file_gone = _delete_token_file(token_name)
    _clear_token_memory_caches(token_name)
    account_state_cleared = False
    if token_name == "google_token.json":
        account_state_cleared = clear_account_local_state()
    # (5) verify: the keyring entry's absence + the file's
    # absence + the self-scan over the logs.
    keyring_absent = _keyring_token_read(token_name) is None
    file_absent = not _token_path(token_name).exists()
    scan_hits = 0
    try:
        from . import audit as _audit

        scan_hits = len(
            _audit.scan_logs_for_secrets().get("hits", []))
    except Exception:  # noqa: BLE001 — the scan never breaks a delete
        scan_hits = 0
    if keyring_absent and file_absent and keyring_gone:
        sentence = (f"Disconnected — no trace of {label} found in "
                    "the keyring or the token file.")
    else:
        remaining = []
        if not keyring_absent:
            remaining.append("the keyring entry")
        if not file_absent:
            remaining.append("the token file")
        if remaining:
            sentence = (f"Disconnected, but {label} could not be fully "
                        f"removed — still present: {', '.join(remaining)}.")
        else:
            # The delete step failed but nothing verifies as
            # present — the removal itself could not be verified.
            sentence = (f"Disconnected, but {label} could not be "
                        "verified as fully removed.")
        if not keyring_gone and keyring_detail:
            sentence += f" ({keyring_detail})"
        if not file_gone:
            sentence += " The token file could not be removed."
    if account_state_cleared:
        sentence += (" Mail sync marks and snoozed-mail notes "
                     "for that account were cleared too.")
    if shared:
        sentence += (" Your other Google connection uses the same "
                     "sign-in, so it stays connected until you "
                     "disconnect it too.")
    if token_value and not revoked and not shared:
        sentence += (" Google could not be reached to revoke it — "
                     "revoke it at myaccount.google.com if you want "
                     "it dead everywhere.")
    if scan_hits:
        sentence += (f" The log scan found {scan_hits} key-shaped "
                     "string(s) and masked them in place.")
    return sentence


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
    text (v5.47, programme item 14). The library's
    from_authorized_user_info is the only constructor used.

    Phase 18 §5d (D-TOK-5): the old fallback — a short-lived temp
    file holding the PLAINTEXT token, for credential classes
    without that constructor — is DELETED, not kept as an
    accepted exception. It was reachable only for hand-rolled
    test doubles (the real google.oauth2.credentials.Credentials
    has the constructor, and it is the only production caller);
    a plaintext token on disk, however briefly, is not a price
    a token-hygiene phase pays for a test seam. A class without
    the constructor now raises TypeError instead of ever seeing
    the token touch disk.
    """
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
    if not callable(info_loader):
        raise TypeError(
            "this credential class has no "
            "from_authorized_user_info — VYUK never writes a token "
            "to a temp file to load it (Phase 18 §5d, D-TOK-5)")
    return info_loader(json.loads(text), _scopes)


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


_UNREACHABLE_REFRESH_MARKERS = (
    "connection", "connect", "timed out", "timeout", "dns",
    "getaddrinfo", "name resolution", "name or service",
    "unreachable", "network", "ssl", "certificate", "eof",
    "reset by peer", "broken pipe", "temporarily unavailable",
    "service unavailable", "bad gateway", "gateway timeout",
    "internal error", "http 500", "http 502", "http 503",
    "http 504", "500 internal", "502 bad", "503 service",
    "504 gateway",
)


def _is_unreachable_refresh_error(exc: Exception) -> bool:
    if isinstance(exc, (ConnectionError, TimeoutError)):
        return True
    text = (type(exc).__name__ + ": " + str(exc)).lower()
    return any(marker in text for marker in _UNREACHABLE_REFRESH_MARKERS)


def _is_client_error(exc: Exception) -> bool:
    """True when the refresh failed because the OAuth CLIENT is
    dead (invalid/unauthorized/deleted client) rather than the
    token — the fix may be an app update, not just a re-sign-in."""
    text = str(exc).lower()
    return any(marker in text for marker in (
        "invalid_client", "unauthorized_client", "deleted_client"))


def _delete_token_file(token_name="google_token.json") -> bool:
    """Deletes a token file — the local half of "this sign-in is
    dead". The caller phrases the message. Phase 18 §4d
    (D-DEL-1): the bytes are overwritten before the unlink, so
    a deleted token's bytes do not survive on disk. Best-effort
    and never raising; returns True only when the file is absent
    afterwards."""
    try:
        return _overwrite_then_unlink(_token_path(token_name))
    except Exception:  # noqa: BLE001 — delete is best-effort
        return not _token_path(token_name).exists()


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
    if not path.exists() and _keyring_token_read(token_name) is None:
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
    # Phase 18 §5d: the token may live in the keyring, not the
    # file — _read_token_text is the one read, and the existence
    # check above covers both stores.
    text = _read_token_text(token_name)
    if text is None:
        return None, "not_connected", ""
    loaded_fingerprint = ""
    try:
        loaded_refresh = str(
            json.loads(text).get("refresh_token") or "")
        if loaded_refresh:
            loaded_fingerprint = hashlib.sha256(
                loaded_refresh.encode("utf-8")).hexdigest()[:16]
    except Exception:
        loaded_fingerprint = ""
    try:
        creds = _credentials_from_token_text(Credentials, text, scopes,
                                             token_name)
        if creds is not None and creds.expired and creds.refresh_token:
            from google.auth.transport.requests import Request

            creds.refresh(partial(
                Request(), timeout=GOOGLE_AUTH_REFRESH_TIMEOUT_S))
            if (loaded_fingerprint
                    and account_fingerprint(token_name)
                    != loaded_fingerprint):
                return None, "auth", (
                    "The Google sign-in changed while it was "
                    "being renewed, so the old account's "
                    "credentials were discarded - try again.")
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
            # Phase 18 §1 (D-LED-1): the refresh left the machine
            # (a token went to Google's token endpoint) — one
            # ledger entry. Refreshes are rare (only when the
            # access token expired), so this does not spam.
            try:
                from . import record_family as _rf

                _rf.record_egress(
                    "google-auth", "token-refresh",
                    purpose="to renew your sign-in")
            except Exception:  # noqa: BLE001 — ledger never breaks auth
                pass
    except ImportError as e:  # noqa: BLE001 — google.auth missing mid-refresh
        return None, "libs_missing", _auth_detail(e)
    except Exception as e:  # noqa: BLE001 — rejected / revoked / corrupt
        _log_credential_failure(e)
        if _is_unrecoverable_refresh_error(e):
            if (loaded_fingerprint
                    and account_fingerprint(token_name)
                    != loaded_fingerprint):
                return None, "auth", (
                    "The Google sign-in changed while it was "
                    "being renewed, so the old account's "
                    "credentials were discarded - try again.")
            # Phase 18 §5d: the dead token may live in the
            # keyring, not the file — delete both, or
            # is_connected() keeps reporting "Connected" from
            # the surviving copy.
            _keyring_token_delete(token_name)
            try:
                from . import secrets_store

                secrets_store.delete_protected(
                    key_id=_token_key_id(token_name))
            except Exception:
                pass
            _delete_token_file(token_name)
            _clear_token_memory_caches(token_name)
            detail = (
                "The stored Google sign-in was revoked or expired "
                "beyond recovery, so it has been removed — sign in "
                "again.")
            from .google_release import first_expiry_sentence

            expiry_sentence = first_expiry_sentence()
            if expiry_sentence:
                detail += " " + expiry_sentence
            if _is_client_error(e):
                detail += (
                    " If signing in again fails the same way, the "
                    "app's Google client has changed — update or "
                    "reinstall VYUK.")
            return None, "auth", f"{detail} ({_auth_detail(e)})"
        if _is_unreachable_refresh_error(e):
            return None, "unreachable", (
                "VYUK could not reach Google to renew the "
                "sign-in. Check this PC's internet connection "
                "and try again. Your sign-in has not been "
                "removed.")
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
