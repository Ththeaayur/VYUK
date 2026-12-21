"""Phase 15 (15.5) — a second person in the house.

The separation model, from the existing primitives (data dir,
manifest, gates, PIN). There is no second person in the tree
today — one DATA_DIR, one DB, one token, one browser profile —
so this module designs the model and says so plainly. It does
NOT build a second VYUK account, cloud sync, or any paid server:
the second person is a LOCAL PROFILE on the same machine.

Model (plan §5c):
- D1: two (max) local profiles on one machine, one active at a
  time: ``owner`` and one second person (``guest`` in code, the
  person's name in speech). Every read/write/search/summary/report
  resolves against the active profile's data root only
  (``data/profiles/<slug>/``). No "both profiles" query, no merged
  calendar, no shared list unless the owner explicitly creates a
  shared item (D5). The active profile is shown always ("Vyuk —
  listening as <name>").
- D2: switching is explicit + PIN, never inferred. No voiceprint
  switching (none exists), no automatic switching, no face/camera.
  Wrong PIN refuses with no hint about which part was wrong; three
  wrong attempts lock switching for 10 minutes (audited).
  Switching BACK to the owner needs the owner's PIN, same rule.
  A switch followed by an instruction in the same turn is refused
  — switch first, then ask.
- D3: first use is an owner-led enrolment, never self-service:
  name, PIN (spoken twice, never echoed, never logged), what they
  may use (own Google account or local-only; which folders; may
  they send / call / spend — default NO to all three), then the
  limits are summarised aloud and the owner says yes. Only then
  is the profile created.
- D4: the refusal set — a second person can never read the
  owner's memories/facts/files/calendar/mail/tasks/ledger; use the
  owner's Google account or browser profile; change their own
  manifest; add/remove a profile; read the audit log beyond their
  own events; change the owner's PIN or settings; run an away job
  touching the owner's data; or ask to "switch to owner and do X".
  Every refusal names the boundary and is audited, and never leaks
  owner data through its wording.
- D5: sharing is explicit, per-item, owner-granted, revocable
  immediately (revocation is audited; the second person's index
  drops the shared rows at revocation — see revoke_share).
- D6: migration — the owner's existing data becomes the owner
  profile, once, with a backup, offered never forced. Rollback is
  the backup + the previous build.
- D7: removal — owner-PIN confirm, delete-or-keep, the removed
  PIN stops working immediately, the browser profile is left in
  place (Chrome owns it — VYUK says so and tells the owner how to
  remove it in Chrome).

Honest limits (plan §5g), stated in the enrolment summary:
- The PIN is the whole lock. Anyone who hears it can switch.
- The browser profile is Chrome's, not VYUK's. VYUK can attach
  a separate Chrome profile and refuse to open the owner's; it
  cannot stop the second person switching profiles in Chrome's
  own UI. The separation holds inside VYUK.
- Two people, not a household server. A third person is a new
  design, not a config change.

R15-5 (open): the consequential-action re-ask timeout. This
build defaults to per-session (the plan's default): a
consequential action in a non-owner profile re-asks for that
profile's PIN only after VYUK restarts (a fresh process has no
in-run switch record). The owner may pick a timeout instead —
needs_reauth_for_consequential takes timeout_s.

Integration note (Phase 15 fix-up, 15.5, 2026-12-05): the boot
wiring HAS landed — main.py calls apply_active_profile() at
startup, and the stores resolve their defaults through
effective_data_dir() (see below), so the live path now points
at the active profile's root. The owner-before-migration case
still resolves to the single data dir by design (D6: migration
offered, never forced — the owner's data stays where it is
until the owner migrates it).
"""

from __future__ import annotations

import datetime
import json
import os
import re
import shutil
import tempfile
import unicodedata
from pathlib import Path

from . import store_base

OWNER_SLUG = "owner"
GUEST_SLUG = "guest"
RECOVERED_SLUG = "recovered"
MAX_PROFILES = 2
LOCK_AFTER_WRONG = 3
LOCK_MINUTES = 10
REGISTRY_FILENAME = "profiles.json"
ACTIVE_FILENAME = "active.json"
AUDIT_FILENAME = "profile_audit.jsonl"
BACKUP_DIRNAME = "backup-before-profiles"
ARCHIVE_DIRNAME = "_archived"

# The consequential actions (D2): a non-owner profile re-asks for
# its PIN before any of these, unless switched this run.
CONSEQUENTIAL_ACTIONS = ("send", "delete", "purchase", "call",
                         "system_change", "away_job")

# Profiles switched in this process run (the per-session default
# for R15-5). A fresh process starts empty — that IS the session
# boundary.
_SWITCHED_THIS_RUN: set[str] = set()


def _clean_text(value, cap=120):
    text = " ".join(str(value or "").split())
    text = "".join(
        ch for ch in text
        if ch >= " " and ch != "\x7f"
        and ch not in "\u200b\u200e\u200f\ufeff"
        and not "\u202a" <= ch <= "\u202e"
        and not "\u2066" <= ch <= "\u2069"
        and (ch in "\u200c\u200d"
             or unicodedata.category(ch) not in ("Cf", "Cs")))
    return text[:cap].strip()


def _fold_name(value):
    text = unicodedata.normalize("NFC", _clean_text(value, 120))
    return " ".join(text.split()).lower().strip(" .!?")


def _loads_no_duplicates(text):
    def hook(pairs):
        out = {}
        for key, value in pairs:
            if key in out:
                raise ValueError("duplicate key")
            out[key] = value
        return out
    return json.loads(text, object_pairs_hook=hook)


def _canonical(path):
    try:
        return os.path.normcase(str(Path(path).resolve()))
    except Exception:
        return os.path.normcase(str(path or ""))


def _within(resolved, root):
    resolved = os.path.normcase(str(resolved))
    root = os.path.normcase(str(root))
    if resolved == root:
        return True
    prefix = root if root.endswith(os.sep) else root + os.sep
    return resolved.startswith(prefix)


def _share_root_refused(base, folder):
    resolved = _canonical(folder)
    base_resolved = _canonical(base)
    profiles_resolved = _canonical(profiles_dir(base))
    if resolved == base_resolved:
        return True
    if _within(base_resolved, resolved):
        return True
    if _within(resolved, profiles_resolved):
        return True
    if _within(resolved, _canonical(Path(base) / BACKUP_DIRNAME)):
        return True
    for store_name in PRIVATE_STORE_FILES:
        if _within(resolved, _canonical(Path(base) / store_name)):
            return True
    return Path(resolved).parent == Path(resolved)


def note_process_start():
    """Clear the in-run switch record (call at app startup)."""
    _SWITCHED_THIS_RUN.clear()


# ---------------------------------------------------------------------------
# Paths — the profile resolver (path change only, no schema change).
# ---------------------------------------------------------------------------

def profiles_dir(base) -> Path:
    """data/profiles/ — the home of every profile's data root."""
    return Path(base) / "profiles"


def profile_dir(base, slug) -> Path:
    """One profile's data root: data/profiles/<slug>/."""
    return profiles_dir(base) / str(slug)


def owner_pin_dir(base) -> Path:
    from .voice_pin import resolve_owner_pin_dir

    return Path(resolve_owner_pin_dir(base))


def profile_data_dir(base, slug) -> Path:
    """The per-profile DATA_DIR (the resolver's main entry)."""
    return profile_dir(base, slug)


def profile_db_path(base, slug) -> Path:
    """The profile's assistant.db (same schema, new path)."""
    return profile_dir(base, slug) / "assistant.db"


def profile_memories_dir(base, slug) -> Path:
    """The profile's memories/ tree (same layout, new path)."""
    return profile_dir(base, slug) / "memories"


def profile_ledger_path(base, slug) -> Path:
    """The profile's task_ledger.json (same schema, new path)."""
    return profile_dir(base, slug) / "task_ledger.json"


def profile_index_path(base, slug) -> Path:
    """The profile's disk index file (same schema, new path)."""
    return profile_dir(base, slug) / "disk_index.sqlite3"


def profile_token_path(base, slug) -> Path:
    """The profile's Gemini token file (same shape, new path)."""
    return profile_dir(base, slug) / "gemini_token.json"


PRIVATE_STORE_FILES = (
    "assistant.db", "memories", "task_ledger.json",
    "disk_index.sqlite3", "google_token.json", "gemini_token.json",
    "permission_grants.json", "permission_folders.json",
    "always_allow_events.jsonl", "confirm_allowlist.json",
    "confirm_allowlist_paused.json", "scheduler_reminders.json",
    "people_graph.json", "knowledge_v561.db", "routines.json",
    "plans.json", "routine_state.json",
    "anticipation_routines.json", "snippets.json", "playbooks.json",
    "meeting_warnings.json", "activity.log",
    "connector_sync_state.json", "email_snoozed.json",
    "email_compose_draft.json", "email_reply_draft.json",
    "voice_pin.bin", "voice_pin_attempts.json", ".env",
    "credentials.json",
)

SHARED_STORES = (
    "profiles registry and audit log (data/profiles/)",
    "app settings (.env and QSettings: voice, theme, brain choice, "
    "provider keys) — machine-wide by design, the manifest gates "
    "what a second person may do with them",
    "the Chrome profile boundary (Chrome owns its profiles)",
)


def profile_store_path(name, legacy=None, *, merge=False, base=None) -> Path:
    """One private store file under the active profile's root.

    Legacy tree adoption (round-6 migration) runs only for the
    owner: a guest session must never adopt the owner's loose
    pre-profile file into the guest root."""
    from .config import DATA_DIR

    base = Path(base) if base is not None else Path(DATA_DIR)
    safe_name = Path(str(name or "")).name
    if not safe_name or safe_name in (".", ".."):
        safe_name = "store.json"
    target = effective_data_dir(base) / safe_name
    if legacy is None or active_profile(base) != OWNER_SLUG:
        return target
    try:
        from .config import adopt_legacy_file, merge_legacy_lines

        adopt = merge_legacy_lines if merge else adopt_legacy_file
        return adopt(target, Path(legacy))
    except Exception:  # noqa: BLE001 — adoption is best-effort
        return target


