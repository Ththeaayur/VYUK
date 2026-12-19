"""The .env file's persistence half of VYUK's configuration
(GAPS-21, architecture-review flaw C-V6).

Before this module, core/config.py was schema + loader +
persistence + migration + singleton in one file: the .env loader,
the atomic writer, the secret-envelope protection, the stored-value
readers and the secret-migration flush all lived next to AppConfig
and the singleton. The schema already left for core/config_spec.py
(GAPS-10); this module takes the persistence half. What stays in
core/config.py is AppConfig, the singleton, the save entry points
(save_env_setting / save_api_key) and the migration runner — the
composition seam, not the file machinery.

PROJECT_ROOT is computed here with the same expression as
core/config.py (both files live in core/, so the value is
identical); the .env file is PROJECT_ROOT / ".env".

Import-time behaviour is unchanged: importing this module
captures the pre-.env process environment and loads .env into
os.environ, exactly as core/config.py did before the split. The
load is a merge, never an overwrite — a real process-environment
value wins over the file.

C-V8 diagnostics: load_env_file() records every key in the file
that VYUK does not know (see KNOWN_ENV_KEYS) into
_ENV_FILE_DIAGNOSTICS, readable through env_file_diagnostics().
A diagnostic is not a gate — an unknown key still loads exactly
as before; the record exists so a typo'd key is visible instead
of silently doing nothing. Only the key is recorded, never the
value.
"""

from __future__ import annotations

import os
import re
import threading
import time
from pathlib import Path

from core.config_spec import (
    CONFIG_VERSION_KEY,
    ENV_ALIAS,
    ENV_KEY_FOR_FIELD,
    FIELD_FOR_ENV_KEY,
    SECRET_FIELDS,
)

# The same value as core/config.py's PROJECT_ROOT — both files
# live in core/, so parent.parent is the tree root either way.
PROJECT_ROOT = Path(__file__).resolve().parent.parent

# The import-time value of PROJECT_ROOT, for _project_root()
# below.
_DEFAULT_ROOT = PROJECT_ROOT


def _project_root() -> Path:
    """The tree root for .env purposes (GAPS-21 fix, neighbour
    run 1). The .env location has ONE documented seam:
    core.config.PROJECT_ROOT — two pre-existing tests patch it
    (test_uis6's engine-persistence test, test_config_spec's
    migration-runner test) and DATA_DIR/DB_PATH derive from it.
    When this module was split out of core/config.py, the file
    functions read this module's own PROJECT_ROOT instead, so a
    patched config root no longer steered the write and the save
    landed in the real tree (neighbour run 1: a stray .env with
    BRAIN_ENGINE=local). So the root resolves from the loaded
    config module first (core.config, or
    voice_assistant.core.config in the app process — the lookup
    is lazy via sys.modules, so there is no import cycle), and
    only falls back to this module's own PROJECT_ROOT when no
    config module is loaded yet (the import-time load, when the
    config module is still mid-import and has no PROJECT_ROOT
    attribute). In production both agree, so the behaviour is
    unchanged; in tests, patching core.config.PROJECT_ROOT
    steers every file function, as before the split."""
    import sys

    for _name in ("core.config", "voice_assistant.core.config"):
        _mod = sys.modules.get(_name)
        if _mod is not None:
            _root = getattr(_mod, "PROJECT_ROOT", None)
            if _root is not None:
                return Path(_root)
    return PROJECT_ROOT

