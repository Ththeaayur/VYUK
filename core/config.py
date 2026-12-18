"""
Configuration manager for Voice AI Assistant.
Loads environment variables and user settings.

Structure (GAPS-21, flaw C-V6): this module is the composition
seam — AppConfig, the singleton, the save entry points and the
migration runner. The schema lives in core/config_spec.py
(GAPS-10) and the .env persistence half — load_env_file,
_write_env, the secret-envelope protection, the stored-value
readers, the secret-migration flush — lives in
core/config_env.py. The moved names are re-exported here, so
every existing `from core.config import ...` keeps working.

Import-time side effects are the deliberate contract, not an
accident: importing this module loads .env (via config_env),
runs the versioned migration, and builds the singleton, so
`from core.config import config` works anywhere with the
migrated values. 100+ import sites rely on that; removing the
load would not remove the need, only move it to every caller.
"""

import json
import os
import shutil
import sys
import tempfile
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

from core.config_env import (  # noqa: F401 — re-exported for compat
    KEYRING_MIGRATED_MARKER,
    _PENDING_SECRET_MIGRATION,
    _PROCESS_ENV_KEYS,
    _flush_secret_migration,
    _protect_env_value,
    _read_env_file_dict,
    _remove_env_keys,
    _stored_env_file_value,
    _unprotect_env_value,
    _validate_env_pair,
    _write_env,
    env_file_diagnostics,
    is_keyring_migrated_marker,
    load_env_file,
)
from core.config_spec import (
    CONFIG_VERSION,
    CONFIG_VERSION_KEY,
    ConfigSpec,
    _env_bool_value,
    _env_float_value,
    _env_int_value,
    build_spec,
    env,
    ENV_ALIAS,
    FIELD_FOR_ENV_KEY,
    migrate_stored,
)

# Base paths
PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _frozen_app_data_dir() -> Path | None:
    """Platform app-data dir for FROZEN builds only, else None.

    Mac Phase 1: a frozen app must never write into its own bundle
    (on macOS the .app is read-only for a normal user and writing
    into it would invalidate the signature; on Windows the install
    dir is likewise not user-writable). Non-frozen (source / dev /
    test) runs return None, so DATA_DIR stays PROJECT_ROOT/data
    and existing behaviour and tests are unchanged.
    """
    if not getattr(sys, "frozen", False):
        return None
    if sys.platform.startswith("win"):
        local_app_data = os.environ.get("LOCALAPPDATA")
        if local_app_data:
            return Path(local_app_data) / "VYUK" / "data"
        return Path.home() / "AppData" / "Local" / "VYUK" / "data"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "VYUK" / "data"
    return Path.home() / ".local" / "share" / "VYUK" / "data"


def _legacy_data_candidates() -> list[Path]:
    """Tree-relative data/ dirs a frozen build may migrate FROM.

    First the dir next to the frozen executable (the pre-Phase-1
    frozen layout), then the source-tree location. Order matters:
    the exe-adjacent dir is the one a shipped user would have.
    """
    candidates: list[Path] = []
    if getattr(sys, "frozen", False):
        candidates.append(Path(sys.executable).resolve().parent / "data")
    candidates.append(PROJECT_ROOT / "data")
    return candidates


_DATA_MIGRATION_MARKER = ".vyuk-data-migration.json"


def _is_prefix_copy(partial: Path, source: Path) -> bool:
    try:
        partial_size = partial.stat().st_size
        if partial_size >= source.stat().st_size:
            return False
        with open(partial, "rb") as have, open(source, "rb") as want:
            while True:
                chunk = have.read(65536)
                if not chunk:
                    return True
                if want.read(len(chunk)) != chunk:
                    return False
    except OSError:
        return False


def _copy_file_atomically(source: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=dest.name + ".", suffix=".vyuk-migrate",
        dir=str(dest.parent))
    os.close(fd)
    try:
        shutil.copy2(source, tmp_name)
        os.replace(tmp_name, dest)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _same_content(first: Path, second: Path) -> bool:
    try:
        with open(first, "rb") as have, open(second, "rb") as want:
            while True:
                chunk = have.read(65536)
                if want.read(len(chunk)) != chunk:
                    return False
                if not chunk:
                    return True
    except OSError:
        return False


def copy_missing_file(source: Path, dest: Path) -> str:
    if dest.is_symlink() or (dest.exists() and not dest.is_file()):
        return "differing"
    if dest.is_file():
        try:
            dest_stat = dest.stat()
            source_stat = source.stat()
        except OSError:
            return "differing"
        if dest_stat.st_size == source_stat.st_size:
            if dest_stat.st_mtime_ns == source_stat.st_mtime_ns:
                return "present"
            return "present" if _same_content(dest, source) else "differing"
        if not _is_prefix_copy(dest, source):
            return "differing"
    _copy_file_atomically(source, dest)
    return "copied"


def copy_missing_tree(source: Path, target: Path) -> dict:
    result = {"copied": 0, "present": 0, "differing": 0,
              "differing_paths": []}
    for path in sorted(source.rglob("*")):
        if path.is_symlink():
            continue
        dest = target / path.relative_to(source)
        if path.is_dir():
            dest.mkdir(parents=True, exist_ok=True)
        elif path.is_file():
            outcome = copy_missing_file(path, dest)
            result[outcome] += 1
            if outcome == "differing":
                result["differing_paths"].append(
                    path.relative_to(source).as_posix())
    return result