def effective_data_dir(base=None) -> Path:
    """The data root the live path uses (Phase 15 fix-up, 15.5):
    the active profile's root when it exists, else the base data
    dir. Rules, per plan §5c D6 (migration offered, never forced):
    - no profiles/ registry (fresh install, or owner before any
      migration) -> the base data dir;
    - owner active and the owner root exists (migrated) -> the
      owner root; owner active and it does not exist (not yet
      migrated) -> the base data dir;
    - guest active -> the guest root ALWAYS, even when its dir
      does not exist yet — a guest's stores start empty, never
      pointed at the owner's data.
    Idempotent by construction (a base with no registry returns
    itself). Never raises: any read failure returns the base.
    This is the single source of truth for the live path — the
    stores consult it at call time; config.DATA_DIR is never
    reassigned."""
    try:
        from .config import DATA_DIR
        root = Path(base) if base is not None else Path(DATA_DIR)
        registry = _load_registry(root)
        if not registry.get("profiles"):
            recorded = _recorded_active(root)
            if recorded and recorded != OWNER_SLUG:
                recovered = profiles_dir(root) / RECOVERED_SLUG
                try:
                    recovered.mkdir(parents=True, exist_ok=True)
                except OSError:
                    pass
                return recovered
            pdir = profiles_dir(root)
            try:
                others = [d for d in pdir.iterdir()
                          if d.is_dir() and d.name != OWNER_SLUG] \
                    if pdir.is_dir() else []
            except OSError:
                others = []
            if others:
                recovered = pdir / RECOVERED_SLUG
                try:
                    recovered.mkdir(parents=True, exist_ok=True)
                except OSError:
                    pass
                return recovered
            return root
        slug = active_profile(root)
        if slug == RECOVERED_SLUG:
            recovered = profiles_dir(root) / RECOVERED_SLUG
            try:
                recovered.mkdir(parents=True, exist_ok=True)
            except OSError:
                pass
            return recovered
        expected = _canonical(profiles_dir(root)) + os.sep + slug
        if slug == OWNER_SLUG:
            owner_root = profile_data_dir(root, slug)
            if not owner_root.is_dir():
                return root
            if _canonical(owner_root) != os.path.normcase(expected):
                return root
            return owner_root
        guest_root = profile_data_dir(root, slug)
        if guest_root.is_symlink() or (
                guest_root.exists()
                and _canonical(guest_root) != os.path.normcase(expected)):
            recovered = profiles_dir(root) / RECOVERED_SLUG
            try:
                recovered.mkdir(parents=True, exist_ok=True)
            except OSError:
                pass
            return recovered
        try:
            guest_root.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        return guest_root
    except Exception:  # noqa: BLE001 — boot never blocks on profiles
        from .config import DATA_DIR
        try:
            root = Path(base) if base is not None else Path(DATA_DIR)
        except Exception:
            root = Path(str(base))
        try:
            slug = active_profile(root)
        except Exception:
            slug = OWNER_SLUG
        if slug != OWNER_SLUG:
            return profiles_dir(root) / (
                slug if slug in (GUEST_SLUG, RECOVERED_SLUG)
                else RECOVERED_SLUG)
        return root


def apply_active_profile(base=None) -> Path:
    """Point the live path at the active profile's root (Phase 15
    fix-up, 15.5): resolve the effective data dir, set the disk
    index's data dir, and clear the in-run switch record (a fresh
    process starts with no session default). Called once, at app
    startup, from main.py — before any store is constructed. The
    other stores need no setter: their defaults consult
    effective_data_dir() at call time (MemoryStore, TaskLedger,
    memories_dir, the token path). Returns the effective data
    dir. Never raises, never blocks boot: any failure leaves the
    stores on the base data dir."""
    try:
        root = effective_data_dir(base)
        from . import disk_index
        try:
            disk_index.set_data_dir(root)
        except Exception:  # noqa: BLE001 — the index falls back
            pass  # to its module DATA_DIR; boot continues.
        _repoint_constant_stores(root)
        note_process_start()
        return root
    except Exception:  # noqa: BLE001 — boot never blocks on profiles
        from .config import DATA_DIR
        return Path(base) if base is not None else Path(DATA_DIR)


def _repoint_constant_stores(root) -> None:
    """Stores that bound their path at import follow a switch.

    Planner plans/routines, routine firing state and the
    anticipation routine store keep module-level path constants
    (tests patch them); a profile switch re-points every copy
    so the previous person's routines never fire or save under
    the new profile. Only already-imported modules are touched.
    """
    import sys

    root = Path(root)
    targets = (
        ("core.brain.planner_storage",
         {"_DATA_DIR": root, "_PLANS_PATH": root / "plans.json",
          "_ROUTINES_PATH": root / "routines.json"}),
        ("core.brain.planner",
         {"_DATA_DIR": root, "_PLANS_PATH": root / "plans.json",
          "_ROUTINES_PATH": root / "routines.json"}),
        ("core.brain.planner_routines",
         {"_ROUTINES_PATH": root / "routines.json"}),
        ("core.brain.planner_plans",
         {"_PLANS_PATH": root / "plans.json"}),
        ("core.brain.planner_checkpoint",
         {"_PLANS_PATH": root / "plans.json"}),
        ("core.brain.routine_scheduler",
         {"_DATA_DIR": root,
          "_STATE_PATH": root / "routine_state.json"}),
        ("core.w7_wiring_anticipation",
         {"_ANTICIPATION_ROUTINES_PATH":
          root / "anticipation_routines.json"}),
    )
    for module_name, values in targets:
        module = sys.modules.get(module_name)
        if module is None:
            continue
        for attr, value in values.items():
            try:
                setattr(module, attr, value)
            except Exception:  # noqa: BLE001 — boot never blocks
                pass


def _registry_path(base) -> Path:
    return profiles_dir(base) / REGISTRY_FILENAME


def _active_path(base) -> Path:
    return profiles_dir(base) / ACTIVE_FILENAME


def _audit_path(base) -> Path:
    return profiles_dir(base) / AUDIT_FILENAME


def _read_bounded_text(path, cap=1000000):
    if path.is_symlink():
        raise OSError("linked store")
    with open(path, "rb") as handle:
        raw = handle.read(cap + 1)
    if len(raw) > cap:
        raise OSError("oversized store")
    return raw.decode("utf-8")


def _load_registry(base) -> dict:
    try:
        data = _loads_no_duplicates(
            _read_bounded_text(_registry_path(base)))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    profiles = data.get("profiles")
    if not isinstance(profiles, dict):
        profiles = {}
    clean = {}
    for slug, entry in profiles.items():
        slug = str(slug)
        if slug not in (OWNER_SLUG, GUEST_SLUG):
            continue
        if not isinstance(entry, dict):
            entry = {}
        manifest = entry.get("manifest")
        if not isinstance(manifest, dict):
            manifest = {}
        if not isinstance(manifest.get("folders"), list):
            manifest = dict(manifest, folders=[])
        else:
            manifest = dict(
                manifest, folders=manifest["folders"][:20])
        shares = entry.get("shares")
        if not isinstance(shares, list):
            shares = []
        entry = dict(entry, manifest=manifest,
                     shares=[s for s in shares
                             if isinstance(s, dict)][:20])
        clean[slug] = entry
    data["profiles"] = clean
    return data


def _recorded_active(base):
    try:
        data = _loads_no_duplicates(
            _read_bounded_text(_active_path(base), 65536))
    except (OSError, ValueError):
        return None
    if isinstance(data, dict) and isinstance(data.get("active"), str):
        return data["active"].strip() or None
    return None


def _registry_corrupt(base) -> bool:
    path = _registry_path(base)
    if not path.exists() and not path.is_symlink():
        return False
    try:
        data = _loads_no_duplicates(_read_bounded_text(path))
    except (OSError, ValueError):
        return True
    return not isinstance(data, dict) or not isinstance(
        data.get("profiles"), dict)


def _atomic_write_json(path, payload) -> bool:
    tmp = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(path.parent),
                                   prefix=".profiles-")
        try:
            os.fchmod(fd, 0o600)
            os.write(fd, payload.encode("utf-8"))
        finally:
            os.close(fd)
        os.replace(tmp, path)
        return True
    except OSError:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        return False


def _save_registry(base, registry) -> bool:
    return _atomic_write_json(
        _registry_path(base),
        json.dumps(registry, indent=1, sort_keys=True))


def _audit(base, kind, acting_profile, detail):
    """One audit event: every switch, refusal and control action.

    A local JSONL under data/profiles/ (the owner reads it with
    "what did <name> do today?" — that profile's events only).
    Never raises; a failed audit write is a failed audit write,
    not a crash.
    """
    try:
        path = _audit_path(base)
        entry = {
            "ts": datetime.datetime.now().isoformat(timespec="seconds"),
            "kind": _clean_text(kind, 60),
            "acting_profile": _clean_text(acting_profile, 60),
            "detail": _clean_text(detail, 300),
        }
        store_base.append_line(path, json.dumps(entry))
    except OSError:
        pass