# The exact set of .env keys whose values are SECRETS (v5.47,
# programme item 14): these — and only these — are stored in .env
# as core/secrets_store envelopes instead of plaintext (see
# load_env_file's migration and _write_env's protection below).
# C1: derived from the spec (SECRET_FIELDS — the ConfigSpec
# fields marked secret=True — mapped through
# ENV_KEY_FOR_FIELD), never hand-listed again: the hand list
# drifted once already (GEMINI_OAUTH_CLIENT_SECRET was secret in
# the spec but missing here, so it landed in .env as plaintext)
# and again (RUSTIC_PASSWORD was secret in the spec but missing
# here). A key that merely SOUNDS secret but is an identifier
# (GOOGLE_CLIENT_ID — a public client identifier, not a
# credential) is not secret=True in the spec, so it stays
# plaintext on purpose.
SECRET_ENV_KEYS = frozenset({
    ENV_KEY_FOR_FIELD[field]
    for field in SECRET_FIELDS
    if field in ENV_KEY_FOR_FIELD
})

# Wave 2 Track A (Phase 11, §5): the marker the keyring migration
# writes into .env in place of a moved key — it says where the key
# went, it is NOT a key, and it must never be treated as one.
# A deleted line looks like data loss; the marker names the new
# home. Single-line, no whitespace, never envelope-shaped.
KEYRING_MIGRATED_MARKER = "MOVED-TO-OS-VAULT"


def is_keyring_migrated_marker(value) -> bool:
    """True when a stored .env value is the moved-to-vault marker
    (not a key — the resolver and the migration both skip it)."""
    return isinstance(value, str) and value.strip() == KEYRING_MIGRATED_MARKER

# Secret keys still found in PLAINTEXT in .env at load time,
# queued by load_env_file() for migration (rewritten protected).
# The rewrite itself goes through _write_env(), which is defined
# further down this module, so the flush happens either at the end
# of a post-import load_env_file() call or from the hook at the
# bottom of core/config.py once the singleton exists.
_PENDING_SECRET_MIGRATION: dict[str, str] = {}
_ENV_LOCK = threading.RLock()

# Unknown .env keys recorded by the last load_env_file() call
# (GAPS-21, C-V8): [{kind, env_key, reason}]. Only the key is
# ever recorded, never the value.
_ENV_FILE_DIAGNOSTICS: list[dict[str, str]] = []

# Every key VYUK knows in a .env file: the spec's env keys, the
# legacy aliases, the version stamp, and the keys that are
# documented but not spec-owned — VYUK_SAFE_MODE (read by
# core/safemode.py, not a setting), NOVA_START_MINIMIZED (set by
# main.py from --minimized), and CHANNELS / CHUNK_SIZE (documented
# in .env.example; the voice path holds them as plain constants,
# so they are known-but-unread, not unknown).
KNOWN_ENV_KEYS = (
    frozenset(FIELD_FOR_ENV_KEY)
    | frozenset(ENV_ALIAS)
    | {CONFIG_VERSION_KEY, "VYUK_SAFE_MODE", "NOVA_START_MINIMIZED",
       "CHANNELS", "CHUNK_SIZE", "HOME_ASSISTANT_HOST",
       "HOME_ASSISTANT_ALLOWLIST"}
)


def env_file_diagnostics() -> list[dict[str, str]]:
    """The unknown-key diagnostics recorded by the last
    load_env_file() call — [{kind, env_key, reason}]. Empty means
    every key in the file is one VYUK knows."""
    return [dict(d) for d in _ENV_FILE_DIAGNOSTICS]


def _secrets_module():
    """core.secrets_store, imported lazily — or None when it
    cannot be imported (this module is occasionally executed
    standalone, outside the package, by updater tests; .env
    handling must degrade to the pre-v5.47 plaintext behaviour
    there rather than fail to import at all)."""
    try:
        from . import secrets_store

        return secrets_store
    except Exception:  # noqa: BLE001 — standalone / broken package
        try:
            import importlib

            return importlib.import_module(
                "voice_assistant.core.secrets_store")
        except Exception:  # noqa: BLE001
            return None