def _migration_marker(target: Path) -> dict:
    try:
        data = json.loads(
            (target / _DATA_MIGRATION_MARKER).read_text(
                encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _migration_sources_done(target: Path) -> list[str]:
    sources = _migration_marker(target).get("sources")
    if not isinstance(sources, list):
        return []
    return [str(item) for item in sources if isinstance(item, str)]


def _migration_differing(target: Path, source: Path) -> list[str]:
    differing = _migration_marker(target).get("differing")
    if not isinstance(differing, dict):
        return []
    paths = differing.get(str(source.resolve()))
    if not isinstance(paths, list):
        return []
    return [str(item) for item in paths if isinstance(item, str)]


def _record_migration_source(target: Path, source: Path,
                             differing_paths=()) -> None:
    marker_data = _migration_marker(target)
    sources = _migration_sources_done(target)
    key = str(source.resolve())
    if key not in sources:
        sources.append(key)
    differing = marker_data.get("differing")
    if not isinstance(differing, dict):
        differing = {}
    if differing_paths:
        differing[key] = list(differing_paths)
    else:
        differing.pop(key, None)
    marker = target / _DATA_MIGRATION_MARKER
    fd, tmp_name = tempfile.mkstemp(
        prefix=marker.name + ".", dir=str(target))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"sources": sources, "differing": differing},
                      handle)
        os.replace(tmp_name, marker)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _migrate_data_dir(target: Path, source: Path) -> bool:
    """Copy a legacy tree-relative data/ into the frozen target.

    Missing files merge in even when the target already holds
    data, so a copy interrupted part-way resumes on the next
    launch instead of stranding the rest of the legacy tree.
    An existing target file is never overwritten unless it is
    byte-for-byte a truncated prefix of the source file, which
    is the shape an interrupted copy leaves. Completion is
    recorded per source in the target, so files the user later
    deletes from the target are not resurrected from the legacy
    tree on every launch. Files that differ from an existing
    target file are recorded by name in the marker and retried
    on later launches (only those paths), so deleting the
    target copy lets the legacy file land instead of stranding
    it forever behind a done marker. Copies, never moves.
    Returns True when this source is fully migrated. Raises
    RuntimeError when the target cannot be created or written.
    """
    if not source.is_dir() or source.is_symlink():
        return False
    try:
        if source.resolve() == target.resolve():
            return False
    except OSError:
        return False
    files = [p for p in source.rglob("*")
             if p.is_file() and not p.is_symlink()]
    if not files:
        return False
    if str(source.resolve()) in _migration_sources_done(target):
        differing = _migration_differing(target, source)
        if not differing:
            return True
        still = []
        try:
            for rel in differing:
                legacy = source / rel
                if not legacy.is_file() or legacy.is_symlink():
                    continue
                if copy_missing_file(legacy, target / rel) == "differing":
                    still.append(rel)
            _record_migration_source(target, source, still)
        except OSError as exc:
            raise RuntimeError(
                _migration_failure_line(target, exc)) from exc
        return True
    try:
        target.mkdir(parents=True, exist_ok=True)
        result = copy_missing_tree(source, target)
        _record_migration_source(
            target, source, result.get("differing_paths", ()))
    except OSError as exc:
        raise RuntimeError(
            _migration_failure_line(target, exc)) from exc
    return True


def _migration_failure_line(target, exc) -> str:
    try:
        from core.plain_errors import plain_error_text

        detail = plain_error_text(exc)
    except Exception:
        detail = "The copy could not be finished."
    return ("VYUK cannot migrate its data directory to "
            f"{target}. {detail}")


def adopt_legacy_file(target: Path, legacy: Path) -> Path:
    try:
        if legacy.resolve() == target.resolve():
            return target
        if not legacy.is_file() or legacy.is_symlink():
            return target
        if target.is_file() and (
                legacy.stat().st_mtime_ns
                <= target.stat().st_mtime_ns):
            return target
        if target.is_file() and (
                legacy.stat().st_size == target.stat().st_size
                and legacy.read_bytes() == target.read_bytes()):
            return target
        _copy_file_atomically(legacy, target)
    except OSError:
        pass
    return target