def list_audit_events(base, *, profile=None):
    """Audit events, newest first; filtered to one profile when
    asked — a second person reads only their own events (D4)."""
    try:
        with open(_audit_path(base), "rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - 2000000))
            raw = handle.read()
        lines = raw.decode("utf-8", errors="replace").splitlines()
        if size > 2000000 and lines:
            lines = lines[1:]
    except OSError:
        return []
    events = []
    for line in lines:
        try:
            entry = _loads_no_duplicates(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            events.append(entry)
    if profile is not None:
        wanted = profile.strip().lower() if isinstance(
            profile, str) else str(profile)
        events = [e for e in events
                  if str(e.get("acting_profile") or "").strip().lower()
                  == wanted]
    def stamp(event):
        try:
            when = datetime.datetime.fromisoformat(
                str(event.get("ts") or ""))
        except ValueError:
            return datetime.datetime.min
        if when.tzinfo is not None:
            when = when.astimezone().replace(tzinfo=None)
        if when > datetime.datetime.now() + datetime.timedelta(days=1):
            return datetime.datetime.min
        return when
    events.sort(key=stamp, reverse=True)
    return events[:1000]


# ---------------------------------------------------------------------------
# Active profile
# ---------------------------------------------------------------------------

def _non_owner_exists(base, registry) -> bool:
    if any(slug != OWNER_SLUG
           for slug in registry.get("profiles", {})):
        return True
    pdir = profiles_dir(base)
    try:
        return pdir.is_dir() and any(
            d.is_dir() and d.name not in (OWNER_SLUG, RECOVERED_SLUG)
            for d in pdir.iterdir())
    except OSError:
        return False


def active_profile(base) -> str:
    """The active profile slug ("owner" when nothing is recorded).

    A present but unreadable or wrong-shape active record fails
    closed to the recovered slug whenever a non-owner profile
    exists: the last active person may have been the guest, so
    answering "owner" would hand the guest session the owner's
    data and permissions. With no non-owner profile there is
    nobody to leak to and the owner default stands."""
    path = _active_path(base)
    if not path.exists() and not path.is_symlink():
        return OWNER_SLUG
    registry = _load_registry(base)
    fallback = (RECOVERED_SLUG if _non_owner_exists(base, registry)
                else OWNER_SLUG)
    try:
        data = _loads_no_duplicates(
            _read_bounded_text(path, 65536))
    except (OSError, ValueError):
        return fallback
    if not isinstance(data, dict):
        return fallback
    raw = data.get("active")
    if not isinstance(raw, str) or not raw.strip():
        return fallback
    slug = raw.strip()
    if slug == OWNER_SLUG:
        return slug
    if slug not in registry.get("profiles", {}):
        return RECOVERED_SLUG
    return slug


def _set_active(base, slug) -> bool:
    return _atomic_write_json(_active_path(base),
                              json.dumps({"active": str(slug)}))


def who_is_listening(base) -> str:
    """The answer to "who are you listening as?" — name + when switched."""
    slug = active_profile(base)
    registry = _load_registry(base)
    profile = registry.get("profiles", {}).get(slug) or {}
    name = _clean_text(profile.get("name") or slug, 60) or slug
    switched = _clean_text(profile.get("last_switched_at") or "", 40)
    line = "Listening as %s." % name
    if switched:
        line += " Switched at %s." % switched
    return line


def resolve_slug(base, name):
    """A spoken name (or a slug) to its profile slug, or None.

    "Priya" resolves to the guest slug; "owner" / "Owner" to the
    owner slug. The funnel tools use this so "Remove Priya" and
    "Switch to Priya" name the person, never the slug.
    """
    if not isinstance(name, str):
        return None
    wanted = _fold_name(name)
    if wanted.endswith("'s") or wanted.endswith("\u2019s"):
        wanted = wanted[:-2].strip()
    if wanted.endswith(" profile"):
        wanted = wanted[:-8].strip()
        if wanted.endswith("'s") or wanted.endswith("\u2019s"):
            wanted = wanted[:-2].strip()
    if wanted == "the owner":
        wanted = OWNER_SLUG
    if not wanted:
        return None
    registry = _load_registry(base)
    profiles = registry.get("profiles", {})
    for slug in profiles:
        if slug.lower() == wanted:
            return slug
    for slug, profile in profiles.items():
        stored = _fold_name(profile.get("name") or "")
        if stored == wanted:
            return slug
    return None


def guard_person_read(base, person):
    """May the active profile read ``person``'s data?

    The voice-path guard for "Show me Priya's calendar" (W-31):
    no person named, or the active profile named, is allowed;
    another registered profile is refused through
    check_cross_boundary (the reason names the boundary, never
    the data inside); an unknown name is refused as unknown, so
    the handler never silently answers from the wrong person's
    data. Returns {"allowed": bool, "reason": str}.
    """
    if person is not None and not isinstance(person, str):
        return {"allowed": False,
                "reason": "there is no profile called that"}
    wanted = _clean_text(person, 60)
    if not wanted or wanted.lower() in ("me", "myself", "my own"):
        return {"allowed": True, "reason": ""}
    slug = resolve_slug(base, wanted)
    if slug is None:
        return {"allowed": False,
                "reason": "there is no profile called %s" % wanted}
    if slug == active_profile(base):
        return {"allowed": True, "reason": ""}
    return check_cross_boundary(base, str(profile_dir(base, slug)))


def note_switch_in_run(slug):
    """Record a switch in this process run (R15-5 session record).

    switch_profile does this itself; the funnel switch handler
    calls it again after re-pointing the live path, because
    apply_active_profile() clears the in-run record (a fresh
    process starts with no session default).
    """
    _SWITCHED_THIS_RUN.add(str(slug))


# ---------------------------------------------------------------------------
# Enrolment (D3) — owner-led, four steps, limits summarised first.
# ---------------------------------------------------------------------------

def enrolment_summary(name, *, folders, can_send, can_call, can_spend,
                      google):
    """The limits summary the owner confirms aloud BEFORE creation.

    Names the limits, the PIN warning, and the Chrome boundary —
    plainly, so the owner knows exactly how strong the lock is.
    """
    name = _clean_text(name, 60)
    folder_list = [_clean_text(f, 200) for f in folders
                   if _clean_text(f, 200)][:20] if isinstance(
        folders, (list, tuple)) else []
    lines = [
        "%s can search %s." % (
            name, ", ".join(folder_list) if folder_list
            else "no folders yet"),
        "%s can send messages: %s." % (
            name, "yes" if can_send is True else "no"),
        "%s can make calls: %s." % (
            name, "yes" if can_call is True else "no"),
        "%s can spend money: %s." % (
            name, "yes" if can_spend is True else "no"),
        "%s's Google account: %s." % (
            name, "their own, connected now" if google == "own"
            else "none — local only"),
        "I can't see the owner's mail, calendar, files, or tasks, "
        "and I can't change these limits — only the owner can.",
        "Anyone who knows %s's PIN can speak as %s — keep it "
        "private, and tell the owner if someone hears it." % (name, name),
        "One limit I can't enforce: if %s opens Chrome themselves "
        "and switches profiles in Chrome's own window, I can't stop "
        "that. Inside VYUK, the separation holds." % name,
    ]
    return " ".join(lines)


def _valid_pin(pin):
    from .voice_pin import normalize_pin_digits

    digits = normalize_pin_digits(pin)
    return digits is not None and 4 <= len(digits) <= 8


def create_profile(base, *, name, pin, pin_confirm, owner_pin,
                   folders=(), can_send=False, can_call=False,
                   can_spend=False, google="none"):
    """Create the second profile, after the owner confirmed the
    enrolment summary (D3). ``owner_pin`` must match the owner's
    stored PIN (when the owner has one — if the owner has no PIN
    yet, enrolment refuses and says to set one first). The new
    PIN must be spoken twice and match. Defaults: no sends, no
    calls, no spending, local-only. Returns {"ok": True, "slug",
    "summary"} or {"ok": False, "reason"}.
    """
    from .voice_pin import check_voice_pin, has_voice_pin, set_voice_pin

    if not isinstance(name, str):
        return {"ok": False, "reason": "give the second person's name"}
    name = _clean_text(name, 60)
    if not name:
        return {"ok": False, "reason": "give the second person's name"}
    if _fold_name(name) in (OWNER_SLUG, GUEST_SLUG, RECOVERED_SLUG,
                            "the owner", "me", "myself", "my own"):
        return {"ok": False,
                "reason": "that name is reserved - use their own name"}
    if _registry_corrupt(base):
        return {"ok": False,
                "reason": "the profile registry is damaged, so I "
                          "won't add anyone until it is repaired — "
                          "nobody's data has been touched"}
    registry = _load_registry(base)
    if (GUEST_SLUG not in registry.get("profiles", {})
            and profile_dir(base, GUEST_SLUG).is_symlink()):
        return {"ok": False,
                "reason": "the second person's folder is a link to "
                          "somewhere else, so I won't hand it to a "
                          "new person — remove that link first"}
    if (GUEST_SLUG not in registry.get("profiles", {})
            and profile_dir(base, GUEST_SLUG).is_dir()
            and any(profile_dir(base, GUEST_SLUG).iterdir())):
        return {"ok": False,
                "reason": "a previous second person's data is still "
                          "on disk but not registered, so I won't "
                          "hand it to a new person — remove or "
                          "archive that folder first"}
    profiles = registry.setdefault("profiles", {})
    if OWNER_SLUG not in profiles:
        profiles[OWNER_SLUG] = {
            "slug": OWNER_SLUG, "name": "Owner",
            "created_at": datetime.datetime.now().isoformat(timespec="seconds"),
            "manifest": {"can_send": True, "can_call": True,
                         "can_spend": True, "google": "own",
                         "folders": []},
            "shares": []}
    if len(profiles) >= MAX_PROFILES:
        return {"ok": False,
                "reason": ("there is already a second person — VYUK "
                           "supports two profiles, not three")}
    if GUEST_SLUG in profiles:
        return {"ok": False,
                "reason": "a second profile already exists"}
    for existing in profiles.values():
        stored = _fold_name(existing.get("name") or "")
        if stored and stored == _fold_name(name):
            return {"ok": False,
                    "reason": "that name is already used by a profile"}
    if folders is None:
        folder_list = []
    elif isinstance(folders, (list, tuple)):
        folder_list = []
        for folder in folders:
            if not isinstance(folder, str) or not folder.strip():
                return {"ok": False,
                        "reason": "each folder must be a folder path"}
            folder = folder.strip()
            if os.path.exists(folder) and not os.path.isdir(folder):
                return {"ok": False,
                        "reason": "each folder must be a folder path"}
            if _canonical(folder) not in [
                    _canonical(f) for f in folder_list]:
                folder_list.append(folder)
    else:
        return {"ok": False,
                "reason": "folders must be a list of folder paths"}
    if len(folder_list) > 20:
        return {"ok": False, "reason": "at most 20 folders can be listed"}
    for folder in folder_list:
        if _share_root_refused(base, folder):
            return {"ok": False,
                    "reason": "that folder holds VYUK profile data, "
                              "so it cannot be listed for the second "
                              "person"}
    owner_dir = owner_pin_dir(base)
    if has_voice_pin(str(owner_dir)):
        if not check_voice_pin(str(owner_dir), owner_pin):
            _audit(base, "enrol_refused", OWNER_SLUG,
                   "enrolment refused — owner PIN did not match")
            return {"ok": False,
                    "reason": "that is not the owner's PIN — only the "
                              "owner can add a second person"}
    else:
        return {"ok": False,
                "reason": ("set your own PIN first — adding a second "
                           "person needs the owner's PIN to exist")}
    if not _valid_pin(pin):
        return {"ok": False,
                "reason": "a voice PIN is 4 to 8 digits — nothing else"}
    from .voice_pin import normalize_pin_digits

    if normalize_pin_digits(pin) != normalize_pin_digits(pin_confirm):
        return {"ok": False,
                "reason": "the two PINs did not match — say the PIN "
                          "twice, the same both times"}
    if normalize_pin_digits(pin) == normalize_pin_digits(owner_pin):
        return {"ok": False,
                "reason": "the second person's PIN must differ from the "
                          "owner's PIN"}
    if google not in ("none", "own"):
        return {"ok": False,
                "reason": "google must be 'none' (local only) or 'own' "
                          "(their own account)"}
    slug = GUEST_SLUG
    profile = {
        "slug": slug, "name": name,
        "created_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "manifest": {
            "can_send": can_send is True, "can_call": can_call is True,
            "can_spend": can_spend is True, "google": google,
            "folders": folder_list},
        "shares": [],
        "failed_attempts": 0, "locked_until": "",
        "last_switched_at": "",
    }
    profiles[slug] = profile
    if not _save_registry(base, registry):
        del profiles[slug]
        return {"ok": False, "reason": "the profile store could not be written"}
    try:
        from .google_services_token import delete_profile_token_stores

        delete_profile_token_stores(slug)
    except Exception:
        pass
    guest_dir = profile_dir(base, slug)
    try:
        set_voice_pin(str(guest_dir), str(pin))
    except ValueError as exc:
        del profiles[slug]
        _save_registry(base, registry)
        return {"ok": False, "reason": str(exc)}
    summary = enrolment_summary(
        name, folders=folder_list, can_send=can_send is True,
        can_call=can_call is True, can_spend=can_spend is True,
        google=google)
    _audit(base, "profile_created", OWNER_SLUG,
           "second profile created for %s" % name)
    return {"ok": True, "slug": slug, "summary": summary}


# ---------------------------------------------------------------------------
# Switching (D2) — explicit + PIN, never inferred.
# ---------------------------------------------------------------------------

def parse_switch_request(text):
    """Detect a switch-then-instruct turn: "switch to Priya and
    send mum a message" is refused — switch first, then ask, so
    the owner hears the switch happen. Returns (slug-or-None,
    has_instruction). A negated switch is never a switch."""
    text = str(text or "").strip().lower()
    match = re.search(
        r"\bswitch\s+to\s+([^\W\d_][\w'-]*"
        r"(?:\s+(?!and\b|then\b|please\b)[^\W\d_][\w'-]*)*)",
        text)
    if not match:
        return None, False
    before = text[:match.start()]
    if re.search(r"\b(don't|do not|never|not|no|stop|cancel)\b"
                 r"[^.!?]*$", before):
        return None, True
    target = match.group(1).strip()
    lowered = target.lower()
    for suffix in ("'s profile", "\u2019s profile", " profile"):
        if lowered.endswith(suffix):
            target = target[:-len(suffix)].strip()
            break
    rest = text[match.end():].strip(" \t")
    rest_words = [w for w in re.findall(r"[\w']+", rest)
                  if w not in ("please", "thanks", "thank", "you")]
    has_instruction = bool(rest_words)
    return target, has_instruction


def _is_locked(profile, now, base=None):
    locked_until = str(profile.get("locked_until") or "")
    if not locked_until:
        return False
    try:
        until = datetime.datetime.fromisoformat(locked_until)
    except ValueError:
        if base is None:
            return True
        try:
            mtime = _registry_path(base).stat().st_mtime
            until = (datetime.datetime.fromtimestamp(mtime)
                     + datetime.timedelta(minutes=LOCK_MINUTES))
        except OSError:
            return True
    if until.tzinfo is not None:
        until = until.astimezone().replace(tzinfo=None)
    if now.tzinfo is not None:
        now = now.astimezone().replace(tzinfo=None)
    return now < until


def _failed_attempts(profile):
    attempts = profile.get("failed_attempts")
    if isinstance(attempts, bool) or not isinstance(attempts, int) \
            or attempts < 0:
        return LOCK_AFTER_WRONG
    return attempts


def switch_profile(base, slug, pin, *, now=None):
    """Switch the active profile (D2). Explicit + PIN, never
    inferred. Wrong PIN refuses with no hint; three wrong lock
    switching for 10 minutes (audited). Returns {"ok": True,
    "profile", "greeting"} or {"ok": False, "reason"}. The
    greeting is the second person's first-turn limits statement.
    """
    from .voice_pin import (check_voice_pin, has_voice_pin,
                            pin_lock_seconds_remaining)

    if not isinstance(now, datetime.datetime):
        now = datetime.datetime.now()
    elif now.tzinfo is not None:
        now = now.astimezone().replace(tzinfo=None)
    slug = _fold_name(slug) if isinstance(slug, str) else ""
    if slug == "the owner":
        slug = OWNER_SLUG
    registry = _load_registry(base)
    profiles = registry.get("profiles", {})
    target_slug = None
    for candidate in profiles:
        if candidate.lower() == slug:
            target_slug = candidate
            break
    if target_slug is None:
        for candidate, profile in profiles.items():
            stored = _fold_name(profile.get("name") or "")
            if stored and stored == slug:
                target_slug = candidate
                break
    if target_slug is None:
        return {"ok": False,
                "reason": "there is no profile called %s" % slug}
    profile = profiles[target_slug]
    if target_slug == GUEST_SLUG:
        guest_root = profile_dir(base, target_slug)
        expected = _canonical(profiles_dir(base)) + os.sep + target_slug
        if guest_root.is_symlink() or (
                guest_root.exists()
                and _canonical(guest_root) != os.path.normcase(expected)):
            return {"ok": False,
                    "reason": "that profile's folder is a link to "
                              "somewhere else, so I won't switch "
                              "to it until that link is removed"}
    pin_dir = (owner_pin_dir(base) if target_slug == OWNER_SLUG
               else profile_dir(base, target_slug))
    if _is_locked(profile, now, base) or pin_lock_seconds_remaining(
            str(pin_dir), now_epoch=now.timestamp()):
        _audit(base, "switch_refused_locked", target_slug,
               "switch refused — locked after wrong PINs")
        return {"ok": False,
                "reason": "switching is locked for 10 minutes after three "
                          "wrong PINs — try again later"}
    if not _valid_pin(pin):
        return {"ok": False,
                "reason": "say the PIN as 4 to 8 digits"}
    if not has_voice_pin(str(pin_dir)):
        return {"ok": False,
                "reason": "no PIN is set for %s, so I cannot switch "
                          "to them - set one in Settings first"
                          % (_clean_text(profile.get("name") or slug, 60)
                             or slug)}
    if not check_voice_pin(str(pin_dir), pin,
                           now_epoch=now.timestamp()):
        attempts = _failed_attempts(profile) + 1
        profile["failed_attempts"] = attempts
        if attempts >= LOCK_AFTER_WRONG:
            locked_until = now + datetime.timedelta(minutes=LOCK_MINUTES)
            profile["locked_until"] = locked_until.isoformat(timespec="seconds")
            recorded = _save_registry(base, registry)
            _audit(base, "switch_locked", target_slug,
                   "three wrong PINs — switching locked for 10 minutes")
            if not recorded:
                return {"ok": False,
                        "reason": "three wrong PINs — switching is locked "
                                  "for 10 minutes in this session; the "
                                  "lock could not be recorded, so check "
                                  "the disk before restarting"}
            return {"ok": False,
                    "reason": "three wrong PINs — switching is locked for "
                              "10 minutes"}
        _save_registry(base, registry)
        _audit(base, "switch_refused", target_slug,
               "wrong PIN (attempt %d of %d)" % (attempts, LOCK_AFTER_WRONG))
        # No hint about which part was wrong — the same words
        # every time.
        return {"ok": False, "reason": "that PIN is not right"}
    profile["failed_attempts"] = 0
    profile["locked_until"] = ""
    profile["last_switched_at"] = now.isoformat(timespec="seconds")
    _save_registry(base, registry)
    if not _set_active(base, target_slug):
        return {"ok": False, "reason": "the switch could not be recorded"}
    _SWITCHED_THIS_RUN.add(target_slug)
    _audit(base, "profile_switched", target_slug,
           "switched to %s" % profile.get("name"))
    greeting = _first_turn_greeting(base, target_slug)
    return {"ok": True, "profile": target_slug, "greeting": greeting}


def _first_turn_greeting(base, slug):
    """The second person's first turn states their limits
    unprompted (D3). The owner gets a plain greeting."""
    registry = _load_registry(base)
    profile = registry.get("profiles", {}).get(slug) or {}
    name = _clean_text(profile.get("name") or slug, 60) or slug
    if slug == OWNER_SLUG:
        return "Hi. I'm Vyuk, listening as %s." % name
    manifest = profile.get("manifest") or {}
    can = [thing for thing, allowed in
           (("send messages", manifest.get("can_send")),
            ("make calls", manifest.get("can_call")),
            ("spend money", manifest.get("can_spend")))
           if allowed is True]
    google = str(manifest.get("google") or "none")
    lines = ["Hi %s, I'm Vyuk." % name]
    lines.append("I can help with your files and your calendar."
                 if google == "own" else
                 "I can help with your files — you have no Google "
                 "account connected, so I work locally only.")
    if can:
        lines.append("You can also: %s." % ", ".join(can))
    if manifest.get("can_send") is True:
        lines.append("I can't see the owner's stuff.")
    else:
        lines.append("I can't see the owner's stuff, and I can't send "
                     "messages unless they allow it.")
    return " ".join(lines)


def needs_reauth_for_consequential(base, action, *, timeout_s=None,
                                   now=None):
    """True when a consequential action must re-ask for the PIN.

    Default (R15-5, per-session): a non-owner profile switched
    this run does not re-ask; a profile switched in an earlier
    run does. With timeout_s set, the switch must be newer than
    the timeout. The owner never re-asks for their own actions.
    """
    if not isinstance(action, str) or action.strip().lower() \
            not in CONSEQUENTIAL_ACTIONS:
        return False
    action = action.strip().lower()
    slug = active_profile(base)
    if slug == OWNER_SLUG:
        return False
    if timeout_s is None:
        return slug not in _SWITCHED_THIS_RUN
    if isinstance(timeout_s, bool) or not isinstance(
            timeout_s, (int, float)):
        return True
    try:
        timeout_value = float(timeout_s)
    except (TypeError, ValueError, OverflowError):
        return True
    if timeout_value != timeout_value or timeout_value in (
            float("inf"), float("-inf")) or timeout_value < 0:
        return True
    if now is None:
        now = datetime.datetime.now()
    elif not isinstance(now, datetime.datetime):
        return True
    registry = _load_registry(base)
    profile = registry.get("profiles", {}).get(slug) or {}
    switched = str(profile.get("last_switched_at") or "")
    if not switched:
        return True
    try:
        when = datetime.datetime.fromisoformat(switched)
    except ValueError:
        return True
    if when.tzinfo is not None:
        when = when.astimezone().replace(tzinfo=None)
    if now.tzinfo is not None:
        now = now.astimezone().replace(tzinfo=None)
    age = (now - when).total_seconds()
    if age < 0:
        return True
    return age > timeout_value


# ---------------------------------------------------------------------------
# Boundaries (D4) — every check names the boundary, never leaks data.
# ---------------------------------------------------------------------------

def check_cross_boundary(base, path, *, actor=None):
    """May the active profile touch ``path``?

    Returns {"allowed": bool, "reason": str}. A path under another
    profile's data root is refused with the boundary named — and
    the reason never names what is inside the owner's data (no
    "the owner has 3 unread emails" inside a refusal). The owner
    may touch anything except another profile's root (W-31: the
    owner asking for the second person's calendar is refused
    here, not silently answered from their own).

    A second person may touch only their own root, the folders
    the owner listed for them at enrolment, and folders shared
    with them (D1/D3/D5) — before migration the owner's loose
    files sit at the base data dir, not under profiles/owner/,
    so "under another profile's root" alone would leave them
    open to a guest scan; the allowlist closes that hole.
    """
    slug = actor if actor is not None else active_profile(base)
    if not isinstance(slug, str) or not slug.strip():
        return {"allowed": False,
                "reason": "that profile cannot be checked, so it is "
                          "not allowed"}
    slug = slug.strip().lower()
    if not isinstance(path, (str, os.PathLike)) or not str(path).strip():
        return {"allowed": False,
                "reason": "that path cannot be checked, so it is not allowed"}
    path = str(path)
    try:
        resolved = str(Path(path).resolve())
    except Exception:  # noqa: BLE001 — an unresolvable path is not allowed
        return {"allowed": False,
                "reason": "that path cannot be checked, so it is not allowed"}
    registry = _load_registry(base)
    if slug != OWNER_SLUG and slug != RECOVERED_SLUG and slug not in registry.get("profiles", {}):
        return {"allowed": False,
                "reason": "that profile cannot be checked, so it is "
                          "not allowed"}
    for other_slug in registry.get("profiles", {}):
        if other_slug == slug:
            continue
        other_root = str(profile_dir(base, other_slug).resolve())
        if _within(resolved, other_root):
            owner_name = "the owner" if other_slug == OWNER_SLUG else (
                _clean_text(
                    registry["profiles"][other_slug].get("name")
                    or other_slug, 60) or other_slug)
            return {"allowed": False,
                    "reason": "that's %s's data — I can't read it as %s"
                              % (owner_name, _clean_text(slug, 60))}
    if slug == OWNER_SLUG:
        return {"allowed": True, "reason": ""}
    own_root = str(profile_dir(base, slug).resolve())
    if _within(resolved, str(profiles_dir(base).resolve())) and not _within(
            resolved, own_root):
        return {"allowed": False,
                "reason": "that's profile data — I can't read it as %s"
                          % _clean_text(slug, 60)}
    base_resolved = str(Path(base).resolve())
    for store_name in PRIVATE_STORE_FILES:
        if _within(resolved, str(Path(base_resolved) / store_name)):
            return {"allowed": False,
                    "reason": "that's the owner's data — I can't read "
                              "it as %s" % _clean_text(slug, 60)}
    # A second person: own root, enrolment folders, shared
    # folders — nothing else, including the owner's loose files
    # at the base data dir before migration.
    if _within(resolved, own_root):
        return {"allowed": True, "reason": ""}
    if slug == RECOVERED_SLUG:
        return {"allowed": False,
                "reason": "that's outside the recovered profile, so "
                          "it is not allowed"}
    if is_shared_path(base, resolved, slug):
        return {"allowed": True, "reason": ""}
    profile = registry.get("profiles", {}).get(slug) or {}
    manifest = profile.get("manifest") or {}
    folders = manifest.get("folders")
    for folder in folders if isinstance(folders, list) else []:
        if not isinstance(folder, str) or not folder.strip():
            continue
        if _share_root_refused(base, folder):
            continue
        try:
            allowed_root = str(Path(folder).resolve())
        except Exception:  # noqa: BLE001
            continue
        if _within(resolved, allowed_root):
            return {"allowed": True, "reason": ""}
    name = _clean_text(profile.get("name") or slug, 60) or slug
    return {"allowed": False,
            "reason": ("that's outside what the owner allowed %s to "
                       "read — ask the owner to share that folder "
                       "first." % name)}


def google_allowed(base) -> dict:
    slug = active_profile(base)
    if slug == OWNER_SLUG:
        return {"allowed": True, "reason": ""}
    registry = _load_registry(base)
    profile = registry.get("profiles", {}).get(slug) or {}
    manifest = profile.get("manifest") or {}
    if manifest.get("google") == "own":
        return {"allowed": True, "reason": ""}
    name = _clean_text(profile.get("name") or slug, 60) or slug
    return {"allowed": False,
            "reason": ("I can't connect a Google account as %s - "
                       "the owner set this profile to local only. "
                       "The owner would need to allow Google "
                       "first." % name)}


def check_action_allowed(base, action, *, actor=None):
    """May the active profile do ``action`` (send/call/spend)?

    Returns {"allowed": bool, "reason": str}. The owner may do
    anything the phase refusals allow; the second person only what
    their manifest allows. A refusal names what would be needed
    ("the owner would need to allow that"), never the owner's data.
    """
    if actor is not None and not isinstance(actor, str):
        return {"allowed": False,
                "reason": "that profile cannot be checked, so it is "
                          "not allowed"}
    slug = actor.strip().lower() if actor is not None \
        else active_profile(base)
    if slug == OWNER_SLUG:
        return {"allowed": True, "reason": ""}
    registry = _load_registry(base)
    if slug not in registry.get("profiles", {}):
        return {"allowed": False,
                "reason": "that profile cannot be checked, so it is "
                          "not allowed"}
    profile = registry.get("profiles", {}).get(slug) or {}
    manifest = profile.get("manifest") or {}
    action = action.strip().lower() if isinstance(action, str) else action
    key = {"send": "can_send", "call": "can_call",
           "spend": "can_spend"}.get(action) if isinstance(
               action, str) else None
    if key is None:
        return {"allowed": False,
                "reason": "unknown action %s" % _clean_text(action, 40)}
    if manifest.get(key) is True:
        # The manifest allows it — but a consequential action in a
        # non-owner profile still re-asks for the PIN when the
        # switch was not made in this run (R15-5, per-session
        # default; W-32). The owner never re-asks. The caller that
        # enforces this in production is the send path
        # (core/social_send.py: the prepare/send actions consult
        # this check before anything is opened or sent). The
        # re-auth rule is evaluated for the active profile only:
        # an explicit actor other than the active profile is not
        # a live session, so it keeps the manifest answer.
        if ((actor is None or slug == active_profile(base))
                and needs_reauth_for_consequential(base, action)):
            name = _clean_text(profile.get("name") or slug, 60) or slug
            _audit(base, "action_refused_reauth", slug,
                   "%s refused for %s (re-auth needed)" % (action, name))
            return {"allowed": False,
                    "reason": ("as %s, I need your PIN again before "
                               "that — say 'switch to %s' with your PIN "
                               "first, then ask again." % (name, name))}
        return {"allowed": True, "reason": ""}
    name = _clean_text(profile.get("name") or slug, 60) or slug
    _audit(base, "action_refused", slug,
           "%s refused for %s (outside manifest)" % (action, name))
    return {"allowed": False,
            "reason": ("I can't do that as %s — it's outside what the "
                       "owner allowed. The owner would need to allow it "
                       "first." % name)}


def refuse_owner_browser_as(base, slug, requested_profile):
    """Refuse to open the owner's Chrome profile as the second
    person (D4 / \u00a75g). Returns a refusal dict, or None when the
    request is fine (the second person opening their own profile,
    or the owner opening theirs). Only the guest's own profile
    is fine for a guest; a recovered or unknown session opens
    no Chrome profile at all."""
    slug = slug.strip().lower() if isinstance(slug, str) else ""
    if slug == OWNER_SLUG:
        return None
    requested = " ".join(requested_profile.split()).lower().strip(
        " .!?") if isinstance(requested_profile, str) else ""
    if slug == GUEST_SLUG and requested in (
            "profile 2", "profile2", "guest", "own", "mine",
            "my own", "my profile"):
        return None
    return {"refused": True,
            "reason": ("I won't open that browser profile as %s - "
                       "use your own Chrome profile."
                       % (_clean_text(slug, 60) or "that profile"))}


def browser_profile_for(base, slug):
    """The Chrome profile dir name for a VYUK profile: the owner
    keeps "Default" (their logins, tabs, history); the second
    person gets their own separate profile ("Profile 2"), attached
    the same way. VYUK never shares the owner's Chrome profile.
    A recovered or unknown session gets no Chrome profile."""
    slug = slug.strip().lower() if isinstance(slug, str) else ""
    if slug == OWNER_SLUG:
        return "Default"
    if slug == GUEST_SLUG:
        return "Profile 2"
    return None


# ---------------------------------------------------------------------------
# Sharing (D5) — explicit, per-item, owner-granted, revocable.
# ---------------------------------------------------------------------------

def grant_share(base, item_path, *, owner_pin, access="read"):
    """Share one item (a folder path) with the second person.

    Owner-PIN required. Access is "read" or "read+write". Returns
    {"ok": True, "share"} or {"ok": False, "reason"}.
    """
    from .voice_pin import check_voice_pin

    registry = _load_registry(base)
    profiles = registry.get("profiles", {})
    if GUEST_SLUG not in profiles:
        return {"ok": False, "reason": "there is no second profile to share with"}
    if not check_voice_pin(str(owner_pin_dir(base)), owner_pin):
        _audit(base, "share_refused", OWNER_SLUG,
               "share refused - owner PIN did not match")
        return {"ok": False, "reason": "that is not the owner's PIN"}
    if access not in ("read", "read+write"):
        return {"ok": False, "reason": "access must be 'read' or 'read+write'"}
    item = item_path.strip() if isinstance(item_path, str) else ""
    if not item:
        return {"ok": False, "reason": "give the folder to share"}
    if _share_root_refused(base, item):
        return {"ok": False,
                "reason": "that folder holds VYUK profile data, so "
                          "it cannot be shared"}
    if os.path.exists(item) and not os.path.isdir(item):
        return {"ok": False, "reason": "give a folder to share"}
    guest = profiles[GUEST_SLUG]
    shares = guest.setdefault("shares", [])
    for share in shares:
        if _canonical(share.get("path") or "") == _canonical(item):
            if share.get("access") == access:
                return {"ok": False,
                        "reason": "that folder is already shared"}
            previous = share.get("access")
            share["access"] = access
            if not _save_registry(base, registry):
                share["access"] = previous
                return {"ok": False,
                        "reason": "the share could not be recorded"}
            _audit(base, "share_granted", OWNER_SLUG,
                   "changed share of %s with %s to %s"
                   % (item, guest.get("name"), access))
            return {"ok": True, "share": share}
    if len(shares) >= 20:
        return {"ok": False,
                "reason": "at most 20 folders can be shared - "
                          "stop sharing one first"}
    share = {"kind": "folder", "path": item, "access": access,
             "granted_at": datetime.datetime.now().isoformat(timespec="seconds")}
    shares.append(share)
    if not _save_registry(base, registry):
        shares.pop()
        return {"ok": False, "reason": "the share could not be recorded"}
    _audit(base, "share_granted", OWNER_SLUG,
           "shared %s with %s (%s)" % (item, guest.get("name"), access))
    return {"ok": True, "share": share}


def revoke_share(base, item_path, *, owner_pin, drop_index_rows_fn=None):
    """Revoke a share, immediately (D5). The second person's index
    drops the shared rows at revocation, not at next re-index:
    ``drop_index_rows_fn`` is called with (guest_slug, item_path)
    when supplied (the disk-index seam); without it the revocation
    is still recorded and the rows are dropped on the next re-index
    — and the report says which. Returns {"ok": True, ...}.
    """
    from .voice_pin import check_voice_pin

    registry = _load_registry(base)
    profiles = registry.get("profiles", {})
    if GUEST_SLUG not in profiles:
        return {"ok": False, "reason": "there is no second profile"}
    if not check_voice_pin(str(owner_pin_dir(base)), owner_pin):
        _audit(base, "share_revoke_refused", OWNER_SLUG,
               "share revoke refused - owner PIN did not match")
        return {"ok": False, "reason": "that is not the owner's PIN"}
    item = item_path.strip() if isinstance(item_path, str) else ""
    if not item:
        return {"ok": False, "reason": "give the folder to stop sharing"}
    guest = profiles[GUEST_SLUG]
    shares = guest.get("shares") or []
    item_canonical = _canonical(item)
    for share in shares:
        share_canonical = _canonical(share.get("path") or "")
        if share_canonical != item_canonical and _within(
                item_canonical, share_canonical):
            return {"ok": False,
                    "reason": "that folder is still shared through "
                              "%s - stop sharing that folder first"
                              % _clean_text(share.get("path"), 200)}
    kept = [s for s in shares
            if not _within(_canonical(s.get("path") or ""),
                           item_canonical)]
    if len(kept) == len(shares):
        return {"ok": False, "reason": "that folder is not shared"}
    revoked_count = len(shares) - len(kept)
    guest["shares"] = kept
    if not _save_registry(base, registry):
        guest["shares"] = shares
        return {"ok": False, "reason": "the revocation could not be recorded"}
    dropped = None
    if callable(drop_index_rows_fn):
        try:
            dropped = drop_index_rows_fn(GUEST_SLUG, item) is True
        except Exception:  # noqa: BLE001 — a failed drop is reported, not hidden
            dropped = False
    _audit(base, "share_revoked", OWNER_SLUG,
           "revoked share of %s (index rows dropped: %s)"
           % (item, dropped))
    return {"ok": True, "index_rows_dropped": dropped,
            "revoked_shares": revoked_count}


def shared_paths_for(base, slug):
    """The folders shared with ``slug`` (owner: none — the owner
    needs no shares)."""
    slug = slug.strip().lower() if isinstance(slug, str) else ""
    if slug in ("", OWNER_SLUG, RECOVERED_SLUG):
        return []
    registry = _load_registry(base)
    profile = registry.get("profiles", {}).get(slug) or {}
    return [str(s.get("path") or "") for s in (profile.get("shares") or [])
            if s.get("path")]


def is_shared_path(base, path, slug):
    """True when ``path`` is inside a folder shared with ``slug``."""
    try:
        resolved = str(Path(path).resolve())
    except Exception:  # noqa: BLE001
        return False
    if _within(resolved, str(profiles_dir(base).resolve())):
        return False
    base_resolved = str(Path(base).resolve())
    for store_name in PRIVATE_STORE_FILES:
        if _within(resolved, str(Path(base_resolved) / store_name)):
            return False
    for shared in shared_paths_for(base, slug):
        if _share_root_refused(base, shared):
            continue
        try:
            root = str(Path(shared).resolve())
        except Exception:  # noqa: BLE001
            continue
        if _within(resolved, root):
            return True
    return False


def _guest_index_folder(base, folder):
    """Index one shared folder into the guest's disk index (D5).

    The share record alone does not make the folder findable:
    the guest's index lives under the guest root, so the grant
    indexes the folder there (photos + files) and the revocation
    drops those rows again (see _guest_drop_folder). Runs with
    the index pointed at the guest root, then restores whatever
    data dir the index had. Returns a one-line spoken report;
    never raises — a failed index is reported, not hidden, and
    the share itself still stands.
    """
    from . import disk_index as _di

    if _share_root_refused(base, folder):
        return "that folder holds VYUK profile data, so it was not indexed"
    guest_root = profile_dir(base, GUEST_SLUG)
    previous = getattr(_di, "_DATA_DIR_OVERRIDE", None)
    try:
        _di.set_data_dir(guest_root)
        reports = []
        try:
            reports.append(str(_di.index_photos(str(folder))))
        except Exception as exc:  # noqa: BLE001
            reports.append("photos could not be indexed (%s)" % exc)
        try:
            reports.append(str(_di.index_files(str(folder))))
        except Exception as exc:  # noqa: BLE001
            reports.append("files could not be indexed (%s)" % exc)
        return " ".join(reports)
    finally:
        _di.set_data_dir(previous)


def _guest_drop_folder(base, slug, folder):
    """Drop one folder's rows from ``slug``'s disk index (D5).

    The drop function revoke_share calls at revocation: files
    and photos, plus the remembered root, so the next refresh
    cannot re-index it. Returns True when anything was dropped.
    Never raises — a failed drop reports False and the
    revocation still stands (the rows fall away on next
    re-index, and the report says so).
    """
    from . import disk_index as _di

    root = profile_dir(base, slug)
    previous = getattr(_di, "_DATA_DIR_OVERRIDE", None)
    try:
        _di.set_data_dir(root)
        dropped_files = bool(_di.remove_root(str(folder)))
        try:
            dropped_photos = int(_di.remove_photo_root(str(folder))) > 0
        except Exception:  # noqa: BLE001 — photos are best-effort here
            dropped_photos = False
        return bool(dropped_files or dropped_photos)
    except Exception:  # noqa: BLE001
        return False
    finally:
        _di.set_data_dir(previous)


# ---------------------------------------------------------------------------
# Migration (D6) — offered, backed up, never forced.
# ---------------------------------------------------------------------------

def migration_plan(base):
    """The one-time offer: move the owner's data into the owner
    profile, with a backup first. Returns {"needed": bool,
    "offer": str, "size_bytes": int, "backup_path": str}. When
    nothing needs moving, needed is False and the offer says so.
    """
    base = Path(base)
    size = 0
    try:
        entries = list(base.iterdir())
    except OSError:
        return {"needed": False,
                "offer": "Your stuff is already in the owner profile.",
                "size_bytes": 0,
                "backup_path": str(base / BACKUP_DIRNAME)}
    for path in entries:
        if path.name in ("profiles", BACKUP_DIRNAME):
            continue
        if path.is_symlink():
            continue
        if path.is_file():
            try:
                size += path.stat().st_size
            except OSError:
                pass
        elif path.is_dir():
            for child in path.rglob("*"):
                if child.is_symlink():
                    continue
                if child.is_file():
                    try:
                        size += child.stat().st_size
                    except OSError:
                        pass
    if size == 0:
        # Nothing loose to move: either there was never any data,
        # or it is already inside the owner profile.
        return {"needed": False,
                "offer": "Your stuff is already in the owner profile.",
                "size_bytes": 0,
                "backup_path": str(base / BACKUP_DIRNAME)}
    return {"needed": True,
            "offer": ("Your stuff is now the owner profile. I'll move "
                      "it into its own folder and back it up first — "
                      "say yes to move it."),
            "size_bytes": size,
            "backup_path": str(base / BACKUP_DIRNAME)}


def perform_migration(base, *, confirm=False):
    """Move data/ -> data/profiles/owner/ + backup. confirm=False
    returns the offer and moves nothing — the migration is never
    forced by an update. confirm=True moves and backs up; rollback
    is the backup folder + the previous build reading the
    untouched paths (the move copies, then removes the originals
    only after the copy verifies)."""
    plan = migration_plan(base)
    if not plan["needed"]:
        return {"ok": True, "moved": False, "reason": plan["offer"]}
    if confirm is not True:
        return {"ok": False, "moved": False, "reason": plan["offer"],
                "size_bytes": plan["size_bytes"]}
    base = Path(base)
    backup = base / BACKUP_DIRNAME
    owner_root = profile_dir(base, OWNER_SLUG)
    if _registry_corrupt(base):
        return {"ok": False, "moved": False,
                "reason": "migration stopped before moving "
                          "anything: the profile registry is "
                          "damaged, so I won't overwrite it - "
                          "your loose files are still in place"}
    for target, expected in (
            (backup, _canonical(base) + os.sep + BACKUP_DIRNAME),
            (owner_root, _canonical(profiles_dir(base)) + os.sep
             + OWNER_SLUG)):
        if target.is_symlink() or (
                target.exists()
                and _canonical(target) != os.path.normcase(expected)):
            return {"ok": False, "moved": False,
                    "reason": "migration stopped before moving "
                              "anything: %s is a link to somewhere "
                              "else, so I won't copy your stuff "
                              "through it - your loose files are "
                              "still in place" % target}
    from .config import copy_missing_file, copy_missing_tree

    try:
        items = [p for p in base.iterdir()
                 if p.name not in ("profiles", BACKUP_DIRNAME)
                 and not p.is_symlink()]
        backup.mkdir(parents=True, exist_ok=True)
        owner_root.mkdir(parents=True, exist_ok=True)
        conflicts = 0
        for item in items:
            for root in (backup, owner_root):
                dest = root / item.name
                if item.is_dir():
                    result = copy_missing_tree(item, dest)
                    if root == owner_root:
                        conflicts += result["differing"]
                elif item.is_file():
                    status = copy_missing_file(item, dest)
                    if root == owner_root and status == "differing":
                        conflicts += 1
        if conflicts:
            return {"ok": False, "moved": False,
                    "backup_path": str(backup),
                    "reason": "migration stopped before removing "
                              "anything: %d file(s) already in the "
                              "owner profile differ from the loose "
                              "copies, and neither was overwritten. "
                              "Your loose files are still in place; "
                              "the backup is at %s"
                              % (conflicts, backup)}
    except OSError as exc:
        return {"ok": False, "moved": False,
                "reason": "migration failed part-way: %s — your loose "
                          "files are still in place; the backup (if "
                          "any) is at %s" % (exc, backup)}
    removal_failures = []
    for item in items:
        try:
            if item.is_dir():
                shutil.rmtree(item)
            else:
                item.unlink()
        except OSError as exc:
            removal_failures.append("%s (%s)" % (item.name, exc))
    registry = _load_registry(base)
    profiles = registry.setdefault("profiles", {})
    profiles.setdefault(OWNER_SLUG, {
        "slug": OWNER_SLUG, "name": "Owner",
        "created_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "manifest": {"can_send": True, "can_call": True,
                     "can_spend": True, "google": "own", "folders": []},
        "shares": []})
    registry_saved = _save_registry(base, registry)
    _audit(base, "migration", OWNER_SLUG,
           "owner data moved into the owner profile (backup kept)")
    if removal_failures or not registry_saved:
        details = []
        if removal_failures:
            details.append(
                "some loose originals could not be removed: "
                + ", ".join(removal_failures))
        if not registry_saved:
            details.append("the profile registry could not be saved")
        return {"ok": False, "moved": True,
                "backup_path": str(backup),
                "reason": "Copied into the owner profile and backed "
                          "up at %s, but %s. Nothing was overwritten."
                          % (backup, "; ".join(details))}
    return {"ok": True, "moved": True,
            "backup_path": str(backup),
            "reason": "Moved into the owner profile. The backup is kept "
                      "at %s until you say to delete it." % backup}


