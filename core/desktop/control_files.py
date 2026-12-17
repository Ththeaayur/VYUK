"""control_files concern extracted from core/control.py (refactor Phase 1 step 4). Behaviour identical; every name here stays importable from core/control."""

import os
import stat as _stat
import unicodedata
from .. import config_spec
from .. import store_base
import shutil
import threading
from pathlib import Path
from .. import tool_outcome as _outcome  # R1a: seam wiring (verify-after-act)
from .control_base import (_DATA_DIR, _is_windows, _routed_backend, _truncate, _input_blocked)
from ..plain_errors import plain_error_text


_TRASH_MANIFEST_NAME = "trash_manifest.json"


_TRASH_STAMP_NAME = ".last_purge"


_TRASH_LOCK = threading.Lock()


_VYUK_DATA_MIGRATED = False


def _lexists(path) -> bool:
    return os.path.lexists(str(path))


def _fold_name(name: str) -> str:
    return unicodedata.normalize("NFC", str(name)).casefold()


def _extended_path(path, windows=None) -> Path:
    text = str(path)
    if windows is None:
        windows = _is_windows()
    if not windows or len(text) < 240 or text.startswith("\\\\?\\"):
        return Path(text)
    if text.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + text[2:])
    if len(text) >= 3 and text[1] == ":" and text[2] in "\\/":
        return Path("\\\\?\\" + text.replace("/", "\\"))
    return Path(text)


def _strip_extended(text: str) -> str:
    return (str(text)
            .replace("\\\\?\\UNC\\", "\\\\")
            .replace("\\\\?\\", ""))


def _same_file(a, b) -> bool:
    try:
        return os.path.samefile(str(a), str(b))
    except OSError:
        return False


def _resolved(path) -> Path:
    try:
        return Path(path).resolve()
    except (OSError, RuntimeError):
        return Path(os.path.abspath(str(path)))


def _fold_sibling(path: Path):
    try:
        entries = list(path.parent.iterdir())
    except OSError:
        return None
    wanted = _fold_name(path.name)
    for entry in entries:
        if entry.name != path.name and _fold_name(entry.name) == wanted:
            return entry
    return None


def _windows_name_problem(name: str):
    text = str(name)
    if not text.strip(" ."):
        return "the name would be empty on Windows"
    if text != text.rstrip(" ."):
        return "the name ends with a space or dot, which Windows silently strips"
    if any(ch in text for ch in '<>:"|?*') or any(
            ord(ch) < 32 for ch in text):
        return "the name contains a character Windows forbids"
    stem = text.split(".", 1)[0].rstrip(" .").casefold()
    stem = stem.translate({"¹": "1", "²": "2", "³": "3"})
    reserved = {"con", "prn", "aux", "nul"} | {
        f"{prefix}{n}" for prefix in ("com", "lpt") for n in range(0, 10)}
    if stem in reserved:
        return "the name is a reserved Windows device name"
    if len(text.encode("utf-16-le", "surrogatepass")) // 2 > 255:
        return "the name is longer than 255 characters"
    return None


def _destination_name_problem(dest: Path):
    parts = []
    probe = dest
    while not _lexists(probe) and probe != probe.parent:
        parts.append(probe.name)
        probe = probe.parent
    if not parts:
        parts = [dest.name]
    for part in parts:
        if part in ("", ".", ".."):
            continue
        problem = _windows_name_problem(part)
        if problem is not None:
            return part, problem
    return None


def _recreate_link(source: Path, dest: Path) -> None:
    target = os.readlink(str(source))
    is_dir_link = source.is_dir()
    try:
        os.symlink(target, str(dest), target_is_directory=is_dir_link)
    except OSError:
        if not (is_dir_link and _is_windows()):
            raise
        import _winapi

        _winapi.CreateJunction(target, str(dest))


def _rmtree(path: Path) -> None:
    def _retry(func, target, _exc):
        if os.path.islink(target):
            raise
        os.chmod(target, _stat.S_IRWXU)
        func(target)

    shutil.rmtree(str(path), onerror=_retry)


def _vyuk_data_dir() -> Path:
    """VYUK's per-user data dir (Tier 5 C-L42).

    Resolution order (same as _trash_root): the VYUK_DATA_DIR
    env override — else, on Windows, %LOCALAPPDATA%/VYUK/data
    — else $XDG_DATA_HOME/VYUK/data or ~/.local/share/VYUK/data
    — with the install-tree data/ dir as the final fallback when
    none of the home-based roots can be created. The activity
    log, the toggle flag and the automation profile live here,
    so a reinstall/upgrade (which replaces the install tree)
    can no longer wipe them. A one-time best-effort migration
    copies the three known files out of the install-tree data/
    dir when they are missing here.
    """
    global _VYUK_DATA_MIGRATED
    # A plain env override (no spec field — this is a path
    # override, not a user setting): VYUK_DATA_DIR.
    override = os.environ.get("VYUK_DATA_DIR", "").strip()
    if override:
        root = Path(override).expanduser()
    elif _is_windows():
        local_appdata = os.environ.get("LOCALAPPDATA", "").strip()
        if local_appdata:
            root = Path(local_appdata) / "VYUK" / "data"
        else:
            root = Path.home() / "AppData" / "Local" / "VYUK" / "data"
    else:
        xdg = os.environ.get("XDG_DATA_HOME", "").strip()
        if xdg:
            root = Path(xdg).expanduser() / "VYUK" / "data"
        else:
            root = Path.home() / ".local" / "share" / "VYUK" / "data"
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError:
        return _DATA_DIR
    if not _VYUK_DATA_MIGRATED:
        try:
            _migrate_install_tree_data(root)
            _VYUK_DATA_MIGRATED = True
        except Exception:
            pass
    return root


def _migrate_install_tree_data(root: Path) -> None:
    """One-time best-effort migration into the per-user data dir.

    Only the three L42 items move — activity.log, the toggle
    flag, and the automation profile dir. Nothing else is
    copied (notably not ms-playwright, which is a multi-GB
    cache that belongs to the engine, not to user data). Missing
    files merge in, so an interrupted copy resumes instead of
    stranding the rest of the profile. A destination file is
    never overwritten unless it is a truncated prefix of the
    source, the shape an interrupted copy leaves.
    """
    legacy = _DATA_DIR
    try:
        if legacy.resolve() == root.resolve():
            return
    except OSError:
        if legacy == root:
            return
    if not legacy.is_dir():
        return
    from ..config import copy_missing_file, copy_missing_tree

    for name in ("activity.log", "browser_toggle_left_on.json"):
        src = legacy / name
        dst = root / name
        try:
            if src.is_file() and not src.is_symlink():
                copy_missing_file(src, dst)
        except OSError:
            pass
    src_profile = legacy / "browser_profile"
    dst_profile = root / "browser_profile"
    try:
        if src_profile.is_dir() and not src_profile.is_symlink():
            if not dst_profile.exists() or dst_profile.is_dir():
                copy_missing_tree(src_profile, dst_profile)
    except OSError:
        pass