def merge_legacy_lines(target: Path, legacy: Path) -> Path:
    try:
        if legacy.resolve() == target.resolve():
            return target
        if not legacy.is_file() or legacy.is_symlink():
            return target
        if target.is_file() and (
                legacy.stat().st_mtime_ns
                <= target.stat().st_mtime_ns):
            return target
        legacy_lines = legacy.read_text(
            encoding="utf-8", errors="replace").splitlines()
        target_lines = []
        if target.is_file():
            target_lines = target.read_text(
                encoding="utf-8", errors="replace").splitlines()
        seen = set(target_lines)
        merged = list(target_lines)
        for line in legacy_lines:
            if line and line not in seen:
                merged.append(line)
                seen.add(line)
        if merged == target_lines and target.is_file():
            return target
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=target.name + ".", dir=str(target.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                for line in merged:
                    handle.write(line + "\n")
            os.replace(tmp_name, target)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
    except OSError:
        pass
    return target


def _ensure_writable(target: Path) -> None:
    """Fail loudly when the frozen data dir cannot be written.

    mkdir(exist_ok=True) succeeds on an existing read-only dir,
    so probe with a real create+unlink. Never fall back to the
    bundle or /tmp.
    """
    try:
        fd, probe_name = tempfile.mkstemp(
            prefix=".vyuk_write_probe.", dir=str(target))
        try:
            os.write(fd, b"ok")
        finally:
            os.close(fd)
        try:
            Path(probe_name).unlink()
        except OSError:
            pass
    except OSError as exc:
        raise RuntimeError(
            f"VYUK cannot write its data directory {target}: {exc}"
        ) from exc


def _resolve_data_dir() -> Path:
    """DATA_DIR for this run: platform app-data when frozen, else
    the source tree's data/ (unchanged behaviour for dev/test)."""
    frozen_target = _frozen_app_data_dir()
    if frozen_target is None:
        return PROJECT_ROOT / "data"
    for source in _legacy_data_candidates():
        if _migrate_data_dir(frozen_target, source):
            break
    try:
        frozen_target.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise RuntimeError(
            f"VYUK cannot create its data directory {frozen_target}: {exc}"
        ) from exc
    _ensure_writable(frozen_target)
    return frozen_target


DATA_DIR = _resolve_data_dir()
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "assistant.db"


def _env_float(key: str, default: float) -> float:
    """Reads a float setting from the environment, falling back to
    `default` when the variable is unset or unparseable — a typo in
    .env must never take the assistant down at import time.
    (GAPS-10: the coercion lives in core/config_spec.py now; this
    is a thin wrapper keeping the (key, default) signature.)"""
    return _env_float_value(os.getenv(key, ""), default)


def _env_int(key: str, default: int) -> int:
    """_env_float's integer sibling — same defensive contract.
    (GAPS-10: thin wrapper over core/config_spec.)"""
    return _env_int_value(os.getenv(key, ""), default)


def _env_bool(key: str, default: bool) -> bool:
    """Reads a boolean setting from the environment: 1/true/yes/on
    (any case) is True, 0/false/no/off is False, and anything else —
    unset or a typo — falls back to `default`, so a garbled .env
    line can never flip a feature by accident.
    (GAPS-10: thin wrapper over core/config_spec.)"""
    return _env_bool_value(os.getenv(key, ""), default)


# NOTE (GAPS-10): _provenance_lock_default lived here; its logic is
# _provenance_lock_value in core/config_spec.py now (the
# SESSION_PROVENANCE_LOCK / SPEAKER_LOCK alias resolution, applied
# by build_spec).


class AppConfig(ConfigSpec):
    """The app's configuration, backed by the versioned spec
    (core/config_spec.py, GAPS-10). The fields and their defaults
    live in ConfigSpec; this class is the compatibility layer: it
    keeps the AppConfig name, the env-reading construction
    (``AppConfig()`` reads the environment, as the old
    ``default_factory`` fields did), and the behaviour methods
    (speaker_lock alias, save_api_key, selected_provider*). The
    browser attach / debug fields (GAPS-3, Chrome 136 — from
    Chrome 136 the debug port is ignored on the default profile)
    are among those that live in ConfigSpec now."""

    def __init__(self, **overrides: Any) -> None:
        built = build_spec()
        for f in fields(built):
            setattr(self, f.name, getattr(built, f.name))
        known = {f.name for f in fields(built)}
        for key, value in overrides.items():
            if key not in known:
                raise TypeError(f"AppConfig has no field {key!r}")
            setattr(self, key, value)

    # v5.48 (programme item 24): deprecated read/write alias for
    # the field above. gui/main_window.py's Settings toggle still
    # reads and assigns config.speaker_lock this wave (its move to
    # the new name is the GUI builder's item); the alias keeps that
    # working against the renamed field. Remove once nothing reads
    # the old name.
    @property
    def speaker_lock(self) -> bool:
        """Deprecated alias of session_provenance_lock (v5.48,
        programme item 24)."""
        return self.session_provenance_lock

    @speaker_lock.setter
    def speaker_lock(self, value: bool) -> None:
        self.session_provenance_lock = bool(value)

    def save_api_key(self, key: str):
        if not isinstance(key, str) or not key.strip():
            raise ValueError("key is blank")
        key = key.strip()
        if any(c.isspace() for c in key):
            raise ValueError(
                "key contains a space — that looks like a paste "
                "with extra text; paste only the key itself")
        if len(key) > 4096:
            raise ValueError(
                "key is far too long to be an API key")
        # v5.47 (programme item 16): the write goes FIRST — a value
        # _write_env rejects (a newline) must never land in
        # os.environ or on this object on its way to failing.
        _write_env({"GEMINI_API_KEY": key})
        self.api_key = key
        os.environ["GEMINI_API_KEY"] = key

    # Phase 18 §4d (D-DEL-1/2): the verified delete for API keys.
    # provider -> (env key, config field, plain-words name).
    # Wave 3c (W-19): the BYOK providers join Gemini/Groq — a
    # voice "Delete my OpenAI key" must delete the OpenAI key,
    # not refuse as unknown. The table is the only place the
    # provider set lives: the env keys and config fields are the
    # provider table's (core/provider_identity.TEXT_PROVIDER_TABLE).
    _API_KEY_PROVIDERS = {
        "gemini": ("GEMINI_API_KEY", "api_key", "Gemini"),
        "groq": ("GROQ_API_KEY", "groq_api_key", "Groq"),
        "openai": ("OPENAI_API_KEY", "openai_api_key", "OpenAI"),
        "claude": ("CLAUDE_API_KEY", "claude_api_key",
                   "Anthropic Claude"),
        "xai": ("XAI_API_KEY", "xai_api_key", "xAI Grok"),
        "mistral": ("MISTRAL_API_KEY", "mistral_api_key", "Mistral"),
        "deepseek": ("DEEPSEEK_API_KEY", "deepseek_api_key",
                     "DeepSeek"),
    }

    def delete_api_key(self, provider: str = "gemini") -> str:
        """Deletes one provider's API key, verified (Phase 18 §4d,
        D-DEL-1 — the same five steps, in the same order, as the
        verified token disconnect):

        (1) revoke at the provider — API keys have NO revoke
        endpoint, so there is nothing to call; the sentence says
        so, and names the provider's dashboard as the place to
        kill the key everywhere. (2) delete from the keyring
        (service VYUK, username "byok:<provider>" — the §4c
        D-KEY-1 naming; a missing entry is already gone, not a
        failure). (3) overwrite the old storage — the .env line
        is replaced with a tombstone value, then the line is
        removed (both atomic rewrites); a failed removal leaves
        the tombstone, never the secret. (4) drop in-memory
        copies — the config field, the os.environ entry, and the
        running singleton's field. (5) verify by scanning — the
        keyring entry's absence + the .env line's absence + the
        config field + the self-scan over the logs.

        The result is a sentence, not a return code (D-DEL-2):
        "Deleted — no trace of the Gemini key found in the
        keyring, settings, or logs." A step that fails names the
        step and what remains. An unknown provider is a plain
        refusal — no key is stored for it, so there is nothing
        to delete and nothing is touched.
        """
        wanted = str(provider or "").strip().lower()
        spec = self._API_KEY_PROVIDERS.get(wanted)
        if spec is None:
            return (f"No key stored for {wanted or provider!r} — "
                    "nothing was deleted.")
        env_key, field, label = spec
        # (1) revoke: API keys have no revoke endpoint. The local
        # wipe is what stops VYUK using the key.
        # (2) keyring delete (verified by the store's read-back).
        keyring_gone = True
        envelope_gone = True
        keyring_detail = None
        try:
            from .desktop import keyring_store as _ks

            res = _ks.delete_secret(BYOK_KEYRING_SERVICE, wanted)
            _ks.delete_secret("VYUK", f"byok:{wanted}")
            from . import secrets_store as _ss

            envelope_gone = _ss.delete_protected(
                key_id=f"env:{env_key}")
            if isinstance(res, dict) and res.get("ok"):
                keyring_gone = True
            elif isinstance(res, dict) and (
                    "no secret is stored" in str(res.get("reason", ""))
                    or res.get("reason") == "engine_unavailable"):
                # Already gone — or no usable engine, which means
                # nothing could ever have been stored through it
                # on this machine. Either way there is nothing to
                # delete, and the verification read below agrees.
                keyring_gone = True
            else:
                keyring_gone = False
                keyring_detail = (str(res.get("reason", ""))
                                  if isinstance(res, dict) else "")
        except Exception as e:  # noqa: BLE001 — a broken store
            keyring_gone = False
            envelope_gone = False
            keyring_detail = f"the keyring delete failed ({e})"
        if not envelope_gone:
            keyring_gone = False
            keyring_detail = "the protected settings copy remains"
        # (3) overwrite the .env line with a tombstone, then
        # remove the line. The tombstone goes first so the secret
        # bytes are gone even if the removal fails.
        env_removed = True
        try:
            _write_env({env_key: "DELETED"})
        except Exception:  # noqa: BLE001 — tombstone is best-effort
            pass
        try:
            removed = _remove_env_keys([env_key])
            env_removed = (env_key in removed
                           or _stored_env_file_value(env_key) is None)
        except Exception:  # noqa: BLE001 — removal failure is reported
            env_removed = False
        # (4) drop in-memory copies: this object's field, the
        # process environment, and the running singleton's field.
        try:
            setattr(self, field, "")
        except Exception:  # noqa: BLE001 — field clear is best-effort
            pass
        os.environ.pop(env_key, None)
        try:
            _sync_singleton(env_key)
        except Exception:  # noqa: BLE001 — sync never fails a delete
            pass
        # (5) verify: keyring absence + .env absence + field +
        # environment + the self-scan over the logs.
        try:
            from .desktop import keyring_store as _ks

            res = _ks.get_secret(BYOK_KEYRING_SERVICE, wanted)
            legacy = _ks.get_secret("VYUK", f"byok:{wanted}")
            keyring_absent = not (
                (isinstance(res, dict) and res.get("ok"))
                or (isinstance(legacy, dict) and legacy.get("ok")))
        except Exception:  # noqa: BLE001 — an unreadable store
            keyring_absent = False  # cannot verify: report it
        env_absent = _stored_env_file_value(env_key) is None
        field_empty = not str(getattr(self, field, "") or "").strip()
        environ_absent = env_key not in os.environ
        scan_hits = 0
        try:
            from . import audit as _audit

            scan_hits = len(
                _audit.scan_logs_for_secrets().get("hits", []))
        except Exception:  # noqa: BLE001 — the scan never breaks a delete
            scan_hits = 0
        if (keyring_gone and keyring_absent and env_absent and field_empty
                and environ_absent):
            sentence = (f"Deleted — no trace of the {label} key found "
                        "in the keyring, settings, or logs.")
        else:
            remaining = []
            if not keyring_absent:
                remaining.append("the keyring entry")
            if not env_absent:
                remaining.append("the settings line")
            if not field_empty:
                remaining.append("the in-memory setting")
            if not environ_absent:
                remaining.append("the process environment")
            if remaining:
                sentence = (f"The {label} key could not be fully "
                            "deleted — still present: "
                            f"{', '.join(remaining)}.")
            else:
                # The delete step failed but nothing verifies as
                # present — the removal itself could not be verified.
                sentence = (f"The {label} key could not be verified "
                            "as fully deleted.")
            if not keyring_gone and keyring_detail:
                sentence += f" ({keyring_detail})"
            if not env_removed:
                sentence += (" The settings line could not be "
                             "removed — it is still in .env.")
        sentence += (" The key can't be revoked here — delete it in "
                     f"the {label} dashboard if you want it dead "
                     "everywhere.")
        if scan_hits:
            sentence += (f" The log scan found {scan_hits} key-shaped "
                         "string(s) and masked them in place.")
        return sentence

    # -- Phase 0 (fourth audit C01): the credential belongs to the
    # SELECTED provider, not to a fixed field. The GUI connect
    # gate used to check config.api_key (Gemini) for every cloud
    # brain, so a valid Groq-only setup was refused before the
    # provider ever started. These methods are the single seam:
    # the gate, and any future preflight, must resolve through
    # them instead of naming a key field directly. The resolution
    # mirrors brain.py's dispatch (engine local → local; else
    # cloud_provider groq → groq, anything else → gemini) and
    # window_brain._brain_engine's normalization (anything not
    # 'local' is a cloud engine).
    def selected_provider(self) -> str:
        """'local' | 'gemini' | a text-provider id — the provider a
        connect would actually use for this config. Phase 11: any
        text-provider id is returned as-is (unknown values still
        normalize to gemini, as before)."""
        engine = str(getattr(self, "brain_engine", "gemini")
                     or "gemini").strip().lower()
        if engine == "local":
            return "local"
        provider = str(getattr(self, "cloud_provider", "gemini")
                       or "gemini").strip().lower()
        if provider == "gemini":
            return "gemini"
        from core.provider_identity import is_text_provider

        return provider if is_text_provider(provider) else "gemini"

    def selected_provider_key_field(self) -> str | None:
        """The config field holding the selected provider's key,
        or None when no key is required (local)."""
        provider = self.selected_provider()
        if provider == "gemini":
            return "api_key"
        if provider == "local":
            return None
        from core.provider_identity import text_provider_row

        row = text_provider_row(provider)
        return row["key_field"] if row is not None else None

    def selected_provider_key_present(self) -> bool:
        """True when the selected provider can start: local always
        (no key), a text provider when its key resolves (OS vault
        or envelope — the field alone is not the truth any more,
        a vault-only key must pass this gate), Gemini when the
        OAuth sign-in is live or its legacy key field is
        non-blank (A-03: the sign-in IS the credential). A
        whitespace-only key counts as absent. The sign-in check
        is a local token-file read, never a connect. The resolver
        covers the vault, the environment, and the singleton; the
        field on THIS object counts too (a config built with
        overrides, as the Phase 0 tests do, carries its key on
        itself, not on the singleton)."""
        provider = self.selected_provider()
        if provider == "local":
            return True
        if provider == "gemini":
            try:
                from core import gemini_oauth as _oauth

                if bool(_oauth.is_signed_in()):
                    return True
            except Exception:  # noqa: BLE001 — sign-in unreadable
                pass
            return bool(str(getattr(self, "api_key", "")
                            or "").strip())
        if provider_key_present(provider):
            return True
        field = self.selected_provider_key_field()
        if field is None:
            return True
        return bool(str(getattr(self, field, "") or "").strip())

    def missing_provider_key_message(self) -> str:
        """Plain-words missing-key notice naming the provider and
        its key. This is a KEY-ABSENCE refusal only — it must
        never be confused with other connect refusals (a worker
        already alive, a frozen brain falling back to local)."""
        provider = self.selected_provider()
        if provider == "local":
            return ""
        if provider == "gemini":
            return ("Gemini isn't signed in — sign in with Google in "
                    "Settings to use the Gemini cloud brain. Or switch "
                    "her brain to Local — no key, no account.")
        from core.provider_identity import text_provider_row

        row = text_provider_row(provider)
        display = row["display"] if row is not None else provider
        return (f"{display} key missing — add your {display} key in "
                f"Settings → Advanced, or switch back to Gemini or "
                f"on-PC. Your choice is unchanged.")


# Wave 2 Track A (Phase 11, BYOK) — the single key-resolution
# source. The pre-flight (core/brain/engine_health.py) and the
# cloud-text session (core/voice/cloud_text_helpers.py) BOTH read
# through this function, so they can never disagree about whether
# a key exists (plan §4e). Order, always:
#   1. the OS vault (keyring-first — core/desktop/keyring_store.py,
#      service "byok", username the provider id; the OS entry is
#      "VYUK-byok" / <provider> under that module's VYUK- namespace);
#   2. the envelope fallback: the provider's key field / env var as
#      loaded from .env (secrets_store envelope, unprotected into
#      os.environ at load) — the honestly-labelled fallback for a
#      machine with no usable vault (Phase 11 R-KEYSTORE, Phase 18
#      D-KEY-2). The UI + Doctor say which backend is active.
# A key is NEVER read from anywhere else. This function returns the
# key only to its caller (session start / pre-flight); callers must
# never log it, echo it, or put it in model context.
BYOK_KEYRING_SERVICE = "byok"


def resolve_provider_key(provider, _environ=None):
    """(key, source) for a text provider id.

    ``source`` is "keyring" (OS vault), "envelope" (the .env /
    environment fallback), or "missing". A whitespace-only value
    counts as missing. Unknown ids (gemini / local / typos) are
    "missing" — Gemini's credential is the OAuth sign-in, not a
    BYOK key. Never raises: an unreadable vault reads as missing
    from that backend, and the fallback is tried next.
    """
    from core.provider_identity import text_provider_row

    provider = str(provider or "").strip().lower()
    row = text_provider_row(provider)
    if row is None:
        return "", "missing"
    # 1. OS vault.
    try:
        from core.desktop.keyring_store import get_secret as _kr_get

        res = _kr_get(BYOK_KEYRING_SERVICE, provider)
        if isinstance(res, dict) and res.get("ok"):
            secret = str(res.get("secret") or "").strip()
            if secret:
                return secret, "keyring"
    except Exception:  # noqa: BLE001 — vault unreadable: try fallback
        pass
    # 2. Envelope fallback: the provider's env var (already
    # unprotected into os.environ at .env load) or the singleton's
    # field when one exists (a save in this process updates both).
    # The moved-to-vault marker is NOT a key: a value that is only
    # the marker reads as missing from this backend (the vault
    # above is where the key went).
    environ = os.environ if _environ is None else _environ
    value = str(environ.get(row["key_env"]) or "").strip()
    if not value:
        try:
            singleton = globals().get("config")
            if singleton is not None:
                value = str(getattr(singleton, row["key_field"], "")
                            or "").strip()
        except Exception:  # noqa: BLE001 — a missing field reads empty
            value = ""
    if value and not is_keyring_migrated_marker(value):
        return value, "envelope"
    return "", "missing"


def provider_key_present(provider) -> bool:
    """True when the provider has a usable stored key (either backend)."""
    key, _source = resolve_provider_key(provider)
    return bool(key)


def provider_can_serve(provider) -> bool:
    """True when the provider could start a session right now:
    local always (no key, nothing leaves the machine); gemini
    when the OAuth sign-in is live or a Gemini key resolves
    (A-03: the sign-in IS the credential); any other text
    provider when its key resolves (OS vault or envelope).
    The sign-in check is a local token-file read, never a
    connect. An unknown id reads as gemini (the dispatch rule)
    — the caller's name resolution refuses unknown names
    before this is asked."""
    pid = str(provider or "").strip().lower()
    if pid == "local":
        return True
    if pid == "gemini":
        try:
            from core import gemini_oauth as _oauth

            if bool(_oauth.is_signed_in()):
                return True
        except Exception:  # noqa: BLE001 — no sign-in reads as absent
            pass
        return provider_key_present("gemini")
    return provider_key_present(pid)


# Wave 2 Track A (Phase 11, §5) — key storage. One rule: a key
# lives in the OS vault when one is usable, and nowhere else.
# These are the only writers of BYOK keys; the readers
# (resolve_provider_key, the session, the pre-flight) never write.
# Every function returns a dict ({ok, reason, ...}) and never the
# key, never raises for a bad input (a refusal dict instead), and
# never logs a value.


def _replace_env_with_marker(key_env: str) -> None:
    """Replace one .env value with the moved-to-vault marker and
    clear the runtime copies (os.environ + singleton field). The
    marker is written verbatim (config_env's carve-out: it is
    never envelope-protected); the runtime sees empty, never the
    marker as a value. Best-effort: a failed file write leaves the
    envelope working and the caller reports it."""
    _write_env({key_env: KEYRING_MIGRATED_MARKER})
    try:
        from . import secrets_store as _ss

        _ss.delete_protected(key_id=f"env:{key_env}")
    except Exception:
        pass
    os.environ.pop(key_env, None)
    _sync_singleton(key_env)


def save_provider_key(provider, key) -> dict:
    """Store a BYOK provider key. Vault first; the envelope
    fallback only when no vault is usable (and the result says so,
    so the UI + Doctor can label it honestly). On a vault save the
    envelope remnant, if any, is replaced with the marker — one
    copy of the key, the vault's. Deleting the provider choice is
    never a side effect: a saved key does not change
    cloud_provider, and a removed key does not either."""
    from core.provider_identity import text_provider_row

    provider = str(provider or "").strip().lower()
    row = text_provider_row(provider)
    if row is None:
        return {"ok": False,
                "reason": f"unknown provider {provider!r}",
                "provider": provider}
    if not isinstance(key, str) or not key.strip():
        return {"ok": False, "reason": "key is blank",
                "provider": provider}
    if "\n" in key or "\r" in key or "\x00" in key:
        return {"ok": False,
                "reason": "key must be a single line",
                "provider": provider}
    key = key.strip()
    if any(c.isspace() for c in key):
        return {"ok": False,
                "reason": "key contains a space — that looks "
                          "like a paste with extra text; paste "
                          "only the key itself",
                "provider": provider}
    if len(key) > 4096:
        return {"ok": False,
                "reason": "key is far too long to be an API "
                          "key — nothing was stored",
                "provider": provider}
    try:
        from core.desktop.keyring_store import set_secret as _kr_set

        res = _kr_set(BYOK_KEYRING_SERVICE, provider, key)
    except Exception as exc:  # noqa: BLE001 — vault unreadable
        res = {"ok": False, "reason": "engine_unavailable",
               "detail": str(exc)}
    if isinstance(res, dict) and res.get("ok"):
        try:
            _replace_env_with_marker(row["key_env"])
        except Exception:  # noqa: BLE001 — the vault copy is the
            # truth; a stale envelope remnant is reported, not fatal
            return {"ok": True, "source": "keyring",
                    "provider": provider,
                    "warning": "saved in the OS vault; the old "
                               ".env copy could not be replaced"}
        return {"ok": True, "source": "keyring", "provider": provider}
    if isinstance(res, dict) \
            and res.get("reason") == "engine_unavailable":
        # No usable vault: the honestly-labelled envelope fallback
        # (R-KEYSTORE). The UI says "stored with device encryption,
        # not the OS vault" and Doctor warns.
        try:
            save_env_setting(row["key_env"], key)
        except Exception as exc:  # noqa: BLE001 — save refused
            return {"ok": False, "reason": str(exc),
                    "provider": provider}
        return {"ok": True, "source": "envelope", "provider": provider}
    reason = (res.get("reason") if isinstance(res, dict)
              else "could not store the key")
    detail = (res.get("detail") if isinstance(res, dict) else None)
    return {"ok": False,
            "reason": f"{reason}: {detail}" if detail else str(reason),
            "provider": provider}


def delete_provider_key(provider) -> dict:
    """Remove a provider key from BOTH backends and verify the
    removal (the Phase 18 seam, built now). The scan reports
    {"vault": bool, "env_file": bool}: the vault get must come back
    not-ok and the stored .env value must be None, empty, or the
    marker. A missing entry counts as already-gone, not a failure;
    a vault that cannot be reached fails honestly (a removal that
    cannot be verified is not reported as done). The provider
    choice is untouched — the provider simply becomes unservable
    and pre-flight says so."""
    from core.provider_identity import text_provider_row

    provider = str(provider or "").strip().lower()
    row = text_provider_row(provider)
    key_env = row["key_env"] if row is not None else None
    if provider == "gemini":
        key_env = "GEMINI_API_KEY"
    if key_env is None:
        return {"ok": False,
                "reason": f"unknown provider {provider!r}",
                "provider": provider,
                "scan": {"vault": False, "env_file": False}}
    try:
        from core.desktop.keyring_store import delete_secret as _kr_del
        from core.desktop.keyring_store import get_secret as _kr_get

        res = _kr_del(BYOK_KEYRING_SERVICE, provider)
    except Exception as exc:  # noqa: BLE001 — vault unreadable
        res = {"ok": False, "reason": "engine_unavailable",
               "detail": str(exc)}
    vault_unreachable = bool(
        isinstance(res, dict) and not res.get("ok")
        and res.get("reason") == "engine_unavailable")
    if isinstance(res, dict) and not res.get("ok") \
            and not vault_unreachable:
        # A delete that failed may still mean "nothing was stored":
        # verify with a read instead of trusting the refusal text
        # (backends differ in what they raise for a missing entry).
        try:
            check = _kr_get(BYOK_KEYRING_SERVICE, provider)
        except Exception:  # noqa: BLE001 — unverifiable vault
            check = {"ok": False, "reason": "engine_unavailable"}
        if isinstance(check, dict) and check.get("ok"):
            return {"ok": False,
                    "reason": str(res.get("reason")
                                or "could not delete the secret"),
                    "provider": provider,
                    "scan": {"vault": False, "env_file": False}}
        # else: nothing stored — already gone, carry on.
    # Envelope remnant: an empty line is inert (reads as unset
    # everywhere). A real value is cleared — and so is the marker:
    # after a delete its claim ("the key lives in the vault") is
    # no longer true, so leaving it would be a stale trace of a
    # key that exists nowhere. A delete leaves no trace at all.
    try:
        stored = _stored_env_file_value(key_env)
        if stored not in (None, ""):
            _write_env({key_env: ""})
        os.environ.pop(key_env, None)
        _sync_singleton(key_env)
    except Exception:  # noqa: BLE001 — the scan below reports it
        pass
    scan = {"vault": False, "env_file": False}
    try:
        after = _kr_get(BYOK_KEYRING_SERVICE, provider)
        scan["vault"] = not (isinstance(after, dict)
                             and after.get("ok"))
    except Exception:  # noqa: BLE001 — unverifiable vault
        scan["vault"] = False
    try:
        stored = _stored_env_file_value(key_env)
        scan["env_file"] = stored in (None, "",
                                      KEYRING_MIGRATED_MARKER)
    except Exception:  # noqa: BLE001 — unreadable file
        scan["env_file"] = False
    try:
        from . import secrets_store as _ss

        if not _ss.delete_protected(key_id=f"env:{key_env}"):
            scan["vault"] = False
    except Exception:
        scan["vault"] = False
    if vault_unreachable:
        scan["vault"] = False
    ok = all(scan.values())
    if ok:
        reason = ""
    elif vault_unreachable:
        reason = "engine_unavailable"
    else:
        reason = "verification scan found a remaining copy — see scan"
    return {"ok": ok, "reason": reason,
            "provider": provider, "scan": scan}


def migrate_provider_keys_to_keyring() -> dict:
    """Move stored envelope keys (Groq + legacy Gemini) into the
    OS vault, once (Phase 11 §5). Idempotent, best-effort, never
    raises. Per provider: nothing stored → skipped; already the
    marker → skipped; vault already holds a key → the envelope
    copy is replaced with the marker (already_in_vault); vault
    write ok → moved (envelope replaced with the marker);
    vault write fails → failed (the envelope is left untouched,
    still working). A vault that cannot be reached fails every
    provider the same way — the envelope keeps working exactly as
    before, and the migration is retried on the next load.
    Returns {"moved", "already_in_vault", "failed", "skipped"}
    (provider ids; failed/skipped carry a reason string)."""
    from core.desktop.keyring_store import get_secret as _kr_get
    from core.desktop.keyring_store import set_secret as _kr_set

    outcome: dict[str, list] = {"moved": [], "already_in_vault": [],
                                "failed": [], "skipped": []}
    for provider, key_env in (("groq", "GROQ_API_KEY"),
                              ("gemini", "GEMINI_API_KEY")):
        try:
            stored = _stored_env_file_value(key_env)
        except Exception:  # noqa: BLE001 — unreadable file
            outcome["failed"].append((provider, "could not read .env"))
            continue
        if stored in (None, ""):
            outcome["skipped"].append((provider, "nothing stored"))
            continue
        if is_keyring_migrated_marker(stored):
            outcome["skipped"].append((provider, "already moved"))
            continue
        try:
            plaintext = _unprotect_env_value(key_env, stored)
        except Exception:  # noqa: BLE001 — undecryptable
            plaintext = None
        if not plaintext or not str(plaintext).strip():
            outcome["failed"].append(
                (provider, "stored value cannot be read"))
            continue
        plaintext = str(plaintext).strip()
        try:
            existing = _kr_get(BYOK_KEYRING_SERVICE, provider)
        except Exception:  # noqa: BLE001 — vault unreadable
            existing = {"ok": False, "reason": "engine_unavailable"}
        if isinstance(existing, dict) and existing.get("ok"):
            try:
                _replace_env_with_marker(key_env)
            except Exception as exc:  # noqa: BLE001
                outcome["failed"].append(
                    (provider, f"vault already holds a key; the "
                     f".env copy could not be replaced: {exc}"))
                continue
            outcome["already_in_vault"].append(provider)
            continue
        try:
            res = _kr_set(BYOK_KEYRING_SERVICE, provider, plaintext)
        except Exception as exc:  # noqa: BLE001 — vault unreadable
            res = {"ok": False, "reason": "engine_unavailable",
                   "detail": str(exc)}
        if not (isinstance(res, dict) and res.get("ok")):
            reason = (res.get("reason") if isinstance(res, dict)
                      else "could not store the key")
            outcome["failed"].append((provider, str(reason)))
            continue
        try:
            _replace_env_with_marker(key_env)
        except Exception as exc:  # noqa: BLE001 — the vault copy
            # is the truth; a stale envelope remnant is a failure
            # to report, not a silent success
            outcome["failed"].append(
                (provider, f"moved to the vault but the .env copy "
                 f"could not be replaced: {exc}"))
            continue
        outcome["moved"].append(provider)
    return outcome


def _resolve_migrated_gemini_key() -> None:
    """After the singleton exists: a Gemini key the migration moved
    to the vault is read back into the singleton (config.api_key)
    and os.environ — its readers (the Gemini key path, the GUI
    save/test) still read the field, not the vault. Memory only:
    nothing is written back to .env. Best-effort, never raises;
    a vault that cannot be reached leaves the key unset (the
    pre-flight then says so honestly). Only runs when the stored
    .env value IS the marker (a migrated install)."""
    try:
        stored = _stored_env_file_value("GEMINI_API_KEY")
    except Exception:  # noqa: BLE001 — unreadable file
        return
    if not is_keyring_migrated_marker(stored or ""):
        return
    try:
        from core.desktop.keyring_store import get_secret as _kr_get

        res = _kr_get(BYOK_KEYRING_SERVICE, "gemini")
    except Exception:  # noqa: BLE001 — vault unreadable
        return
    if not (isinstance(res, dict) and res.get("ok")):
        return
    secret = res.get("secret")
    if not isinstance(secret, str) or not secret.strip():
        return
    try:
        singleton = globals().get("config")
        if singleton is not None:
            singleton.api_key = secret
        os.environ["GEMINI_API_KEY"] = secret
    except Exception:  # noqa: BLE001 — a failed fill never breaks load
        pass


def _sync_singleton(key: str) -> None:
    """GAPS-21 (C-V1): after a successful save, the running
    session's config singleton takes the saved value — through
    the spec's own live read, so the coercion (and the
    provenance-lock alias rule) is the spec's, not a second copy.
    Before this the sync was every caller's own hand-set line, and
    any caller that forgot (w10_wiring's settings import) left
    the singleton stale until restart. During the import-time
    migration the singleton does not exist yet — the sync is a
    no-op then, and the singleton is built from the migrated file
    afterwards. A failed sync never fails a save."""
    singleton = globals().get("config")
    if singleton is None:
        return
    canonical = ENV_ALIAS.get(key, key)
    field_name = FIELD_FOR_ENV_KEY.get(canonical)
    if field_name is None:
        return
    try:
        setattr(singleton, field_name, env(canonical))
    except Exception:  # noqa: BLE001 — a failed sync never fails a save
        pass


def save_env_setting(key: str, value: str):
    """Persists one KEY=value pair to .env and exports it into os.environ.

    Generalises AppConfig.save_api_key(), so any setting
    (BRAIN_ENGINE, OLLAMA_MODEL, …) can be saved durably the same
    way: update the existing line in place when the key is already
    present in .env, append it otherwise. The write itself goes
    through _write_env() and is atomic (v5.22).

    v5.47 (programme item 16): the write goes FIRST and the
    os.environ export second — _write_env validates single-line
    and its ValueError propagates to the caller unchanged (this
    is a programmatic API; callers that surface strings to the
    user, like the Settings GUI's _persist_config_setting, already
    guard their calls), and a rejected value must never be left
    sitting in os.environ as if it had been saved.

    GAPS-21 (C-V1): the write is one operation now — after the
    file and os.environ agree, the singleton takes the saved value
    too (_sync_singleton). Callers no longer need their own
    hand-set line (the existing ones are harmless duplication).
    """
    _write_env({key: value})
    os.environ[key] = value
    _sync_singleton(key)


def _run_config_migrations() -> None:
    """The versioned migration runner (GAPS-10, flaw #2). Reads the
    stored .env dict, detects its version (VYUK_CONFIG_VERSION,
    default 0 = pre-spec), applies the registered steps in order,
    and writes back only what changed, plus the version stamp —
    through save_env_setting, so the file and os.environ stay in
    step. A fresh install (no .env file) has nothing to migrate
    and nothing is written. Never raises: a failed migration
    leaves the file exactly as it was and is retried on the next
    load (the same best-effort contract as _flush_secret_migration).
    """
    env_path = PROJECT_ROOT / ".env"
    if not env_path.exists():
        return
    stored = _read_env_file_dict()
    try:
        from_version = int(str(stored.get(CONFIG_VERSION_KEY, "0")).strip())
    except (TypeError, ValueError):
        from_version = 0
    from_version = max(0, from_version)
    if from_version >= CONFIG_VERSION:
        return
    try:
        migrated, new_version = migrate_stored(
            stored, from_version, set(_PROCESS_ENV_KEYS))
    except Exception:  # noqa: BLE001 — migration is best-effort
        return
    changed = {k: v for k, v in migrated.items() if stored.get(k) != v}
    changed[CONFIG_VERSION_KEY] = str(new_version)
    try:
        for key, value in changed.items():
            save_env_setting(key, value)
    except Exception:  # noqa: BLE001 — migration is best-effort
        pass


# GAPS-10: the versioned migration must land before the singleton
# below is constructed, so it reads the migrated value.
_run_config_migrations()

config = AppConfig()

# v5.47 (programme item 14): complete any secret migration that
# the import-time load_env_file() queued. The flush lives in
# core/config_env; this is the earliest it can run after the
# singleton exists (load_env_file deferred it at import time).
_flush_secret_migration()

# Wave 2 Track A (Phase 11, §5): move stored envelope keys into
# the OS vault once, then resolve a migrated Gemini key back into
# the singleton (its readers still read config.api_key). Both are
# best-effort and never raise; a vault that cannot be reached
# leaves the envelope working exactly as before, and the migration
# is retried on the next load.
migrate_provider_keys_to_keyring()
_resolve_migrated_gemini_key()