# ---------------------------------------------------------------------------
# Removal (D7)
# ---------------------------------------------------------------------------

def remove_profile(base, slug, *, owner_pin, delete_data=True):
    """Remove the second profile. Owner-PIN confirm; delete =
    the profile dir is deleted after a spoken count of what goes;
    keep = the dir is archived under the owner's control,
    unreadable to anyone until the owner restores it. The removed
    PIN stops working immediately, including mid-turn. The browser
    profile is left in place (Chrome owns it — VYUK says so and
    tells the owner how to remove it in Chrome)."""
    from .voice_pin import check_voice_pin

    slug = slug.strip().lower() if isinstance(slug, str) else ""
    if slug == OWNER_SLUG:
        return {"ok": False, "reason": "the owner profile cannot be removed"}
    registry = _load_registry(base)
    profiles = registry.get("profiles", {})
    if slug not in profiles:
        return {"ok": False, "reason": "there is no profile called %s" % slug}
    if not check_voice_pin(str(owner_pin_dir(base)), owner_pin):
        _audit(base, "profile_remove_refused", OWNER_SLUG,
               "profile removal refused - owner PIN did not match")
        return {"ok": False, "reason": "that is not the owner's PIN"}
    name = _clean_text(profiles[slug].get("name") or slug, 60) or slug
    if delete_data is not True:
        archive_parent = profiles_dir(base) / ARCHIVE_DIRNAME
        expected = (_canonical(profiles_dir(base)) + os.sep
                    + ARCHIVE_DIRNAME)
        if archive_parent.is_symlink() or (
                archive_parent.exists()
                and _canonical(archive_parent)
                != os.path.normcase(expected)):
            return {"ok": False,
                    "reason": "the archive folder is a link to "
                              "somewhere else, so nothing was "
                              "removed - remove that link first"}
    guest_dir = profile_dir(base, slug)
    count = 0
    if guest_dir.is_dir() and not guest_dir.is_symlink():
        count = sum(1 for _ in guest_dir.rglob("*")
                    if _.is_file() and not _.is_symlink())
    elif guest_dir.exists() and not guest_dir.is_symlink():
        count = 1
    was_active = active_profile(base) == slug
    del profiles[slug]
    if not _save_registry(base, registry):
        return {"ok": False,
                "reason": "the profile store could not be written, "
                          "so nothing was removed"}
    active_reset = True
    if was_active:
        active_reset = _set_active(base, OWNER_SLUG)
    _SWITCHED_THIS_RUN.discard(slug)
    try:
        from .google_services_token import delete_profile_token_stores

        delete_profile_token_stores(slug)
    except Exception:
        pass
    try:
        if delete_data is True:
            if guest_dir.is_symlink():
                guest_dir.unlink()
                disposition = ("deleted as a link only - its "
                               "target was left in place")
            elif guest_dir.is_dir():
                shutil.rmtree(guest_dir)
                disposition = "deleted (%d file(s))" % count
            elif guest_dir.exists():
                guest_dir.unlink()
                disposition = "deleted (%d file(s))" % count
            else:
                disposition = "deleted (%d file(s))" % count
        else:
            archive = (profiles_dir(base) / ARCHIVE_DIRNAME /
                       ("%s-%s" % (slug, datetime.datetime.now().strftime(
                           "%Y%m%d-%H%M%S"))))
            archive.parent.mkdir(parents=True, exist_ok=True)
            suffix = 1
            while archive.exists() or archive.is_symlink():
                suffix += 1
                archive = archive.with_name(
                    "%s-%d" % (archive.name.rsplit("-", 1)[0]
                               if suffix > 2 else archive.name, suffix))
            if guest_dir.exists() or guest_dir.is_symlink():
                shutil.move(str(guest_dir), str(archive))
            disposition = "archived under the owner's control at %s" % archive
    except OSError as exc:
        _audit(base, "profile_removed_data_left", OWNER_SLUG,
               "removed %s but data disposition failed: %s"
               % (name, exc))
        return {"ok": False,
                "reason": "%s's profile and PIN are removed, but "
                          "their data could not be %s (%s) — it is "
                          "still at %s and nobody can sign in to it"
                          % (name,
                             "deleted" if delete_data is True
                             else "archived",
                             exc, guest_dir)}
    _audit(base, "profile_removed", OWNER_SLUG,
           "removed %s (%s)" % (name, disposition))
    if not active_reset:
        return {"ok": False, "disposition": disposition,
                "reason": "%s's profile is %s and their PIN stops "
                          "working immediately, but the active-profile "
                          "record could not be reset, so VYUK will "
                          "start in the recovered profile until it is "
                          "repaired." % (name, disposition)}
    return {"ok": True, "disposition": disposition,
            "reason": ("%s's profile is %s. Their PIN stops working "
                       "immediately. Their Chrome profile is still in "
                       "Chrome — remove it in Chrome's profile settings "
                       "if you want it gone." % (name, disposition))}