def _protect_env_value(key: str, value: str) -> str:
    """The .env-file representation of a value being written for
    `key` (v5.47, programme item 14): secret keys are stored as a
    secrets_store envelope; everything else — and every value
    when no secrets backend can even be imported — is stored
    exactly as given. An already-enveloped value passes through
    untouched (re-saving a loaded value must not double-wrap)."""
    if key not in SECRET_ENV_KEYS or not value:
        return value
    if is_keyring_migrated_marker(value):
        # The moved-to-vault marker is not a secret: it is stored
        # verbatim, never envelope-protected (an enveloped marker
        # would hide the fact that the key moved).
        return value
    store = _secrets_module()
    if store is None or store.looks_protected(value):
        return value
    # S3: the envelope is keyed to the .env key, so re-saving
    # the same secret overwrites its keyring entry instead of
    # minting a new one per save.
    return store.protect_text(value, key_id=f"env:{key}")


def _unprotect_env_value(key: str, value: str) -> str | None:
    """The usable value for a secret key read from .env (v5.47,
    programme item 14): a plaintext value passes through; an
    enveloped value is unprotected; an enveloped value that can
    no longer be unprotected (machine key lost/changed) returns
    None — the caller then treats the key as unset rather than
    handing the ciphertext to an API as if it were the key."""
    if key not in SECRET_ENV_KEYS:
        return value
    store = _secrets_module()
    if store is None or not store.looks_protected(value):
        return value
    try:
        return store.unprotect_text(value)
    except Exception:  # noqa: BLE001 — undecryptable = unset
        return None


def _strip_one_quote_pair(val: str) -> str:
    """Strips at most ONE matched surrounding quote pair (C5):
    '"abc"' -> abc, "'abc'" -> abc, but '""abc""' -> '"abc"' —
    the old .strip('"').strip("'") stripped ALL leading/trailing
    quote characters, so a value that legitimately starts or
    ends with a quote lost it, and '""x""' lost two pairs. A
    lone leading quote with no matching trailing one is left
    alone (malformed .env — preserve the data, don't eat it)."""
    val = val.strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
        return val[1:-1]
    return val


def _chmod_0600(path) -> None:
    """Best-effort chmod 0600 (C2): a file holding secret
    envelopes must not be world-readable where the platform
    supports it. Also tightens the Windows ACL (S4) — the
    helper is a no-op off Windows and never raises."""
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass  # best-effort tightening; never a failure mode
    store = _secrets_module()
    if store is not None:
        try:
            store.tighten_windows_file_acl(path)
        except Exception:  # noqa: BLE001 — best-effort only
            pass