def _trash_root() -> Path:
    """The ONE central trash root (v5.48, programme item 27).

    Resolution order: the VYUK_TRASH_DIR env override (tests and
    portable installs) — else, on Windows, %LOCALAPPDATA%/VYUK/
    trash — else $XDG_DATA_HOME/VYUK/trash or ~/.local/share/VYUK/
    trash — with the package data/ dir's .trash as the final
    fallback when none of the home-based roots can be created.
    The root is created on demand."""
    override = config_spec.env("VYUK_TRASH_DIR").strip()
    if override:
        root = Path(override).expanduser()
        root.mkdir(parents=True, exist_ok=True)
        return root
    candidates: list[Path] = []
    if _is_windows():
        local_appdata = os.environ.get("LOCALAPPDATA", "").strip()
        if local_appdata:
            candidates.append(Path(local_appdata) / "VYUK" / "trash")
        candidates.append(
            Path.home() / "AppData" / "Local" / "VYUK" / "trash")
    else:
        xdg = os.environ.get("XDG_DATA_HOME", "").strip()
        if xdg:
            candidates.append(Path(xdg).expanduser() / "VYUK" / "trash")
        candidates.append(Path.home() / ".local" / "share" / "VYUK" / "trash")
    candidates.append(_DATA_DIR / ".trash")
    for root in candidates:
        try:
            root.mkdir(parents=True, exist_ok=True)
            return root
        except OSError:
            continue
    # Every candidate refused: let the last one's error speak.
    root = candidates[-1]
    root.mkdir(parents=True, exist_ok=True)
    return root