# ---------------------------------------------------------------------------
# Funnel tools (Wave 3b, W-30–W-34) — the voice entry for the
# second person. Boot wiring already exists (main.py calls
# apply_active_profile); these are the enrol/switch/share/remove
# half. Every handler resolves the data root at call time from
# config.DATA_DIR, so tests patching DATA_DIR steer them, and a
# live switch re-points the disk index through
# apply_active_profile. PINs are never echoed in any result, and
# the confirm gate masks pin/owner_pin/pin_confirm args (the
# scrubber's sensitive-key list covers the compound names).
# ---------------------------------------------------------------------------

def _base():
    from .config import DATA_DIR
    return DATA_DIR


def _guest_name(base):
    registry = _load_registry(base)
    profile = registry.get("profiles", {}).get(GUEST_SLUG) or {}
    return _clean_text(profile.get("name") or "the second person", 60) or "the second person"


def _tool_add_second_person(name="", owner_pin="", pin="",
                            pin_confirm="", folders="", can_send=False,
                            can_call=False, can_spend=False,
                            google="none"):
    """add_second_person (W-30): owner-led enrolment (D3)."""
    folder_list = [f.strip() for f in str(folders or "").split(",")
                   if f.strip()]
    result = create_profile(
        _base(), name=name, pin=pin, pin_confirm=pin_confirm,
        owner_pin=owner_pin, folders=folder_list, can_send=can_send,
        can_call=can_call, can_spend=can_spend, google=google)
    if not result.get("ok"):
        return "I couldn't add them: %s." % result.get(
            "reason", "unknown reason")
    return "Added %s as a second person. %s" % (
        _clean_text(name, 60), result.get("summary", ""))