def _decode_env_bytes(raw: bytes) -> str:
    if raw.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
        return raw.decode("utf-32", errors="replace")
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", errors="replace")
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig", errors="replace")
    sample = raw[:4096]
    if len(sample) >= 4:
        even_nuls = sample[0::2].count(0)
        odd_nuls = sample[1::2].count(0)
        pairs = max(1, len(sample) // 2)
        if odd_nuls > pairs // 2 and even_nuls == 0:
            return raw.decode("utf-16-le", errors="replace")
        if even_nuls > pairs // 2 and odd_nuls == 0:
            return raw.decode("utf-16-be", errors="replace")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")


def _read_env_text(env_path) -> str:
    return _decode_env_bytes(env_path.read_bytes())


def _salvage_ascii_env_lines(raw: bytes, primary: str) -> list[str]:
    """KEY=value lines hiding in the ASCII reading of a BOM'd
    UTF-16/32 file whose tail was appended as plain ASCII (a
    corrupt/mixed file). The primary decode turns that tail into
    CJK garbage and the settings in it vanish; before the UTF-16
    decode existed they were salvaged, and a corrupt file must
    not lose readable settings. Only keys the primary reading
    does not already carry are salvaged, so first-wins and the
    genuine UTF-16 values always win. Value readers only:
    writers keep the primary reading so a rewrite never
    resurrects garbage lines."""
    if not raw.startswith((b"\xff\xfe", b"\xfe\xff",
                            b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
        return []
    seen = set()
    for line in primary.splitlines():
        stripped = line.strip()
        if "=" in stripped and not stripped.startswith("#"):
            seen.add(stripped.split("=", 1)[0].strip())
    extra = []
    for line in raw.decode("utf-8", errors="replace").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key = stripped.split("=", 1)[0].strip()
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key) and key not in seen:
            seen.add(key)
            extra.append(stripped)
    return extra


def _read_env_value_lines(env_path) -> list[str]:
    raw = env_path.read_bytes()
    primary = _decode_env_bytes(raw)
    return primary.splitlines() + _salvage_ascii_env_lines(raw, primary)


def _read_env_lines(env_path) -> list[str]:
    return _read_env_text(env_path).splitlines(keepends=True)


# Simple .env loader to avoid strict dependency issues if python-dotenv is not installed
def load_env_file():
    env_path = _project_root() / ".env"
    _ENV_FILE_DIAGNOSTICS.clear()
    if not env_path.exists():
        return
    try:
        lines = _read_env_value_lines(env_path)
    except OSError as exc:
        _ENV_FILE_DIAGNOSTICS.append({
            "kind": "unreadable", "env_key": "",
            "reason": f".env could not be read: {exc}"})
        return
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" in line:
            key, val = line.split("=", 1)
            key = key.strip()
            val = _strip_one_quote_pair(val)
            if not key:
                continue
            # GAPS-21 (C-V8): an unknown key is recorded,
            # never silently accepted and never refused — the
            # record names the key only, never the value.
            if key not in KNOWN_ENV_KEYS:
                _ENV_FILE_DIAGNOSTICS.append({
                    "kind": "unknown-key", "env_key": key,
                    "reason": f"{key!r} is not a VYUK setting"})
            # v5.47 (programme item 14): a secret key's stored
            # value is an envelope — the app must see the
            # PLAINTEXT in os.environ, never the envelope. A
            # secret still stored in plaintext is queued for
            # migration (the file is rewritten protected by
            # _flush_secret_migration) while its value loads
            # exactly as before.
            # Wave 2 Track A (Phase 11, §5): the moved-to-vault
            # marker is NOT a key — it is never queued for
            # migration and it exports as empty (the key lives
            # in the vault now; the resolver reads it there).
            if key in SECRET_ENV_KEYS and val:
                if is_keyring_migrated_marker(val):
                    val = ""
                else:
                    store = _secrets_module()
                    if store is not None and store.looks_protected(val):
                        unprotected = _unprotect_env_value(key, val)
                        if unprotected is None:
                            continue  # undecryptable: treat as unset
                        val = unprotected
                    elif store is not None:
                        _PENDING_SECRET_MIGRATION.setdefault(key, val)
            if key not in os.environ:
                os.environ[key] = val
    # When this module is fully loaded (any post-import call),
    # _flush_secret_migration exists and the migration lands now;
    # during the initial import it is deferred to the hook at the
    # bottom of core/config.py once _write_env exists there.
    flush = globals().get("_flush_secret_migration")
    if callable(flush):
        flush()


# GAPS-10: the keys that were in the real process environment
# BEFORE the .env file is read. A real env override wins over the
# file and is never migrated; the versioned migration runner
# (core/config.py) needs this set to tell the two apart. Captured
# here, before load_env_file() merges the file into os.environ.
_PROCESS_ENV_KEYS = frozenset(os.environ)

load_env_file()


def _validate_env_pair(key: str, value: str) -> None:
    """v5.47 (programme item 16): .env is a single-line format —
    a CR or LF in a key or value would let one saved setting
    inject whole new settings lines into the file (a pasted key
    carrying "\\nINJECTED=1" is the shape of the attack, an
    accidental multi-line paste is the shape of the accident).
    Reject loudly instead of silently stripping: a mangled key
    that quietly stops working is worse than an error the user
    can see and fix."""
    if not isinstance(key, str) or not re.fullmatch(
            r"[A-Za-z_][A-Za-z0-9_]*", key or ""):
        raise ValueError(
            f"key {key!r} is not a valid .env setting name")
    if not isinstance(value, str):
        raise ValueError(
            f"value for {key!r} is not text; .env values must "
            "be single-line text")
    for label, text in (("key", key), ("value", value)):
        if "\n" in text or "\r" in text:
            raise ValueError(
                f"{label} {key!r} contains a newline; "
                ".env values must be single-line")
    if value != value.strip() or (
            len(value) >= 2 and value[0] == value[-1]
            and value[0] in "\"'"):
        raise ValueError(
            f"value for {key!r} would not read back as written "
            "(leading/trailing space or surrounding quotes are "
            "stripped on load); save the plain value instead")


def _replace_with_lock_retry(source, target) -> None:
    for delay in (0.05, 0.1, 0.2, 0.4, 0.8):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            time.sleep(delay)
    os.replace(source, target)


def _write_env_impl(updates: dict[str, str]):
    """Applies `updates` to .env ATOMICALLY (v5.22, brain audit 2 #6).

    The old pattern truncated .env and wrote it back in place: a
    crash, kill or power cut mid-write — a laptop lid closed on the
    spot is the realistic one, and connect-time code saves settings
    too — could leave a torn or empty .env and lose EVERY saved key
    and preference with it. Now the new content is built in memory
    (existing lines keep their place and their exact text; a line
    whose key is being updated is replaced by the new value, and
    later duplicates of an updated key collapse away; keys not yet
    present append at the end), written to .env.tmp in the SAME
    directory, flushed + fsynced best-effort, then os.replace()d
    over .env. A same-directory rename is atomic, so any reader sees
    the whole old file or the whole new one — never half of either.

    v5.47: two contract additions. (Programme item 16) every key
    and value is validated single-line FIRST — a newline raises
    ValueError before the file is touched. (Programme item 14)
    values for SECRET_ENV_KEYS are stored as secrets_store
    envelopes; the `updates` the caller passes (and os.environ)
    always carry the plaintext, only the file representation is
    protected. Validation runs on the caller's plaintext, before
    protection, so the envelope can never smuggle a newline past
    the check (base64 contains none anyway).
    """
    for _k, _v in updates.items():
        _validate_env_pair(_k, _v)
    updates = {k: _protect_env_value(k, v) for k, v in updates.items()}
    env_path = _project_root() / ".env"
    lines: list[str] = []
    if env_path.exists():
        lines = _read_env_lines(env_path)

    new_lines: list[str] = []
    seen: set[str] = set()
    for line in lines:
        stripped = line.strip()
        matched = None
        for key in updates:
            # C4: the key may have whitespace before the '=' —
            # "KEY = value" is a valid .env line, and the old
            # startswith(f"{key}=") missed it, so the update
            # appended a duplicate instead of replacing. The
            # regex also anchors on the '=', so a longer key
            # sharing this prefix (KEY2) can never match KEY.
            if re.match(rf"{re.escape(key)}\s*=", stripped):
                matched = key
                break
        if matched is None:
            new_lines.append(line)
        elif matched not in seen:
            new_lines.append(f"{matched}={updates[matched]}\n")
            seen.add(matched)
        # else: a duplicate of an updated key — it collapses away.
    for key, value in updates.items():
        if key not in seen:
            new_lines.append(f"{key}={value}\n")

    tmp_path = env_path.with_name(env_path.name + ".tmp")
    # C3: a stale .env.tmp from a crashed earlier write must not
    # survive — unlink it first (also so the O_EXCL create below
    # can't pick up a leftover's looser mode).
    try:
        tmp_path.unlink(missing_ok=True)
    except OSError:
        pass  # best-effort; os.open(O_EXCL) below will complain
    # C2: the temp file is created mode 0600 BEFORE any bytes
    # are written (the old code wrote with default permissions
    # and never chmodded at all); the final .env is chmodded
    # 0600 after the replace, best-effort on both.
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.close(fd)
        with open(tmp_path, "w", encoding="utf-8") as f:
            f.writelines(new_lines)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass  # fsync is a durability nicety, never a failure mode
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    _replace_with_lock_retry(tmp_path, env_path)
    _chmod_0600(env_path)


def _remove_env_keys_impl(keys) -> list[str]:
    """Removes `keys` from .env ATOMICALLY (Phase 18 §4d, D-DEL-1).

    The same tmp + fsync + os.replace discipline as _write_env:
    lines whose key is in `keys` are dropped, every other line
    keeps its exact text, and a crash mid-write leaves the whole
    old file or the whole new one — never half of either. Returns
    the keys actually removed (a key with no line is simply not
    in the list). This is the second half of a verified delete:
    the caller first overwrites the line with a tombstone via
    _write_env, so the secret bytes are gone even if this removal
    fails — a failed removal then leaves a tombstone line, never
    the secret.
    """
    wanted = {str(k) for k in keys}
    env_path = _project_root() / ".env"
    lines: list[str] = []
    if env_path.exists():
        lines = _read_env_lines(env_path)
    removed: list[str] = []
    new_lines: list[str] = []
    for line in lines:
        stripped = line.strip()
        matched = None
        for key in wanted:
            if re.match(rf"{re.escape(key)}\s*=", stripped):
                matched = key
                break
        if matched is None:
            new_lines.append(line)
        elif matched not in removed:
            removed.append(matched)
        # else: a duplicate of a removed key — it collapses away.
    tmp_path = env_path.with_name(env_path.name + ".tmp")
    try:
        tmp_path.unlink(missing_ok=True)
    except OSError:
        pass
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.close(fd)
        with open(tmp_path, "w", encoding="utf-8") as f:
            f.writelines(new_lines)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    _replace_with_lock_retry(tmp_path, env_path)
    _chmod_0600(env_path)
    return removed


def _flush_secret_migration() -> None:
    """Rewrites any .env secret keys load_env_file() found still
    in plaintext, protected (v5.47, programme item 14). Goes
    through _write_env, so the rewrite is atomic and every other
    line keeps its exact text. Never raises: a failed migration
    leaves the file exactly as it was (plaintext, working) and
    the migration is simply retried on the next load."""
    if not _PENDING_SECRET_MIGRATION:
        return
    pending = dict(_PENDING_SECRET_MIGRATION)
    _PENDING_SECRET_MIGRATION.clear()
    try:
        _write_env(pending)
    except Exception:  # noqa: BLE001 — migration is best-effort
        _PENDING_SECRET_MIGRATION.update(pending)


def _stored_env_file_value(key: str) -> str | None:
    """The value stored for `key` in the .env file itself — None
    when the file or the key is absent. (os.environ cannot answer
    this: load_env_file merges file values into it, mixing stored
    values with real process-environment overrides.)"""
    env_path = _project_root() / ".env"
    try:
        lines = _read_env_value_lines(env_path)
    except OSError:
        return None
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, val = line.split("=", 1)
        if k.strip() == key:
            return _strip_one_quote_pair(val)
    return None


def _read_env_file_dict() -> dict[str, str]:
    """The .env file as a plain dict (same parsing as
    _stored_env_file_value, all keys). Empty when the file is
    absent."""
    env_path = _project_root() / ".env"
    try:
        lines = _read_env_value_lines(env_path)
    except OSError:
        return {}
    out: dict[str, str] = {}
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, val = line.split("=", 1)
        k = k.strip()
        if k and k not in out:
            out[k] = _strip_one_quote_pair(val)
    return out


def _write_env(updates: dict[str, str]):
    with _ENV_LOCK:
        return _write_env_impl(updates)


def _remove_env_keys(keys) -> list[str]:
    with _ENV_LOCK:
        return _remove_env_keys_impl(keys)