def _read_trash_manifest(root: Path) -> list:
    """Manifest entries (list of dicts) for `root`; a missing or
    corrupt manifest reads as empty — the trash files themselves
    are never discarded over a bookkeeping failure."""
    import json

    try:
        data = json.loads(
            (root / _TRASH_MANIFEST_NAME).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — missing/corrupt = empty
        return []
    if not isinstance(data, list):
        return []
    return [e for e in data if isinstance(e, dict)]


def _write_trash_manifest(root: Path, entries: list) -> None:
    """Rewrite the manifest atomically (tmp + replace), like
    core/config's .env writes: a crash mid-write must not lose
    the recovery index."""
    import json

    tmp = root / (_TRASH_MANIFEST_NAME + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(entries, f, indent=1)
        f.flush()
        try:
            os.fsync(f.fileno())
        except OSError:
            pass
    os.replace(tmp, root / _TRASH_MANIFEST_NAME)


def _append_trash_manifest(root: Path, entry: dict) -> None:
    """Best-effort manifest append: the file is ALREADY safe in
    the trash root when this runs, so a bookkeeping failure must
    never turn a completed rescue into a reported failure (which
    would mislead the caller into retrying over the new file)."""
    try:
        with _TRASH_LOCK:
            entries = _read_trash_manifest(root)
            entries.append(entry)
            _write_trash_manifest(root, entries)
    except Exception:  # noqa: BLE001 — bookkeeping only, see docstring
        pass


def _trash_entry_size(item: Path) -> int:
    """Byte size of a file, or the summed content size of a
    folder; 0 when it cannot be read."""
    try:
        if item.is_dir() and not item.is_symlink():
            total = 0
            for dirpath, _dirnames, filenames in os.walk(item):
                for fname in filenames:
                    try:
                        total += (Path(dirpath) / fname).stat().st_size
                    except OSError:
                        pass
            return total
        return item.stat().st_size
    except OSError:
        return 0


def _move_to_central_trash(item: Path, kind: str) -> tuple:
    """Move `item` into the central trash root under a timestamped
    unique name, record it in the manifest, and return
    (new_path, manifest_entry) (v5.48, programme item 27).

    Raises on any move failure, with the item left exactly where
    it was — the pre-v5.48 rescue contract, unchanged. Runs the
    at-most-daily purge check FIRST (see the section header)."""
    import datetime

    _maybe_daily_purge()
    root = _trash_root()
    size = _trash_entry_size(item)
    now = datetime.datetime.now(datetime.timezone.utc)
    stamp = now.strftime("%Y%m%d-%H%M%S-%f")
    suffix = item.suffix if len(item.suffix) <= 32 else ""
    stem = item.stem if suffix else item.name
    room = 240 - len(stamp) - len(suffix) - 8
    if len(stem) > room:
        stem = stem[:room]
    target = root / f"{stem}_{stamp}{suffix}"
    counter = 1
    while _lexists(target):
        counter += 1
        target = root / f"{stem}_{stamp}_{counter}{suffix}"
    moved = Path(shutil.move(str(_extended_path(item)),
                             str(_extended_path(target))))
    entry = {
        "id": target.name,
        "original_path": _strip_extended(str(item)),
        "trashed_name": target.name,
        "deleted_at": now.isoformat(),
        "size": size,
        "kind": kind,
    }
    _append_trash_manifest(root, entry)
    return target, entry


def _maybe_daily_purge() -> None:
    """The at-most-daily automatic purge (v5.48, programme item
    27d): when the trash root's .last_purge stamp is missing or
    older than 24 h, run purge_central_trash() and restamp. The
    stamp is written BEFORE the purge runs, so even a failing
    purge cannot retry-stampede on every rescue. Never raises —
    a purge problem must never block a rescue or a delete."""
    import time

    try:
        root = _trash_root()
        stamp_file = root / _TRASH_STAMP_NAME
        try:
            last = stamp_file.stat().st_mtime
        except OSError:
            last = 0.0
        if time.time() - last < 86400.0:
            return
        try:
            store_base.atomic_write(
                stamp_file, time.strftime("%Y-%m-%dT%H:%M:%S%z"))
        except OSError:
            pass
        purge_central_trash()
    except Exception:  # noqa: BLE001 — see docstring
        pass


def purge_central_trash(max_age_days: float = 30) -> int:
    """Remove central-trash entries older than ``max_age_days``
    and prune them from the manifest; return how many entries
    were removed (v5.48, programme item 27). Ages come from the
    manifest's deleted_at, NOT file mtimes (a copied or touched
    trash file must not gain a new lease on life). An entry whose
    file is already gone is pruned and counted; an entry whose
    file cannot be removed is kept for the next purge. Malformed
    or undated entries are kept — purging on a guess could
    destroy the only copy of something."""
    import datetime

    if isinstance(max_age_days, bool):
        raise ValueError("max_age_days must be a number of days")
    try:
        days = float(max_age_days)
    except (TypeError, ValueError):
        raise ValueError("max_age_days must be a number of days") from None
    if days != days or days in (float("inf"), float("-inf")):
        raise ValueError("max_age_days must be a finite number of days")
    if days < 0:
        raise ValueError("max_age_days must be >= 0")
    root = _trash_root()
    with _TRASH_LOCK:
        entries = _read_trash_manifest(root)
        if not entries:
            return 0
        cutoff = (datetime.datetime.now(datetime.timezone.utc)
                  - datetime.timedelta(days=days))
        kept: list = []
        removed = 0
        for entry in entries:
            try:
                deleted_at = datetime.datetime.fromisoformat(
                    str(entry.get("deleted_at", "")))
                if deleted_at.tzinfo is None:
                    deleted_at = deleted_at.replace(
                        tzinfo=datetime.timezone.utc)
            except (TypeError, ValueError):
                deleted_at = None
            if deleted_at is None or deleted_at >= cutoff:
                kept.append(entry)
                continue
            name = str(entry.get("trashed_name", ""))
            target = root / name if name and Path(name).name == name else None
            if target is not None and (target.exists()
                                       or target.is_symlink()):
                try:
                    if target.is_dir() and not target.is_symlink():
                        _rmtree(target)
                    else:
                        try:
                            target.unlink()
                        except PermissionError:
                            if target.is_symlink():
                                raise
                            target.chmod(_stat.S_IRWXU)
                            target.unlink()
                except OSError:
                    kept.append(entry)
                    continue
            removed += 1
        if removed:
            try:
                _write_trash_manifest(root, kept)
            except Exception:  # noqa: BLE001 — files already gone;
                pass  # a stale manifest entry prunes next purge
        return removed


def restore_from_trash(identifier) -> str:
    """Restore one trashed item to its original path (v5.48,
    programme item 27). `identifier` is a manifest id (the
    trashed name) or the item's original path.

    Semantics (deliberately uniform, pinned by the v5.48 suite):
    a restore NEVER overwrites an existing file — not even for
    overwrite-rescue victims. The pre-v5.48 code had no restore
    path at all, so there is no clobbering precedent to match;
    refusing is the only behaviour that cannot destroy data the
    user has since created at that path. Legacy per-folder
    ``_nova_trash`` rescues (pre-v5.48) are also found: when the
    identifier is an original path with no central entry, the
    ``_nova_trash`` folder beside it is searched and its newest
    matching rescue restored."""
    ident = str(identifier or "").strip()
    if not ident:
        return "Restore needs a trash entry id or an original path."
    root = _trash_root()
    with _TRASH_LOCK:
        entries = _read_trash_manifest(root)
        entry = None
        for candidate in entries:
            if ident in (str(candidate.get("id", "")),
                         str(candidate.get("trashed_name", "")),
                         str(candidate.get("original_path", ""))):
                entry = candidate
                break
        if entry is not None:
            name = str(entry.get("trashed_name", ""))
            trashed = root / name if name and Path(name).name == name else None
            dest = Path(str(entry.get("original_path", "")))
            if trashed is None or not (trashed.exists()
                                       or trashed.is_symlink()):
                return (f"The trashed copy of {dest} is missing from "
                        f"{root} — it may already have been purged "
                        "or restored.")
            if dest.exists() or dest.is_symlink():
                return (f"Refused: {dest} already exists — restoring "
                        "would overwrite it. Move or rename it first, "
                        "then restore.")
            variant = _fold_sibling(dest)
            if variant is not None:
                return (f"Refused: {variant} already exists with a "
                        "name that differs only by case or accents "
                        f"from {dest} — restoring would collide with "
                        "it on Windows. Move or rename it first, "
                        "then restore.")
            try:
                _extended_path(dest.parent).mkdir(parents=True, exist_ok=True)
                shutil.move(str(_extended_path(trashed)),
                            str(_extended_path(dest)))
                moved = dest
            except Exception as e:  # noqa: BLE001
                return f"Restore failed: {_strip_extended(str(e))}"
            entries.remove(entry)
            try:
                _write_trash_manifest(root, entries)
            except Exception:  # noqa: BLE001 — the file IS restored;
                pass  # a stale manifest entry is bookkeeping only
            return f"Restored {moved} from the central trash."
    # Legacy fallback: a pre-v5.48 per-folder _nova_trash rescue.
    original = Path(ident).expanduser()
    legacy_dir = original.parent / "_nova_trash"
    if legacy_dir.is_dir():
        matches = []
        for p in legacy_dir.iterdir():
            if p.name == original.name or (
                    p.stem.startswith(original.stem + "_")
                    and p.suffix == original.suffix):
                matches.append(p)
        if matches:
            chosen = max(matches,
                         key=lambda p: p.lstat().st_mtime)
            if original.exists() or original.is_symlink():
                return (f"Refused: {original} already exists — "
                        "restoring would overwrite it. Move or "
                        "rename it first, then restore.")
            variant = _fold_sibling(original)
            if variant is not None:
                return (f"Refused: {variant} already exists with a "
                        "name that differs only by case or accents "
                        f"from {original} — restoring would collide "
                        "with it on Windows. Move or rename it "
                        "first, then restore.")
            try:
                shutil.move(str(_extended_path(chosen)),
                            str(_extended_path(original)))
                moved = original
            except Exception as e:  # noqa: BLE001
                return f"Restore failed: {_strip_extended(str(e))}"
            return (f"Restored {moved} from the legacy trash folder "
                    f"{legacy_dir}.")
    return (f"No trash entry found for '{ident}' — nothing was "
            "restored. It may already have been restored or purged.")


def _rescue_overwrite_victim(victim: Path) -> Path:
    """Move a file that is about to be overwritten into the
    CENTRAL trash (v5.48, programme item 27 — before v5.48, into
    the sibling ``_nova_trash/`` folder, v5.43 H7) under a
    timestamped name, record it in the central manifest, and
    return its new path. Signature and return are unchanged, so
    every existing caller (file_control here, sync_folder in
    core/skills_files_ops.py) routes centrally without its call site
    changing. Overwrite used to destroy the victim in place —
    delete went to trash but replacement did not — so an approved
    overwrite is recoverable exactly like a delete.

    Raises on any failure: the caller must then fail that item and
    leave the victim exactly where it was (a failed rescue must
    never become a destroyed file)."""
    moved, _entry = _move_to_central_trash(Path(victim),
                                           kind="overwrite-rescue")
    return moved


def purge_nova_trash(directory, max_age_days: float = 30) -> int:
    """Remove ``_nova_trash`` contents older than ``max_age_days``
    and return how many top-level entries were removed (v5.43, H7).

    ``directory`` may be the folder that CONTAINS a ``_nova_trash``
    folder, or a ``_nova_trash`` folder itself. Deliberately NOT
    wired to any schedule or automatic call — it runs only when
    something explicitly invokes it.

    Safety shape (why this is trivially safe to offer): it refuses
    to operate anywhere whose final component is not literally
    ``_nova_trash``; ages come from lstat, so a symlink is judged —
    and removed — as a link, never followed; only entries whose
    own modification time is older than the cutoff are touched."""
    import time

    if isinstance(max_age_days, bool):
        raise ValueError("max_age_days must be a number of days")
    try:
        days = float(max_age_days)
    except (TypeError, ValueError):
        raise ValueError("max_age_days must be a number of days") from None
    if days != days or days in (float("inf"), float("-inf")):
        raise ValueError("max_age_days must be a finite number of days")
    if days < 0:
        raise ValueError("max_age_days must be >= 0")
    base = Path(str(directory)).expanduser()
    trash = base if base.name == "_nova_trash" else base / "_nova_trash"
    if trash.name != "_nova_trash" or not trash.is_dir():
        return 0
    cutoff = time.time() - days * 86400.0
    removed = 0
    for entry in list(trash.iterdir()):
        try:
            if entry.lstat().st_mtime >= cutoff:
                continue
        except OSError:
            continue
        try:
            if entry.is_dir() and not entry.is_symlink():
                _rmtree(entry)
            else:
                try:
                    entry.unlink()
                except PermissionError:
                    if entry.is_symlink():
                        raise
                    entry.chmod(_stat.S_IRWXU)
                    entry.unlink()
            removed += 1
        except OSError:
            continue
    return removed


def _file_control(action: str, path: str, destination: str = "", pattern: str = "", confirm: bool = False, overwrite: bool = False, content: str = "", cancel_token=None):
    """File operations: list/find/copy/move/rename/create_folder/create_file/delete/info.

    v4.4 data-safety semantics (audit MAJOR): copy/move/rename never
    destroy an existing destination silently — collisions are refused
    up front with a clear message unless overwrite=true, batch work
    reports per-item outcomes, and replacements are disclosed.
    v5.43 (H7): an approved overwrite no longer destroys the victim
    either — it is rescued to trash first (see
    _rescue_overwrite_victim) and the result says where it went.
    v5.48 (programme item 27): the trash is now the ONE central
    root (_trash_root) with a manifest, for rescues and deletes
    alike — no more per-folder _nova_trash scatter.

    R1a (tools loopholes, seam pass 2): the mutating actions
    (copy/move/rename/create_folder/create_file/delete) return an Outcome —
    verified only when the world was re-read (destination bytes
    match, source gone after a move, trashed copy exists after a
    delete, folder exists after a create). Reads (list/find/info)
    and refusal returns stay plain strings, exactly as before.
    """
    action = (action or "").strip().lower() if isinstance(action, str) else ""
    valid = ("list", "find", "copy", "move", "rename", "create_folder", "create_file", "delete", "restore", "info")
    if action not in valid:
        return f"Unknown file action: '{action}'. Use one of: {', '.join(valid)}."
    if path is None or str(path) == "":
        return "File control needs a path."
    if not isinstance(path, str):
        return "File control needs the path as text."
    if destination and not isinstance(destination, str):
        return "File control needs the destination as text."
    if content and not isinstance(content, str):
        return "File control needs the file content as text."
    src = _extended_path(Path(str(path)).expanduser())
    try:
        if action == "restore":
            result = restore_from_trash(str(path))
            if result.startswith("Restored ") and _lexists(src):
                return _outcome.verified(
                    result, "restored path exists: %s" % src)
            return _outcome.failed(result, "trash restore refused")
        if action == "list":
            if not _lexists(src):
                return f"Path not found: {src}"
            if src.is_symlink() and not src.exists():
                return (f"{src} is a broken link to "
                        f"{os.readlink(str(src))} — there is no "
                        "folder to list.")
            if src.is_file():
                return f"{src} is a file ({src.stat().st_size} bytes), not a folder."
            entries = sorted(src.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
            if not entries:
                return f"{src} is empty."
            lines = []
            for entry in entries[:100]:
                kind = "LINK" if entry.is_symlink() else (
                    "DIR " if entry.is_dir() else "FILE")
                try:
                    size = entry.stat().st_size if entry.is_file() else 0
                except OSError:
                    size = 0
                lines.append(f"{kind} {entry.name}" + (f" ({size} bytes)" if kind == "FILE" else ""))
            suffix = f"\n... and {len(entries) - 100} more" if len(entries) > 100 else ""
            return f"Contents of {src} ({len(entries)} item(s)):\n" + "\n".join(lines) + suffix

        if action == "find":
            if not _lexists(src):
                return f"Path not found: {src}"
            if src.is_symlink() and not src.exists():
                return (f"{src} is a broken link to "
                        f"{os.readlink(str(src))} — nothing was "
                        "searched.")
            if src.is_file():
                return f"{src} is a file, not a folder — 'find' searches inside a folder, so nothing was searched."
            glob_pattern = pattern or "*"
            # Keep the first 50 for display but COUNT the rest (up to
            # a scan cap) so the total is truthful; tolerate a folder
            # that errors mid-walk instead of discarding matches
            # already found (v4.4; the cap used to pose as the total).
            shown: list[Path] = []
            total = 0
            scan_error = None
            try:
                for hit in src.rglob(glob_pattern):
                    total += 1
                    if len(shown) < 50:
                        shown.append(hit)
                    if total >= 5000:
                        break
            except (OSError, PermissionError) as e:  # noqa: BLE001
                scan_error = e
            if total == 0 and scan_error is None:
                return f"No files matching '{glob_pattern}' under {src}."
            shown.sort(key=lambda p: str(p).lower())
            lines = [str(m) for m in shown]
            if total > 50:
                total_txt = "5000+" if total >= 5000 else str(total)
                header = f"Found {total_txt} match(es) for '{glob_pattern}' under {src} — showing the first 50:"
            else:
                header = f"Found {total} match(es) for '{glob_pattern}' under {src}:"
            note = f"\n(Search stopped early: {scan_error})" if scan_error is not None else ""
            return header + "\n" + "\n".join(lines) + note

        if action == "info":
            if not _lexists(src):
                return f"Path not found: {src}"
            if src.is_symlink():
                target = os.readlink(str(src))
                state = "exists" if src.exists() else "is missing"
                return (f"{src}\nType: link\nPoints to: {target} "
                        f"(target {state})")
            st = src.stat()
            import datetime
            modified = datetime.datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S")
            if src.is_dir():
                # A folder's size is its CONTENT, not the directory
                # inode's byte size (v4.4 — the old number was the
                # inode, meaningless to every user who asked).
                total_size = 0
                n_files = 0
                n_dirs = 0
                walk_error = None
                for root, dirs, files in os.walk(src):
                    n_dirs += len(dirs)
                    for fname in files:
                        try:
                            total_size += (Path(root) / fname).stat().st_size
                            n_files += 1
                        except OSError as e:  # noqa: BLE001
                            walk_error = e
                size_line = (
                    f"Size: {total_size} bytes total across {n_files} file(s) "
                    f"in {n_dirs} subfolder(s)"
                )
                if walk_error is not None:
                    size_line += f" (partial — one item could not be read: {walk_error})"
                return f"{src}\nType: folder\n{size_line}\nModified: {modified}"
            return f"{src}\nType: file\nSize: {st.st_size} bytes\nModified: {modified}"

        if action == "create_folder":
            problem = _destination_name_problem(src)
            if problem is not None and not _lexists(src):
                return _outcome.failed(
                    f"Cannot create a folder at {src}: "
                    f"'{problem[0]}' cannot be used because "
                    f"{problem[1]}. Nothing was changed.",
                    "invalid destination name")
            if src.is_symlink():
                return _outcome.failed(
                    f"Cannot create a folder at {src}: a link "
                    f"already exists there pointing to "
                    f"{os.readlink(str(src))}. Nothing was changed.",
                    "link already exists")
            if _lexists(src) and not src.is_dir():
                return _outcome.failed(
                    f"Cannot create a folder at {src}: a file "
                    "already exists there. Nothing was changed.",
                    "file already exists")
            if not _lexists(src):
                variant = _fold_sibling(src)
                if variant is not None:
                    return _outcome.failed(
                        f"{variant} already exists with a name that "
                        "differs only by case or accents — creating "
                        f"{src} would collide with it on Windows. "
                        "Nothing was changed.",
                        "folded name collision")
            src.mkdir(parents=True, exist_ok=True)
            # R1a: verify the folder is really there — mkdir with
            # exist_ok=True returns quietly even when it did nothing.
            if src.is_dir():
                return _outcome.verified(
                    f"Folder ready: {src}",
                    "folder verified at %s" % src)
            return _outcome.failed(
                f"Could not create a folder at {src}: it is not a "
                "folder afterwards.",
                "folder missing after mkdir")

        if action == "create_file":
            problem = _destination_name_problem(src)
            if problem is not None and not _lexists(src):
                return _outcome.failed(
                    f"Cannot create a file at {src}: "
                    f"'{problem[0]}' cannot be used because "
                    f"{problem[1]}. Nothing was changed.",
                    "invalid destination name")
            if src.is_symlink():
                return _outcome.failed(
                    f"A link already exists at {src} pointing to "
                    f"{os.readlink(str(src))} — nothing was "
                    "changed, and the link target was not written.",
                    "link already exists")
            if src.is_dir():
                return _outcome.failed(
                    f"Cannot create a file at {src}: a folder already exists there.",
                    "folder already exists")
            if _lexists(src):
                return _outcome.failed(
                    f"A file already exists at {src} — nothing was changed. To replace its contents use write_file.",
                    "file already exists")
            variant = _fold_sibling(src)
            if variant is not None:
                return _outcome.failed(
                    f"{variant} already exists with a name that "
                    "differs only by case or accents — creating "
                    f"{src} would collide with it on Windows. "
                    "Nothing was changed.",
                    "folded name collision")
            created = False
            try:
                src.parent.mkdir(parents=True, exist_ok=True)
                expected = (content or "").encode("utf-8")
                fd = os.open(str(src),
                             os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                             0o666)
                created = True
                try:
                    view = memoryview(expected)
                    while view:
                        written = os.write(fd, view)
                        if written <= 0:
                            raise OSError("the write made no progress")
                        view = view[written:]
                finally:
                    os.close(fd)
            except Exception as e:  # noqa: BLE001
                if created:
                    try:
                        src.unlink()
                    except OSError:
                        pass
                return _outcome.failed(
                    f"Could not create a file at {src}: "
                    f"{plain_error_text(e)}. Nothing was left behind.",
                    "write failed")
            ok, evidence = _outcome.file_written(src, expected)
            if ok:
                return _outcome.verified(
                    f"Created file: {src} ({len(expected)} bytes).",
                    evidence)
            return _outcome.failed(
                f"Created a file at {src} but the verify re-read failed: {evidence}.",
                "verify failed")

        if action in ("copy", "move", "rename"):
            if not destination:
                return f"File '{action}' needs a destination."
            if not _lexists(src):
                return _outcome.failed(
                    f"Path not found: {src}", "source missing")
            dest = _extended_path(Path(str(destination)).expanduser())
            problem = _destination_name_problem(dest)
            if problem is not None:
                return _outcome.failed(
                    f"Refused: '{problem[0]}' in the destination "
                    f"{dest} cannot be used because {problem[1]}. "
                    "Nothing was changed.",
                    "invalid destination name")
            verb = {"copy": "Copied", "move": "Moved", "rename": "Renamed"}[action]
            src_is_link = src.is_symlink()
            src_is_dir = src.is_dir() and not src_is_link
            if _lexists(dest) and _same_file(src, dest):
                fold_rename = (
                    action in ("move", "rename")
                    and not dest.is_symlink()
                    and os.path.abspath(src.parent) == os.path.abspath(dest.parent)
                    and src.name != dest.name
                    and _fold_name(src.name) == _fold_name(dest.name))
                if not fold_rename:
                    return _outcome.failed(
                        f"Source and destination are the same "
                        f"{'folder' if src_is_dir else 'file'} ({src}) "
                        f"— nothing was {verb.lower()}.",
                        "source and destination are the same")
                temp = src.parent / (src.name + ".vyuk-rename-tmp")
                counter = 1
                while _lexists(temp):
                    counter += 1
                    temp = src.parent / (
                        src.name + f".vyuk-rename-tmp-{counter}")
                try:
                    os.rename(str(_extended_path(src)),
                              str(_extended_path(temp)))
                    try:
                        os.rename(str(_extended_path(temp)),
                                  str(_extended_path(dest)))
                    except OSError:
                        os.rename(str(_extended_path(temp)),
                                  str(_extended_path(src)))
                        raise
                except OSError as e:
                    return _outcome.failed(
                        f"{verb} {src} -> {dest} failed: {plain_error_text(e)} "
                        "The original name was kept where possible.",
                        "case-only rename failed")
                if _lexists(dest) and not _lexists(src):
                    return _outcome.verified(
                        f"{verb} {src} -> {dest}.",
                        "renamed path verified at %s" % dest)
                return _outcome.failed(
                    f"{verb} {src} -> {dest} could not be confirmed.",
                    "case-only rename unverified")
            if src_is_dir:
                src_resolved = _resolved(src)
                dest_resolved = _resolved(dest)
                if (dest_resolved == src_resolved
                        or dest_resolved.is_relative_to(src_resolved)):
                    return _outcome.failed(
                        f"Refused: the destination {dest} is the source "
                        f"folder {src} or inside it — {action} there "
                        "would copy the folder into itself or delete "
                        "the moved files with the emptied source. "
                        "Nothing was changed.",
                        "destination inside source")
                if _lexists(dest) and not dest.is_dir():
                    return _outcome.failed(
                        f"Refused: {dest} already exists and is not a "
                        f"folder, so the folder {src} cannot be "
                        f"{verb.lower()} onto it. Nothing was changed.",
                        "destination is not a folder")
            elif _lexists(dest) and dest.is_dir() and not dest.is_symlink():
                return _outcome.failed(
                    f"Refused: {dest} is an existing folder, so "
                    f"{src} cannot be {verb.lower()} onto it as a "
                    "file. Name the destination file inside that "
                    "folder instead. Nothing was changed.",
                    "destination is a folder")

            plan = []
            empty_dirs = []
            if src_is_link:
                plan = [(src, dest, "link")]
            elif src_is_dir:
                for root, dirs, files in os.walk(src):
                    root_path = Path(root)
                    kept_dirs = []
                    for dirname in dirs:
                        entry = root_path / dirname
                        if entry.is_symlink():
                            plan.append((entry,
                                         dest / entry.relative_to(src),
                                         "link"))
                        else:
                            kept_dirs.append(dirname)
                    dirs[:] = kept_dirs
                    if not dirs and not files and root_path != src:
                        empty_dirs.append(root_path)
                    for fname in files:
                        s_file = root_path / fname
                        kind = "link" if s_file.is_symlink() else "file"
                        plan.append((s_file,
                                     dest / s_file.relative_to(src),
                                     kind))
                if not plan and not empty_dirs:
                    empty_dirs = [src]
            else:
                plan = [(src, dest, "file")]

            fold_seen = {}
            fold_dupes = []
            for s_file, d_file, _kind in plan:
                key = _fold_name(str(d_file))
                if key in fold_seen:
                    fold_dupes.append((fold_seen[key], s_file, d_file))
                else:
                    fold_seen[key] = s_file
            if fold_dupes:
                shown = "; ".join(
                    f"{a} and {b} both land on {d}"
                    for a, b, d in fold_dupes)
                return _outcome.failed(
                    f"Refused: {len(fold_dupes)} destination name(s) "
                    "collide when case and accents are folded, which "
                    f"Windows treats as one file: {shown}. Nothing "
                    "was changed.",
                    "folded destination collision")

            invalid_names = []
            for s_file, d_file, _kind in plan:
                for part in d_file.relative_to(dest).parts \
                        if src_is_dir else ():
                    problem = _windows_name_problem(part)
                    if problem is not None:
                        invalid_names.append(
                            f"{s_file} ({problem})")
                        break
            if invalid_names:
                shown = "; ".join(invalid_names)
                return _outcome.failed(
                    f"Refused: {len(invalid_names)} item(s) in "
                    f"{src} have names Windows cannot use: "
                    f"{shown}. Nothing was changed.",
                    "invalid destination name")

            type_blocked = []
            for s_file, d_file, _kind in plan:
                if _lexists(d_file) and d_file.is_dir() \
                        and not d_file.is_symlink():
                    type_blocked.append(d_file)
                    continue
                ancestor = d_file.parent
                while not _lexists(ancestor) and ancestor != ancestor.parent:
                    ancestor = ancestor.parent
                if _lexists(ancestor) and not ancestor.is_dir():
                    type_blocked.append(ancestor)
                    continue
                probe = d_file.parent
                while probe != probe.parent:
                    variant = _fold_sibling(probe)
                    if variant is not None and not variant.is_dir():
                        type_blocked.append(variant)
                        break
                    if _lexists(probe):
                        break
                    probe = probe.parent
            if type_blocked:
                shown = "; ".join(str(p) for p in type_blocked)
                return _outcome.failed(
                    f"Refused: {len(type_blocked)} destination "
                    f"path(s) are blocked by an existing file or "
                    f"folder in the way: {shown}. Nothing was "
                    "changed.",
                    "destination type mismatch")

            existing = {}
            for s_file, d_file, _kind in plan:
                if _lexists(d_file):
                    existing[str(d_file)] = d_file
                else:
                    variant = _fold_sibling(d_file)
                    if variant is not None and not (
                            action in ("move", "rename")
                            and os.path.abspath(variant)
                            == os.path.abspath(s_file)):
                        existing[str(d_file)] = variant
            if existing and not overwrite:
                first = next(iter(existing.values()))
                try:
                    size_txt = f" ({first.stat().st_size} bytes)" \
                        if first.is_file() and not first.is_symlink() else ""
                except OSError:
                    size_txt = ""
                return (
                    f"Refused: {action} would overwrite {len(existing)} existing "
                    f"file(s) at the destination (first: {first}{size_txt}). "
                    "Nothing was changed. Say yes to confirm replacing "
                    "them in VYUK's window."
                )

            if not plan:
                try:
                    dest.mkdir(parents=True, exist_ok=True)
                    for d in empty_dirs:
                        (dest / d.relative_to(src)).mkdir(
                            parents=True, exist_ok=True)
                    if action in ("move", "rename"):
                        _rmtree(src)
                    if not dest.is_dir():
                        return _outcome.failed(
                            f"{verb} {src} -> {dest} (empty folder) — "
                            "but the destination folder is not there "
                            "afterwards.", "destination folder missing")
                    if action in ("move", "rename") and _lexists(src):
                        return _outcome.failed(
                            f"{verb} {src} -> {dest} (empty folder) "
                            "— but the source folder is still there.",
                            "source folder still present")
                    return _outcome.verified(
                        f"{verb} {src} -> {dest} (empty folder).",
                        "empty folder verified at %s" % dest)
                except Exception as e:
                    return _outcome.failed(
                        f"File operation '{action}' failed: "
                        f"{plain_error_text(e)}",
                        "empty folder operation failed")

            done = []
            failed = []
            transferred = []
            replaced = 0
            rescued = []
            for s_file, d_file, kind in plan:
                if cancel_token is not None and cancel_token.cancelled:
                    from ..funnel.tool_result import cancelled_result
                    return cancelled_result(
                        f"{action.capitalize()} from {src} to {dest} "
                        f"was cancelled at the user's request after "
                        f"{len(done)} of {len(plan)} item(s) — the "
                        "completed items stay as they are and the "
                        "rest did not run.")
                victim = existing.get(str(d_file))
                src_hash = None
                was_existing = victim is not None
                rescued_to = None
                try:
                    d_file.parent.mkdir(parents=True, exist_ok=True)
                    if was_existing:
                        rescued_to = _rescue_overwrite_victim(victim)
                        rescued.append(rescued_to)
                    src_hash = None
                    src_size = None
                    link_target = None
                    if kind == "link":
                        link_target = os.readlink(str(s_file))
                    elif action in ("move", "rename"):
                        src_hash, _hash_reason = _outcome.hash_file(s_file)
                        try:
                            src_size = s_file.stat().st_size
                        except OSError:
                            src_size = None
                    if kind == "link":
                        _recreate_link(s_file, d_file)
                        if action in ("move", "rename"):
                            s_file.unlink()
                    elif action == "copy":
                        shutil.copy2(_extended_path(s_file),
                                     _extended_path(d_file))
                    else:
                        shutil.move(str(_extended_path(s_file)),
                                    str(_extended_path(d_file)))
                    if kind == "link":
                        ok = d_file.is_symlink() and \
                            os.readlink(str(d_file)) == link_target
                        evidence = "link target verified at %s" % d_file
                        if ok and action in ("move", "rename") \
                                and _lexists(s_file):
                            ok = False
                            evidence = ("the source link is still at %s "
                                        "after the move" % s_file)
                    elif action == "copy":
                        ok, evidence = _outcome.file_copied(s_file, d_file)
                    else:
                        if src_hash:
                            ok, evidence = _outcome.file_matches_hash(
                                d_file, src_hash)
                        elif src_size is not None:
                            try:
                                dst_size = d_file.stat().st_size
                            except OSError:
                                dst_size = -1
                            ok = dst_size == src_size
                            evidence = ("%d bytes at %s" % (dst_size, d_file)
                                        if ok else
                                        "%s holds %d bytes, not the %d moved"
                                        % (d_file, dst_size, src_size))
                        else:
                            ok, evidence = True, "absence check only"
                        if ok and _lexists(s_file):
                            ok, evidence = False, (
                                "the source is still at %s after the "
                                "move" % s_file)
                    if not ok:
                        if action in ("move", "rename") and kind == "file" \
                                and _lexists(d_file) and _lexists(s_file) \
                                and src_hash and _outcome.file_matches_hash(
                                    d_file, src_hash)[0]:
                            transferred.append((s_file, d_file))
                            failed.append((s_file.name,
                                           "copied to %s but the source "
                                           "could not be removed; both "
                                           "copies exist" % d_file))
                        else:
                            note = ""
                            if _lexists(s_file) and _lexists(d_file) \
                                    and not d_file.is_dir():
                                try:
                                    d_file.unlink()
                                    note = ("; the wrong destination "
                                            "copy was removed")
                                except OSError:
                                    note = ("; the wrong destination "
                                            "copy could not be removed")
                            elif _lexists(d_file):
                                note = ("; the destination copy is "
                                        "the only copy left, so it "
                                        "was kept for inspection")
                            failed.append((s_file.name,
                                           "verification failed: %s%s"
                                           % (evidence, note)))
                        continue
                    if was_existing:
                        replaced += 1
                    try:
                        size = d_file.stat().st_size \
                            if kind == "file" else 0
                    except OSError:
                        size = 0
                    done.append((s_file, d_file, size))
                except Exception as e:
                    dest_complete = False
                    if kind == "link":
                        dest_complete = d_file.is_symlink()
                    elif _lexists(d_file) and not d_file.is_dir():
                        if action == "copy":
                            dest_complete = _outcome.file_copied(
                                s_file, d_file)[0] if _lexists(s_file) \
                                else False
                        elif src_hash:
                            dest_complete = _outcome.file_matches_hash(
                                d_file, src_hash)[0]
                    if dest_complete and action == "copy":
                        if was_existing:
                            replaced += 1
                        try:
                            size = d_file.stat().st_size \
                                if kind == "file" else 0
                        except OSError:
                            size = 0
                        done.append((s_file, d_file, size))
                        continue
                    if dest_complete and action in ("move", "rename"):
                        if not _lexists(s_file):
                            if was_existing:
                                replaced += 1
                            done.append((s_file, d_file, 0))
                            continue
                        removed_source = False
                        if kind == "file" and not s_file.is_symlink():
                            try:
                                s_file.chmod(_stat.S_IRWXU)
                                s_file.unlink()
                                removed_source = not _lexists(s_file)
                            except OSError:
                                removed_source = False
                        if removed_source:
                            if was_existing:
                                replaced += 1
                            try:
                                size = d_file.stat().st_size
                            except OSError:
                                size = 0
                            done.append((s_file, d_file, size))
                            continue
                        transferred.append((s_file, d_file))
                        failed.append((s_file.name,
                                       "copied to %s but the source "
                                       "could not be removed (%s); "
                                       "both copies exist"
                                       % (d_file, str(e)[:120])))
                        continue
                    partial_removed = False
                    if _lexists(d_file) and not d_file.is_dir() \
                            and (not was_existing or rescued_to is not None):
                        try:
                            d_file.unlink()
                            partial_removed = True
                        except OSError:
                            partial_removed = False
                    reason = plain_error_text(e)
                    if partial_removed:
                        reason += "; the partial destination was removed"
                    failed.append((s_file.name, reason))
            for d in empty_dirs:
                try:
                    (dest / d.relative_to(src)).mkdir(
                        parents=True, exist_ok=True)
                except Exception as e:
                    failed.append((str(d.relative_to(src)),
                                   "empty folder could not be created "
                                   "at the destination: %s"
                                   % str(e)[:120]))
            if src_is_dir and action in ("move", "rename") and not failed:
                try:
                    _rmtree(src)
                except OSError as e:
                    failed.append((src.name,
                                   "every file moved but the emptied "
                                   "source tree could not be removed: %s"
                                   % e))
                else:
                    if _lexists(src):
                        failed.append((src.name,
                                       "source tree partly remains "
                                       "after the move"))

            if not src_is_dir and len(plan) == 1 and done and not failed:
                msg = f"{verb} {done[0][0]} -> {done[0][1]}"
                if replaced:
                    msg += " — replaced the existing file at the destination"
                    if rescued:
                        msg += (f" (the previous file was moved to "
                                f"{rescued[0]}, where it can be recovered)")
                return _outcome.verified(
                    msg + ".",
                    "%d bytes verified at %s" % (done[0][2], done[0][1]))
            total_bytes = sum(sz for _s, _d, sz in done)
            parts = [
                f"{verb} {len(done)} of {len(plan)} file(s) ({total_bytes} bytes) "
                f"from {src} to {dest}."
            ]
            if replaced:
                parts.append(f"Replaced {replaced} existing file(s).")
            if rescued:
                shown_rescue = ", ".join(str(p) for p in rescued)
                parts.append(
                    f"The previous file(s) were moved to the central "
                    f"trash folder ({_trash_root()}) before being "
                    f"replaced, so they can be recovered: "
                    f"{shown_rescue}.")
            if failed:
                shown_fail = "; ".join(
                    f"{name} ({err})" for name, err in failed)
                parts.append(f"FAILED {len(failed)} item(s): {shown_fail}.")
                if not done and not transferred:
                    parts.append("Nothing was transferred.")
                elif transferred and not done:
                    parts.append(
                        "The destination copy named above is complete; "
                        "only removing the source failed.")
            summary = " ".join(parts)
            if failed:
                return _outcome.failed(
                    summary,
                    "%d of %d item(s) failed" % (len(failed), len(plan)))
            return _outcome.verified(
                summary,
                "%d of %d file(s) verified at %s"
                % (len(done), len(plan), dest))

        if action == "delete":
            if not confirm:
                return (
                    f"Blocked by VYUK's trust layer: deleting '{src}' needs confirmation. "
                    "Say yes to confirm it in VYUK's window. Even then it is moved to the "
                    "central trash folder, not permanently deleted."
                )
            if not _lexists(src):
                # F-F203: the delete did not happen, so the verdict
                # is failed, not a plain string the receipts would
                # read "succeeded". (The list/find/info not-found
                # branches above stay plain strings — they are
                # reads, and a read that finds nothing is not a
                # failed act.)
                return _outcome.failed(
                    f"Path not found: {src}", "source missing")
            src_resolved = _resolved(src)
            trash_resolved = _resolved(_trash_root())
            if src_resolved == Path(src_resolved.anchor) \
                    or src_resolved == _resolved(Path.home()) \
                    or src_resolved == trash_resolved \
                    or trash_resolved.is_relative_to(src_resolved):
                return _outcome.failed(
                    f"Refused: {src} is a root, home, or trash "
                    "folder (or contains the trash folder), so it "
                    "cannot be moved to trash. Nothing was changed.",
                    "protected delete target")
            # v5.48 (programme item 27): deletes land in the ONE
            # central trash root under a timestamped unique name,
            # with a manifest entry (see _move_to_central_trash) —
            # the per-folder _nova_trash scatter is retired. The
            # microsecond timestamp + counter unique-ify keeps the
            # v4.4 guarantee: the target provably does not exist,
            # so shutil.move can never nest this item inside an
            # earlier trashed one.
            # Tier 5 L13: a trash-move failure used to raise out of
            # the delete branch into the outer except, which
            # returns a plain string — not a failed Outcome, the
            # one shape the R1a/F-F203 discipline requires.
            try:
                moved_to, _trash_entry = _move_to_central_trash(
                    src, kind="delete")
            except Exception as e:  # noqa: BLE001
                return _outcome.failed(
                    f"Delete of {src} failed: the move to the trash "
                    f"folder failed ({e}).",
                    "trash move failed")
            # R1a: verify the delete — the source must be gone and
            # the trashed copy must exist. A trash move that raised
            # already returned as a failure above; this catches the
            # case where it returned quietly without landing.
            gone = not _lexists(src)
            if gone and _lexists(moved_to):
                return _outcome.verified(
                    f"Moved to trash folder (recoverable): {moved_to}",
                    "source gone; trashed copy at %s" % moved_to)
            return _outcome.failed(
                f"Delete of {src} could not be confirmed: the source "
                "is still there, or the trashed copy is missing.",
                "source present" if not gone else "trashed copy missing")

        return f"Unhandled file action: {action}"
    except Exception as e:  # noqa: BLE001
        return f"File operation '{action}' failed: {e}"


def file_control(action: str, path: str, destination: str = "", pattern: str = "", confirm: bool = False, overwrite: bool = False, content: str = "", cancel_token=None):
    result = _file_control(action, path, destination, pattern,
                           confirm, overwrite, content, cancel_token)
    if isinstance(result, _outcome.Outcome):
        result.message = _strip_extended(result.message)
        if result.evidence:
            result.evidence = _strip_extended(result.evidence)
        return result
    if isinstance(result, str):
        return _strip_extended(result)
    return result