def _tool_switch_profile(person="", pin="", also=""):
    """switch_profile (W-32): explicit + PIN switch (D2).

    A switch followed by an instruction in the same breath is
    refused — switch first, then ask. The trailing instruction
    arrives as ``also`` (or inside ``person``); either way
    nothing runs as the new profile.
    """
    target, has_instruction = parse_switch_request(str(person or ""))
    if has_instruction:
        return ("Switch first, then ask — I won't run that as %s "
                "yet. Say the switch on its own, then ask once "
                "I've said hello as them."
                % (target or _clean_text(person, 60)))
    if str(also or "").strip():
        return ("Switch first, then ask — I won't run \"%s\" as %s "
                "yet. Say the switch on its own, then ask once "
                "I've said hello as them."
                % (_clean_text(also, 120), _clean_text(person, 60)))
    base = _base()
    result = switch_profile(base, target or person, pin)
    if not result.get("ok"):
        return "I couldn't switch: %s." % result.get(
            "reason", "unknown reason")
    apply_active_profile(base)
    note_switch_in_run(result["profile"])
    return result.get("greeting", "")


def _tool_who_is_listening():
    """who_is_listening (W-32): who VYUK is listening as."""
    return who_is_listening(_base())


def _tool_share_with_second_person(folder="", owner_pin="",
                                   access="read"):
    """share_with_second_person (W-33): owner-granted share (D5).

    The share is recorded and the folder is indexed into the
    guest's index, so the second person can actually find it —
    a share nobody can search is not a share.
    """
    base = _base()
    result = grant_share(base, folder, owner_pin=owner_pin,
                         access=access)
    if not result.get("ok"):
        return "I couldn't share that: %s." % result.get(
            "reason", "unknown reason")
    indexed = _guest_index_folder(base, folder)
    return ("Shared %s with %s (%s). %s"
            % (_clean_text(folder, 200), _guest_name(base),
               _clean_text(access, 20), indexed))


def _tool_stop_sharing_with_second_person(folder="", owner_pin=""):
    """stop_sharing_with_second_person (W-33): revoke (D5).

    The revocation drops the folder's rows from the guest's
    index at revocation time, not at next re-index — search
    stops finding them immediately.
    """
    base = _base()
    result = revoke_share(
        base, folder, owner_pin=owner_pin,
        drop_index_rows_fn=lambda slug, path: _guest_drop_folder(
            base, slug, path))
    if not result.get("ok"):
        return "I couldn't stop sharing that: %s." % result.get(
            "reason", "unknown reason")
    if result.get("index_rows_dropped") is True:
        return ("Stopped sharing %s with %s — it's gone from "
                "their search too."
                % (_clean_text(folder, 200), _guest_name(base)))
    if result.get("index_rows_dropped") is False:
        return ("Stopped sharing %s with %s, but I couldn't clear "
                "it from their search index — it will fall away "
                "on the next re-index."
                % (_clean_text(folder, 200), _guest_name(base)))
    return ("Stopped sharing %s with %s. It wasn't in their "
            "search index."
            % (_clean_text(folder, 200), _guest_name(base)))


def _tool_list_shared_with_second_person():
    """list_shared_with_second_person (W-33): what is shared."""
    base = _base()
    registry = _load_registry(base)
    if GUEST_SLUG not in registry.get("profiles", {}):
        return "There is no second person yet — add one first."
    paths = shared_paths_for(base, GUEST_SLUG)
    if not paths:
        return "Nothing is shared with %s yet." % _guest_name(base)
    return "Shared with %s: %s." % (
        _guest_name(base), ", ".join(_clean_text(path, 200)
                                     for path in paths[:20]))


def _tool_remove_second_person(person="", owner_pin="",
                               delete_data=True):
    """remove_second_person (W-34): owner-PIN removal (D7)."""
    base = _base()
    slug = resolve_slug(base, person)
    if slug is None:
        return "There is no profile called %s." % _clean_text(person, 60)
    if slug == OWNER_SLUG:
        return "The owner profile cannot be removed."
    result = remove_profile(base, slug, owner_pin=owner_pin,
                            delete_data=delete_data)
    if not result.get("ok"):
        return "I couldn't remove them: %s." % result.get(
            "reason", "unknown reason")
    apply_active_profile(base)
    return result.get("reason", "")


def _tool_list_profile_audit(person=""):
    """list_profile_audit (W-34): the profile audit log (D4).

    The owner reads every profile's events (or one profile's,
    when named); a second person reads only their own events,
    whatever they ask for.
    """
    base = _base()
    slug = active_profile(base)
    if slug == OWNER_SLUG:
        wanted = str(person or "").strip()
        if wanted:
            target = resolve_slug(base, wanted)
            if target is None:
                return "There is no profile called %s." % _clean_text(wanted, 60)
            events = list_audit_events(base, profile=target)
        else:
            events = list_audit_events(base)
    else:
        events = list_audit_events(base, profile=slug)
    if not events:
        return "No profile events recorded yet."
    lines = ["%s — %s: %s" % (
        _clean_text(e.get("ts") or "", 40),
        _clean_text(e.get("kind") or "", 60),
        _clean_text(e.get("detail") or "", 300))
        for e in events[:10] if isinstance(e, dict)]
    return "Recent profile activity:\n" + "\n".join(lines)


def register_all(registry) -> None:
    """Register the 15.5 second-person tools (Wave 3b, W-30–W-34)."""
    registry.register(
        name="add_second_person",
        description="Add a second person to this VYUK (owner-led enrolment): name, the owner's PIN, and the new person's PIN spoken twice, which folders they may search, whether they may send messages, make calls or spend money (all default no), and whether they use their own Google account or local-only. The limits are summarised aloud before the profile is created. Only the owner can add a second person, and only one second person is supported. PINs are never echoed back. Use when the owner asks to add someone — 'add Priya as a second person'.",
        parameters={"type": "object", "properties": {
            "name": {"type": "string", "description": "The second person's name, e.g. 'Priya'"},
            "owner_pin": {"type": "string", "description": "The owner's PIN — only the owner can add a second person"},
            "pin": {"type": "string", "description": "The second person's new PIN, 4 to 8 digits"},
            "pin_confirm": {"type": "string", "description": "The second person's PIN again, the same both times"},
            "folders": {"type": "string", "description": "Comma-separated folders they may search (optional)"},
            "can_send": {"type": "boolean", "description": "Whether they may send messages (default false)"},
            "can_call": {"type": "boolean", "description": "Whether they may make calls (default false)"},
            "can_spend": {"type": "boolean", "description": "Whether they may spend money (default false)"},
            "google": {"type": "string", "enum": ["none", "own"], "description": "'none' for local-only (default) or 'own' for their own Google account"},
        }, "required": ["name", "owner_pin", "pin", "pin_confirm"]},
        handler=_tool_add_second_person,
    )
    registry.register(
        name="switch_profile",
        description="Switch who VYUK is listening as: the person's name and their PIN. Wrong PIN refuses with no hint; three wrong PINs lock switching for 10 minutes. Call this ONLY for a bare switch request — 'switch to Priya'. If the user asked to switch AND do something in the same breath ('switch to Priya and send mum a message'), pass the something as 'also': the switch is refused and nothing runs as the new profile — switch first, then ask. PINs are never echoed back.",
        parameters={"type": "object", "properties": {
            "person": {"type": "string", "description": "The profile to switch to, by name ('Priya') or slug ('guest', 'owner')"},
            "pin": {"type": "string", "description": "That profile's PIN, 4 to 8 digits"},
            "also": {"type": "string", "description": "Anything the user asked to do after the switch in the same breath — when present the switch is refused"},
        }, "required": ["person", "pin"]},
        handler=_tool_switch_profile,
    )
    registry.register(
        name="who_is_listening",
        description="Who VYUK is listening as right now — the active profile's name and when it switched. Read-only. Use when the user asks who you are listening as.",
        parameters={"type": "object", "properties": {}},
        handler=_tool_who_is_listening,
    )
    registry.register(
        name="share_with_second_person",
        description="Share one folder with the second person (owner only, owner PIN required): the folder is recorded as shared and indexed into their search, so they can find it. Access is 'read' or 'read+write'. Use when the owner asks to share something — 'share my photos with Priya'.",
        parameters={"type": "object", "properties": {
            "folder": {"type": "string", "description": "The folder to share, e.g. the photos folder"},
            "owner_pin": {"type": "string", "description": "The owner's PIN — only the owner can share"},
            "access": {"type": "string", "enum": ["read", "read+write"], "description": "Access level (default 'read')"},
        }, "required": ["folder", "owner_pin"]},
        handler=_tool_share_with_second_person,
    )
    registry.register(
        name="stop_sharing_with_second_person",
        description="Stop sharing a folder with the second person (owner only, owner PIN required): the share is revoked immediately and the folder's rows drop out of their search at once, so search stops finding it. Use when the owner asks to stop sharing — 'stop sharing my photos with Priya'.",
        parameters={"type": "object", "properties": {
            "folder": {"type": "string", "description": "The folder to stop sharing"},
            "owner_pin": {"type": "string", "description": "The owner's PIN — only the owner can revoke a share"},
        }, "required": ["folder", "owner_pin"]},
        handler=_tool_stop_sharing_with_second_person,
    )
    registry.register(
        name="list_shared_with_second_person",
        description="What folders are shared with the second person right now. Read-only. Use when the owner asks what is shared with them.",
        parameters={"type": "object", "properties": {}},
        handler=_tool_list_shared_with_second_person,
    )
    registry.register(
        name="remove_second_person",
        description="Remove the second person (owner only, owner PIN required): their PIN stops working immediately, their profile data is deleted (or archived under the owner's control when delete_data is false), and the removal is written to the audit log. Their Chrome profile is left in place — Chrome owns it. Use when the owner asks to remove them — 'remove Priya'.",
        parameters={"type": "object", "properties": {
            "person": {"type": "string", "description": "The second person to remove, by name ('Priya')"},
            "owner_pin": {"type": "string", "description": "The owner's PIN — only the owner can remove a profile"},
            "delete_data": {"type": "boolean", "description": "Delete their profile data (default true); false archives it instead"},
        }, "required": ["person", "owner_pin"]},
        handler=_tool_remove_second_person,
    )
    registry.register(
        name="list_profile_audit",
        description="The profile audit log: switches, refusals, shares, removals, newest first. The owner reads every profile's events, or one profile's when named; a second person reads only their own events. Read-only. Use when the owner asks what someone did — 'what did Priya do today?' or 'show the profile audit'.",
        parameters={"type": "object", "properties": {
            "person": {"type": "string", "description": "Optional: one profile's events only, by name"},
        }, "required": []},
        handler=_tool_list_profile_audit,
    )
