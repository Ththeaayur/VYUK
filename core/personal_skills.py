"""S1 Personal library (v5.67, Skills track, plan section 5.19,
wave 27 SK-*).

The user's own skill library. Standard library only.

FENCE 6 — WHERE PERSONAL SKILLS LIVE
-------------------------------------
The library root is INJECTABLE (constructor argument). The
default is a ``VYUK Skills`` folder inside the user's Documents
folder — user-visible, never %AppData% and never the app data
directory. Tests MUST pass an explicit temporary root; nothing
in this module writes to Documents on import, and no test path
is hardcoded as a default.

DRAFT ONLY, NEVER SILENT AUTO-ADMISSION (SK-5-1)
-------------------------------------------------
``create_draft`` writes a skill whose state is ``draft``. A
draft enters the library as a runnable skill ONLY via an
explicit ``admit()`` call. There is no path in this module
that admits a skill implicitly — not creation, not editing,
not import, not restore (restore returns a skill to the state
it held before archiving, which for an admitted skill is
``admitted`` and for a never-admitted skill is its archived
prior state, recorded at archive time).

PARAMETER INFERENCE (SK-5-2)
----------------------------
Two-demo diffing: ``infer_parameters(demo_a, demo_b)`` runs
the two runs of the same steps through a sequence diff, and
the differing blocks become parameters (``param_1``,
``param_2``, ...). At-capture elicitation is CAPPED at
``MAX_ELICITATION_QUESTIONS`` (5) questions, enforced in code:
``apply_elicitation`` raises ValueError on a 6th question, and
``derive_elicitation_questions`` never returns more than 5.

PLAIN-LANGUAGE STEP EDITING (SK-5-3)
-------------------------------------
``edit_steps`` rewrites the steps section of the on-disk
SKILL.md directly. There is NO database shadow copy of the
steps that could drift from the file: the index (index.json)
stores only name / state / aliases / audit flags, never step
text. Every edit first writes a ``SKILL.md.bak`` backup beside
the file.

SPOKEN ALIASES + SAFETY NAMES (SK-5-7)
---------------------------------------
``add_alias`` checks a spoken alias at naming time against
existing skill names and aliases with a phonetic key
(Soundex) plus normalised-text equality: a phonetic collision
is refused. Reserved safety names may NEVER be taken, as a
skill name or as an alias: ``stop``, ``cancel``, ``yes``,
``confirm``, ``quit``, ``exit``, ``abort`` (and ``no``).
These are the stop / cancel / confirmation vocabulary; taking
one would let a skill swallow the words that stop the
assistant or confirm a dangerous action.

ARCHIVE, NOT HARD DELETE (SK-5-8)
----------------------------------
``archive`` moves a skill directory under the library's
``.archive/`` folder with its archived date recorded; it stays
recoverable for ``ARCHIVE_RECOVERABLE_DAYS`` (30) days via
``restore``. ``true_delete`` is the only hard removal: it
deletes the skill directory, its index entry, and any cached
copy under ``.cache/``. ``.bak`` files are written on every
edit (see SK-5-3).

IMPORT (SK-5-6) — PREVIEW, DRY-RUN, QUARANTINE
----------------------------------------------
``preview_import`` reads a foreign skill directory and reports
name / description / steps / manifest findings WITHOUT writing
anything to the library. ``dry_run_import`` is the same preview
plus a statement of exactly what import would write. Import
itself (``import_skill``) lands the skill DISABLED (state
``quarantined``): its steps are readable, but
``steps_for_run`` refuses it and ``can_run`` is False until an
explicit ``admit()``. Imported ``allowed-tools`` is IGNORED
ENTIRELY: the imported SKILL.md is rewritten without the
allowed-tools frontmatter key, and only a boolean audit flag
(``allowed_tools_was_present``) is recorded — never the tool
names, never as any kind of permission (fence 1).

EXPORT + LICENCE STAMP
----------------------
``export_skill`` zips the skill folder. User-authored skills
are stamped ``Personal — © the user`` in frontmatter
``license``. NOTE (owner's product decision, still open):
the stamp text itself is the owner's product decision and
has not been finally ruled; this module stamps the text
above until he rules otherwise.

CLOUD-BRAIN DISCLOSURE
-----------------------
If a draft function ever accepts an external brain, it must
require an explicit per-run disclosure flag. ``create_draft``
therefore takes ``use_external_brain`` (default False,
local-only) and ``disclosure_confirmed``: requesting an
external brain without the flag is refused. NO external call
exists in this module — the flag is the gate, and local-only
is the default.

STATES
------
``draft`` (created, not admitted), ``admitted`` (runnable),
``quarantined`` (imported, disabled until admitted),
``archived`` (moved to .archive/, recoverable 30 days).
``can_run(name)`` is True ONLY for ``admitted``.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import shutil
import tempfile
import zipfile
from datetime import date
from pathlib import Path

from . import store_base

try:  # package import when loaded through the voice_assistant tree
    from voice_assistant.core import skill_format as fmt
except Exception:  # file-path load: load the sibling module directly
    import importlib.util as _ilu
    import sys as _sys

    _spec = _ilu.spec_from_file_location(
        "skill_format",
        Path(__file__).parent / "skill_format.py")
    fmt = _ilu.module_from_spec(_spec)
    # Round-2 N1 BUG 1: the module MUST be registered in
    # sys.modules before exec_module (the importlib recipe).
    # skill_format defines @dataclasses, and dataclass
    # processing reads sys.modules[cls.__module__].__dict__ —
    # unregistered, that lookup returns None and every
    # personal_skills call died with "'NoneType' object has no
    # attribute '__dict__'" before the handler ran. The lab
    # suite never saw it: its voice_assistant.* shim takes the
    # try-branch above, while the funnel (no shim) always took
    # this fallback.
    _sys.modules["skill_format"] = fmt
    _spec.loader.exec_module(fmt)

MAX_ELICITATION_QUESTIONS = 5
ARCHIVE_RECOVERABLE_DAYS = 30
PERSONAL_LICENSE_STAMP = "Personal — © the user"
RESERVED_NAMES = frozenset(
    {"stop", "cancel", "yes", "confirm", "quit", "exit", "abort", "no"})
DEFAULT_LIBRARY_DIRNAME = "VYUK Skills"


def default_library_root() -> Path:
    """Default library root: a VYUK Skills folder inside the
    user's Documents folder (user-visible, never app data)."""
    return Path.home() / "Documents" / DEFAULT_LIBRARY_DIRNAME


# ---------------------------------------------------------------- phonetics

def _normalise(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(text).lower())


def soundex(word: str) -> str:
    """Classic American Soundex (stdlib-only, for the phonetic
    collision check). Returns a 4-character code."""
    cleaned = re.sub(r"[^a-z]", "", str(word).lower())
    if not cleaned:
        return "0000"
    table = {"b": "1", "f": "1", "p": "1", "v": "1",
             "c": "2", "g": "2", "j": "2", "k": "2", "q": "2",
             "s": "2", "x": "2", "z": "2",
             "d": "3", "t": "3", "l": "4", "m": "5", "n": "5",
             "r": "6"}
    first = cleaned[0]
    digits = ""
    prev = table.get(first, "")
    for char in cleaned[1:]:
        code = table.get(char, "")
        if code and code != prev:
            digits += code
        prev = code if code else prev
        if char in "hw":
            prev = table.get(first, "") if False else prev
    return (first.upper() + digits + "000")[:4]


def phonetic_collision(candidate: str, existing: str) -> bool:
    """True when two spoken forms collide: same normalised text
    or same Soundex code (and both non-empty)."""
    if not candidate or not existing:
        return False
    if _normalise(candidate) == _normalise(existing):
        return True
    if re.findall(r"\d+", candidate) \
            != re.findall(r"\d+", existing):
        return False
    return soundex(candidate) == soundex(existing)


# ---------------------------------------------------------------- SKILL.md IO

_UNSAFE_TEXT = re.compile(
    "[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f-\u009f"
    "\u200e\u200f\u202a-\u202e\u2066-\u2069\ufeff]")


def _one_line(text, cap: int = 1000) -> str:
    cleaned = " ".join(_UNSAFE_TEXT.sub("", str(text)).split())
    return cleaned[:cap]


def _clean_steps(steps) -> list[str]:
    if isinstance(steps, (str, bytes)) \
            or not isinstance(steps, (list, tuple)):
        raise ValueError("Steps must be a list of text steps")
    cleaned = []
    for step in steps:
        if not isinstance(step, str):
            raise ValueError("Every step must be text")
        cleaned.append(_one_line(step, cap=4000))
    if len(cleaned) > 1000:
        raise ValueError("A skill may have at most 1000 steps")
    if not cleaned or any(not s for s in cleaned):
        raise ValueError("A skill needs at least one non-empty step")
    return cleaned


def _render_skill_md(name: str, description: str, steps,
                     license_text: str = PERSONAL_LICENSE_STAMP,
                     extra_metadata: dict | None = None,
                     allowed_tools=None, extra_frontmatter=None) -> str:
    lines = ["---", f"name: {_one_line(name, cap=200)}",
             f"description: {_one_line(description)}",
             f"license: {_one_line(license_text, cap=200)}"]
    if extra_frontmatter:
        for key, value in extra_frontmatter.items():
            lines.append(f"{_one_line(key, cap=100)}: "
                         f"{_one_line(value)}")
    if extra_metadata:
        lines.append("metadata:")
        for key, value in extra_metadata.items():
            lines.append(f"  {_one_line(key, cap=100)}: "
                         f"{_one_line(value)}")
    if allowed_tools is not None:
        tools_text = allowed_tools if isinstance(allowed_tools, str) \
            else " ".join(str(t) for t in allowed_tools)
        lines.append(f"allowed-tools: {tools_text}")
    lines.append("---")
    lines.append("")
    lines.append(f"# {name}")
    lines.append("")
    lines.append("## Steps")
    lines.append("")
    for i, step in enumerate(steps, 1):
        lines.append(f"{i}. {_one_line(step, cap=4000)}")
    lines.append("")
    return "\n".join(lines)


def _parse_steps_from_md(text: str) -> list[str]:
    """Read the numbered steps back out of a SKILL.md body."""
    _front, body, _findings = fmt.parse_frontmatter(text)
    steps: list[str] = []
    in_steps = False
    for line in body.splitlines():
        if line.strip().lower().startswith("## steps"):
            in_steps = True
            continue
        if in_steps:
            if re.match(r"^##\s", line.strip()):
                break
            match = re.match(r"^\d+\.\s+(.+)$", line.strip())
            if match:
                steps.append(match.group(1))
    return steps


def _strip_allowed_tools_line(text: str) -> tuple[str, bool]:
    """Remove any allowed-tools frontmatter line. Returns
    (new_text, was_present). Imported allowed-tools is ignored
    entirely (fence 1); only presence is reported, never the
    tool names."""
    lines = text.splitlines()
    kept: list[str] = []
    was_present = False
    in_frontmatter = False
    seen_first = False
    skipping_block = False
    for line in lines:
        stripped = line.strip().lstrip("\ufeff").strip()
        if not seen_first and stripped == "---":
            seen_first = True
            in_frontmatter = True
            kept.append("---")
            continue
        if in_frontmatter and stripped == "---":
            in_frontmatter = False
            skipping_block = False
            kept.append(line)
            continue
        if in_frontmatter and re.match(
                r"^\s*['\"]?allowed[-_]tools['\"]?\s*:",
                line, re.IGNORECASE):
            was_present = True
            skipping_block = True
            continue
        if skipping_block and in_frontmatter and (
                not line.strip()
                or line[:1] in (" ", "\t")
                or line.lstrip().startswith("- ")):
            continue
        skipping_block = False
        kept.append(line)
    return "\n".join(kept) + ("\n" if text.endswith("\n") else ""), \
        was_present


# ---------------------------------------------------------------- library

_SECRET_EXPORT_PARTS = frozenset(
    {".aws", ".ssh", ".gnupg", ".azure", ".kube"})
_SECRET_EXPORT_NAMES = frozenset(
    {"credentials.json", "credentials", "token.json",
     "auth.json", "secrets.json", "passwords.txt",
     "wallet.dat", ".envrc", ".netrc", "id_rsa", "id_ed25519",
     "id_ecdsa", "id_dsa"})


def _is_secret_export_name(rel: str) -> bool:
    parts = [part.casefold() for part in rel.split("/")]
    base = parts[-1] if parts else ""
    if any(part in _SECRET_EXPORT_PARTS for part in parts[:-1]):
        return True
    if base in _SECRET_EXPORT_NAMES or base.startswith(".env"):
        return True
    if base.startswith(("id_rsa", "id_ed25519", "private.key")):
        return True
    return base.endswith((".pem", ".key", ".p12", ".pfx"))


class PersonalLibrary:
    """A personal skill library rooted at an injectable folder."""

    def __init__(self, root=None):
        self.root = Path(root) if root is not None \
            else default_library_root()
        self.archive_dir = self.root / ".archive"
        self.cache_dir = self.root / ".cache"
        self.index_path = self.root / "index.json"
        self.root.mkdir(parents=True, exist_ok=True)
        self.archive_dir.mkdir(parents=True, exist_ok=True)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        if not self.index_path.exists():
            store_base.atomic_write(
                self.index_path,
                json.dumps({"skills": []}, indent=2))

    # -- index (name/state/aliases/audit ONLY — never step text)
    def _read_index_raw(self):
        if not self.index_path.exists():
            return [], None
        try:
            data = json.loads(self.index_path.read_text(encoding="utf-8"))
        except Exception:
            return [], "the skills index could not be read"
        if not isinstance(data, dict) \
                or not isinstance(data.get("skills"), list):
            return [], "the skills index has an unexpected shape"
        entries = []
        for entry in data["skills"]:
            if not isinstance(entry, dict) \
                    or not isinstance(entry.get("name"), str) \
                    or not entry.get("name"):
                return [], "the skills index has a damaged entry"
            entries.append(entry)
        return entries, None

    def index_status(self) -> dict:
        entries, error = self._read_index_raw()
        names = [e["name"].casefold() for e in entries]
        return {"readable": error is None, "error": error,
                "entries": len(entries),
                "duplicate_names": len(names) - len(set(names))}

    @staticmethod
    def _clean_aliases(value) -> list[str]:
        if not isinstance(value, list):
            return []
        return [alias for alias in value
                if isinstance(alias, str) and alias.strip()]

    def _load_index(self) -> list[dict]:
        entries, error = self._read_index_raw()
        if error is not None:
            return []
        rank = {"archived": 0, "quarantined": 1, "draft": 2,
                "admitted": 3}
        collapsed: dict[str, dict] = {}
        order: list[str] = []
        for entry in entries:
            entry = dict(entry)
            entry["aliases"] = self._clean_aliases(
                entry.get("aliases"))
            name = entry["name"]
            key = name.casefold()
            if key not in collapsed:
                collapsed[key] = entry
                order.append(key)
                continue
            kept = collapsed[key]
            aliases = list(kept.get("aliases") or [])
            for alias in entry.get("aliases") or []:
                if alias not in aliases:
                    aliases.append(alias)
            pin_conflict = (
                kept.get("state") == "admitted"
                and entry.get("state") == "admitted"
                and kept.get("admitted_content_sha256")
                != entry.get("admitted_content_sha256"))
            if rank.get(entry.get("state"), 2) \
                    < rank.get(kept.get("state"), 2):
                kept = entry
                collapsed[key] = kept
            kept["aliases"] = aliases
            if pin_conflict:
                kept["admitted_content_sha256"] = ""
        return [collapsed[key] for key in order]

    def _save_index(self, entries: list[dict]) -> None:
        for entry in entries:
            entry.pop("steps", None)  # steps never live in the index
        store_base.save_json_store(
            self.index_path, {"skills": entries},
            expect=dict, indent=2)

    def _entry(self, name: str) -> dict | None:
        if not isinstance(name, str):
            return None
        for entry in self._load_index():
            if entry.get("name", "").casefold() == name.casefold():
                return entry
        return None

    def _upsert_entry(self, entry: dict) -> None:
        entries = [e for e in self._load_index()
                   if e.get("name") != entry.get("name")]
        entries.append(entry)
        self._save_index(entries)

    def _remove_entry(self, name: str) -> None:
        self._save_index([e for e in self._load_index()
                          if e.get("name") != name])

    def _sync_sidecar(self, skill_dir: Path, entry: dict) -> None:
        sidecar = skill_dir / ".vyuk.json"
        if sidecar.is_file() and not sidecar.is_symlink():
            store_base.save_json_store(
                sidecar, entry, expect=dict, indent=2)

    def _confined_dir(self, base: Path, name: str) -> Path | None:
        if (not isinstance(name, str) or not name
                or name in (".", "..") or "/" in name
                or "\\" in name or Path(name).name != name):
            return None
        candidate = base / name
        if candidate.is_symlink():
            return None
        try:
            if candidate.resolve().parent != base.resolve():
                return None
        except (OSError, RuntimeError):
            return None
        return candidate

    def _content_pin(self, skill_dir: Path) -> str | None:
        if not skill_dir.is_dir() or skill_dir.is_symlink():
            return None
        digest = hashlib.sha256()
        try:
            paths = sorted(skill_dir.rglob("*"))
        except OSError:
            return None
        for path in paths:
            rel = path.relative_to(skill_dir).as_posix()
            if rel in (".vyuk.json", "SKILL.md.bak"):
                continue
            try:
                if path.is_symlink():
                    target = path.readlink()
                    if not path.is_file():
                        return None
                    payload = path.read_bytes()
                    kind = b"link:" + str(target).encode("utf-8")
                elif path.is_dir():
                    payload = b""
                    kind = b"dir"
                elif path.is_file():
                    payload = path.read_bytes()
                    kind = b"file"
                else:
                    return None
            except OSError:
                return None
            rel_bytes = rel.encode("utf-8")
            digest.update(len(rel_bytes).to_bytes(8, "big"))
            digest.update(rel_bytes)
            digest.update(len(kind).to_bytes(8, "big"))
            digest.update(kind)
            digest.update(len(payload).to_bytes(8, "big"))
            digest.update(payload)
        return digest.hexdigest()

    def _legacy_content_pin(self, skill_dir: Path) -> str | None:
        if not skill_dir.is_dir() or skill_dir.is_symlink():
            return None
        digest = hashlib.sha256()
        try:
            for path in sorted(skill_dir.rglob("*")):
                rel = path.relative_to(skill_dir).as_posix()
                if rel in (".vyuk.json", "SKILL.md.bak"):
                    continue
                if path.is_symlink():
                    digest.update(rel.encode("utf-8"))
                    digest.update(b"\0symlink\0")
                    digest.update(
                        str(path.readlink()).encode("utf-8"))
                    digest.update(b"\0")
                elif path.is_file():
                    digest.update(rel.encode("utf-8"))
                    digest.update(b"\0")
                    digest.update(path.read_bytes())
                    digest.update(b"\0")
        except OSError:
            return None
        return digest.hexdigest()

    def _pin_matches(self, pin, skill_dir: Path) -> bool:
        if not isinstance(pin, str) or not pin:
            return False
        return pin == self._content_pin(skill_dir) \
            or pin == self._legacy_content_pin(skill_dir)

    def _check_name_available(self, name: str) -> None:
        if not isinstance(name, str) or not name:
            raise ValueError("Skill name is required")
        if _normalise(name) in {_normalise(r) for r in RESERVED_NAMES} \
                or name.lower() in RESERVED_NAMES \
                or set(re.split(r"[^a-z]+", name.lower())) \
                & RESERVED_NAMES:
            raise ValueError(
                f"Name {name!r} is a reserved safety name and may "
                f"never be taken")
        problems = fmt.validate_name(name, dir_name=name)
        errors = [f for f in problems if f.severity == "error"]
        if errors:
            raise ValueError(
                f"Invalid skill name {name!r}: "
                + "; ".join(f.message for f in errors))
        status = self.index_status()
        if not status["readable"]:
            raise ValueError(
                "The skills index could not be read, so existing "
                "skills cannot be ruled out; nothing was created "
                "or deleted. Repair or remove index.json, then "
                "try again")
        if self._entry(name) is not None:
            raise ValueError(f"A skill named {name!r} already exists")
        for entry in self._load_index():
            taken = [entry.get("name", "")] + list(
                entry.get("aliases") or [])
            for other in taken:
                if isinstance(other, str) \
                        and phonetic_collision(name, other):
                    raise ValueError(
                        f"Name {name!r} collides phonetically "
                        f"with existing {other!r}")
        leftover = self.root / name
        if leftover.exists() or leftover.is_symlink():
            if self._is_orphan_dir(leftover):
                shutil.rmtree(leftover, ignore_errors=True)
            if leftover.exists() or leftover.is_symlink():
                raise ValueError(
                    f"A folder named {name!r} already exists in the "
                    f"skills folder but is not a recorded skill; "
                    f"move or delete it, then try again")

    @staticmethod
    def _is_orphan_dir(path) -> bool:
        if path.is_symlink() or not path.is_dir():
            return False
        try:
            names = [child.name for child in path.iterdir()]
        except OSError:
            return False
        if not all(
                child_name in ("SKILL.md", ".vyuk.json", "SKILL.md.bak")
                or child_name.startswith(".tmp-")
                for child_name in names):
            return False
        sidecar = path / ".vyuk.json"
        if sidecar.is_file() and not sidecar.is_symlink():
            try:
                state = json.loads(
                    sidecar.read_text(encoding="utf-8")).get("state")
            except Exception:
                return False
            if state in ("admitted", "quarantined", "archived"):
                return False
        return True

    def _check_alias_available(self, alias: str) -> None:
        if not isinstance(alias, str) or not alias.strip():
            raise ValueError("Alias must be non-empty text")
        if len(alias) > 100:
            raise ValueError("Alias must be at most 100 characters")
        if _UNSAFE_TEXT.search(alias):
            raise ValueError(
                "Alias must not contain control or "
                "text-direction characters")
        if _normalise(alias) in {_normalise(r) for r in RESERVED_NAMES} \
                or alias.lower() in RESERVED_NAMES \
                or set(re.split(r"[^a-z]+", alias.lower())) \
                & RESERVED_NAMES:
            raise ValueError(
                f"Alias {alias!r} is a reserved safety name and may "
                f"never be taken")
        for entry in self._load_index():
            taken = [entry.get("name", "")] + list(
                entry.get("aliases") or [])
            for other in taken:
                if isinstance(other, str) \
                        and phonetic_collision(alias, other):
                    raise ValueError(
                        f"Alias {alias!r} collides phonetically "
                        f"with existing {other!r}")

    # -- draft / admit (SK-5-1)
    def create_draft(self, name: str, steps, description: str = "",
                     aliases=(), use_external_brain: bool = False,
                     disclosure_confirmed: bool = False) -> dict:
        if use_external_brain is True \
                and disclosure_confirmed is not True:
            raise ValueError(
                "An external brain requires an explicit per-run "
                "disclosure flag; pass disclosure_confirmed=True "
                "to acknowledge it")
        if not isinstance(description, str):
            raise ValueError("Description must be text")
        if isinstance(aliases, (str, bytes)) \
                or not isinstance(aliases, (list, tuple)):
            raise ValueError("Aliases must be a list of text aliases")
        self._check_name_available(name)
        steps = _clean_steps(steps)
        seen_aliases: list[str] = []
        for alias in aliases:
            self._check_alias_available(alias)
            if phonetic_collision(alias, name):
                raise ValueError(
                    f"Alias {alias!r} collides phonetically with "
                    f"the skill's own name {name!r}")
            for other in seen_aliases:
                if phonetic_collision(alias, other):
                    raise ValueError(
                        f"Alias {alias!r} collides phonetically "
                        f"with alias {other!r}")
            seen_aliases.append(alias)
        aliases = seen_aliases
        description = _one_line(description)
        skill_dir = self.root / name
        skill_dir.mkdir(parents=True, exist_ok=False)
        try:
            return self._finish_create_draft(
                skill_dir, name, steps, description, aliases,
                use_external_brain, disclosure_confirmed)
        except BaseException:
            shutil.rmtree(skill_dir, ignore_errors=True)
            raise

    def _finish_create_draft(self, skill_dir, name, steps, description,
                             aliases, use_external_brain,
                             disclosure_confirmed) -> dict:
        # NOTE: state lives in index.json + the sidecar below,
        # never inside spec frontmatter (which stays spec-clean).
        text = _render_skill_md(
            name, description or f"Personal skill {name}.", steps)
        store_base.atomic_write(skill_dir / "SKILL.md", text)
        entry = {"name": name, "state": "draft",
                 "aliases": list(aliases),
                 "description": description or f"Personal skill {name}.",
                 "allowed_tools_was_present": False,
                 "use_external_brain": use_external_brain is True,
                 "disclosure_confirmed":
                     disclosure_confirmed is True,
                 "path": str(skill_dir)}
        store_base.save_json_store(
            skill_dir / ".vyuk.json", entry,
            expect=dict, indent=2)
        self._upsert_entry(entry)
        return dict(entry)

    def admit(self, name: str) -> dict:
        """Explicit admission ONLY. A draft or quarantined skill
        becomes admitted; anything else is refused, not coerced."""
        entry = self._entry(name)
        if entry is None:
            return {"ok": False, "name": name,
                    "error": "No such skill in this library"}
        skill_dir = self._confined_dir(self.root, entry["name"])
        if skill_dir is None or not skill_dir.is_dir():
            return {"ok": False, "name": name,
                    "error": "Skill directory is missing or "
                             "outside the library"}
        skill_file = skill_dir / "SKILL.md"
        if skill_file.is_symlink() or not skill_file.is_file():
            return {"ok": False, "name": name,
                    "error": "Skill has no SKILL.md file to admit"}
        try:
            admitted_steps = _parse_steps_from_md(
                skill_file.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError):
            admitted_steps = []
        has_payload = any(
            path.relative_to(skill_dir).as_posix()
            not in ("SKILL.md", ".vyuk.json", "SKILL.md.bak")
            for path in skill_dir.rglob("*")
            if path.is_file() or path.is_symlink())
        if not admitted_steps and not has_payload:
            return {"ok": False, "name": name,
                    "error": "Skill has no steps or module to "
                             "admit; nothing was admitted"}
        pin = self._content_pin(skill_dir)
        if pin is None:
            return {"ok": False, "name": name,
                    "error": "Skill content could not be pinned "
                             "exactly, so it was not admitted"}
        changed_since_admit = (
            entry.get("state") == "admitted"
            and entry.get("admitted_content_sha256") != pin)
        if entry.get("state") not in ("draft", "quarantined") \
                and not changed_since_admit:
            return {"ok": False, "name": name,
                    "error": f"Skill is {entry.get('state')!r}, not "
                             f"admittable (draft/quarantined only)"}
        entry["state"] = "admitted"
        entry["admitted_content_sha256"] = pin
        self._upsert_entry(entry)
        self._sync_sidecar(skill_dir, entry)
        return {"ok": True, "name": name, "state": "admitted",
                "content_pinned": True}

    def list_skills(self) -> list[dict]:
        return self._load_index()

    def get_skill(self, name: str) -> dict | None:
        entry = self._entry(name)
        if entry is None:
            return None
        return dict(entry)

    def can_run(self, name: str) -> bool:
        """True ONLY for admitted skills. Drafts and quarantined
        imports can never run."""
        entry = self._entry(name)
        if entry is None or entry.get("state") != "admitted":
            return False
        skill_dir = self._confined_dir(self.root, entry["name"])
        if skill_dir is None or not skill_dir.is_dir():
            return False
        skill_file = skill_dir / "SKILL.md"
        if skill_file.is_symlink() or not skill_file.is_file():
            return False
        pin = entry.get("admitted_content_sha256")
        if pin is None:
            return True
        return self._pin_matches(pin, skill_dir)

    def read_steps(self, name: str) -> list[str]:
        """Steps are readable for every state (including
        quarantined imports) — readability is not runnability."""
        entry = self._entry(name)
        dir_name = entry["name"] if entry is not None else name
        bases = (self.archive_dir, self.root) \
            if entry is not None \
            and entry.get("state") == "archived" \
            else (self.root, self.archive_dir)
        skill_dir = None
        for base in bases:
            candidate = self._confined_dir(base, dir_name)
            if candidate is not None and candidate.is_dir():
                skill_dir = candidate
                break
        if skill_dir is None:
            raise ValueError(f"No such skill {name!r}")
        skill_file = skill_dir / "SKILL.md"
        if skill_file.is_symlink() or not skill_file.is_file():
            raise ValueError(f"Skill {name!r} has no SKILL.md")
        try:
            text = skill_file.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise ValueError(
                f"Skill {name!r} SKILL.md could not be read") from exc
        return _parse_steps_from_md(text)

    def steps_for_run(self, name: str) -> list[str]:
        """Steps for execution: refused unless admitted."""
        if not self.can_run(name):
            entry = self._entry(name)
            state = entry.get("state") if entry else "unknown"
            if state == "admitted":
                raise PermissionError(
                    f"Skill {name!r} changed or is missing since "
                    "it was admitted and cannot run until it is "
                    "admitted again")
            raise PermissionError(
                f"Skill {name!r} is {state!r}, not admitted, and "
                f"cannot run (explicit admit() required)")
        return self.read_steps(name)

    # -- parameters (SK-5-2)
    @staticmethod
    def infer_parameters(demo_a, demo_b) -> list[dict]:
        """Two-demo diffing: differences between two runs of the
        same steps become parameters."""
        for demo in (demo_a, demo_b):
            if isinstance(demo, (str, bytes)) \
                    or not isinstance(demo, (list, tuple)) \
                    or any(not isinstance(s, str) for s in demo):
                raise ValueError(
                    "Each demo must be a list of text steps")
        a = list(demo_a)
        b = list(demo_b)
        matcher = difflib.SequenceMatcher(a=a, b=b, autojunk=False)
        params: list[dict] = []
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag == "equal":
                continue
            params.append({
                "parameter": f"param_{len(params) + 1}",
                "change": tag,
                "run_a": a[i1:i2],
                "run_b": b[j1:j2],
                "position": i1,
            })
        return params

    @staticmethod
    def derive_elicitation_questions(steps) -> list[str]:
        """At-capture elicitation questions, NEVER more than
        MAX_ELICITATION_QUESTIONS (5). Derived from steps that
        look variable (placeholders, bracketed slots, or
        ALL-CAPS tokens); generic fallbacks fill to the cap."""
        if isinstance(steps, (str, bytes)) \
                or not isinstance(steps, (list, tuple)) \
                or any(not isinstance(step, str) for step in steps):
            raise ValueError("Steps must be a list of text steps")
        questions: list[str] = []
        for step in steps:
            tokens = re.findall(r"<([^>]+)>|\[([^\]]+)\]",
                                str(step))
            for token in tokens:
                slot = _one_line(token[0] or token[1], cap=100)
                if not slot:
                    continue
                question = f"What value should {slot!r} take?"
                if question not in questions:
                    questions.append(question)
            if len(questions) >= MAX_ELICITATION_QUESTIONS:
                break
        fallbacks = [
            "Who or what is this skill for?",
            "Which folder or app should it use?",
            "What should happen if a step fails?",
            "Is there anything it must never do?",
            "How will you know it worked?",
        ]
        for fallback in fallbacks:
            if len(questions) >= MAX_ELICITATION_QUESTIONS:
                break
            if fallback not in questions:
                questions.append(fallback)
        return questions[:MAX_ELICITATION_QUESTIONS]

    @staticmethod
    def apply_elicitation(questions, answers) -> dict:
        """Bind elicitation answers. Enforced in code: more than
        MAX_ELICITATION_QUESTIONS questions raises ValueError."""
        if isinstance(questions, (str, bytes)) \
                or not isinstance(questions, (list, tuple)) \
                or isinstance(answers, (str, bytes)) \
                or not isinstance(answers, (list, tuple)):
            raise ValueError(
                "Elicitation questions and answers must be lists")
        questions = list(questions)
        answers = list(answers)
        if any(not isinstance(q, str) or not q.strip()
               for q in questions) \
                or any(not isinstance(a, str) for a in answers):
            raise ValueError(
                "Elicitation questions and answers must be text")
        questions = [_one_line(q, cap=500) for q in questions]
        answers = [_one_line(a, cap=2000) for a in answers]
        if len(set(questions)) != len(questions):
            raise ValueError(
                "Elicitation questions must not repeat")
        if len(questions) > MAX_ELICITATION_QUESTIONS:
            raise ValueError(
                f"At-capture elicitation is capped at "
                f"{MAX_ELICITATION_QUESTIONS} questions; "
                f"{len(questions)} were supplied")
        if len(answers) != len(questions):
            raise ValueError(
                "Elicitation answers must match questions one to one")
        return dict(zip(questions, answers))

    # -- editing (SK-5-3)
    def edit_steps(self, name: str, new_steps) -> dict:
        """Edit the on-disk SKILL.md directly, with a .bak backup
        first. No shadow copy of steps exists anywhere else."""
        entry = self._entry(name)
        if entry is None:
            return {"ok": False, "name": name,
                    "error": "No such skill in this library"}
        if entry.get("state") not in ("draft", "quarantined",
                                      "admitted"):
            return {"ok": False, "name": name,
                    "error": f"Skill is {entry.get('state')!r}; "
                             "restore it before editing its steps"}
        skill_dir = self._confined_dir(self.root, entry["name"])
        if skill_dir is None:
            return {"ok": False, "name": name,
                    "error": "Skill directory is outside the library"}
        skill_file = skill_dir / "SKILL.md"
        if skill_file.is_symlink() or not skill_file.is_file():
            return {"ok": False, "name": name,
                    "error": "Skill has no SKILL.md"}
        if entry.get("state") == "admitted" \
                and not self.can_run(entry["name"]) and any(
                    path.relative_to(skill_dir).as_posix()
                    not in ("SKILL.md", ".vyuk.json",
                            "SKILL.md.bak")
                    for path in skill_dir.rglob("*")
                    if path.is_file() or path.is_symlink()):
            return {"ok": False, "name": name,
                    "error": "Skill files changed since it was "
                             "admitted; admit it again before "
                             "editing, so the edit cannot re-pin "
                             "unreviewed files"}
        try:
            new_steps = _clean_steps(new_steps)
        except ValueError as exc:
            return {"ok": False, "name": name, "error": str(exc)}
        try:
            old_text = skill_file.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return {"ok": False, "name": name,
                    "error": "Skill SKILL.md could not be read"}
        front, _body, _findings = fmt.parse_frontmatter(old_text)
        if not isinstance(front, dict):
            front = {}
        front_name = front.get("name")
        if isinstance(front_name, str) and front_name \
                and front_name.casefold() != entry["name"].casefold():
            return {"ok": False, "name": name,
                    "error": "SKILL.md name does not match the "
                             "recorded skill name; nothing was "
                             "edited"}
        store_base.atomic_write(skill_dir / "SKILL.md.bak", old_text)
        description = front.get("description", "") \
            if isinstance(front.get("description"), str) else ""
        license_text = front.get("license", PERSONAL_LICENSE_STAMP) \
            if isinstance(front.get("license"), str) \
            else PERSONAL_LICENSE_STAMP
        metadata = front.get("metadata") \
            if isinstance(front.get("metadata"), dict) else None
        def _is_allowed_tools_key(key):
            return isinstance(key, str) and key.strip().strip(
                "'\"").lower().replace("_", "-") == "allowed-tools"
        extra = {key: value for key, value in front.items()
                 if key not in ("name", "description", "license",
                                "metadata")
                 and not _is_allowed_tools_key(key)
                 and isinstance(value, (str, int, float, bool))}
        dropped = sorted(key for key, value in front.items()
                         if key not in ("name", "description",
                                        "license", "metadata")
                         and (_is_allowed_tools_key(key)
                              or not isinstance(
                                  value, (str, int, float, bool))))
        new_text = _render_skill_md(entry["name"], description,
                                    new_steps,
                                    license_text=license_text,
                                    extra_metadata=metadata,
                                    extra_frontmatter=extra)
        store_base.atomic_write(skill_file, new_text)
        if description:
            entry["description"] = _one_line(description)
        repinned = False
        if entry.get("state") == "admitted":
            pin = self._content_pin(skill_dir)
            entry["admitted_content_sha256"] = pin or ""
            repinned = pin is not None
        self._upsert_entry(entry)
        self._sync_sidecar(skill_dir, entry)
        return {"ok": True, "name": name, "steps": len(new_steps),
                "bak_written": True, "state": entry.get("state"),
                "content_repinned": repinned,
                "frontmatter_dropped": dropped}

    # -- aliases (SK-5-7)
    def add_alias(self, name: str, alias: str) -> dict:
        entry = self._entry(name)
        if entry is None:
            return {"ok": False, "name": name,
                    "error": "No such skill in this library"}
        try:
            self._check_alias_available(alias)
        except ValueError as exc:
            return {"ok": False, "name": name, "error": str(exc)}
        if not isinstance(entry.get("aliases"), list):
            entry["aliases"] = []
        if len(entry["aliases"]) >= 20:
            return {"ok": False, "name": name,
                    "error": "A skill may have at most 20 aliases"}
        entry["aliases"].append(alias)
        self._upsert_entry(entry)
        skill_dir = self._confined_dir(self.root, entry["name"])
        if skill_dir is not None:
            self._sync_sidecar(skill_dir, entry)
        return {"ok": True, "name": name, "alias": alias,
                "aliases": list(entry["aliases"])}

    # -- archive / delete (SK-5-8)
    def archive(self, name: str) -> dict:
        entry = self._entry(name)
        if entry is None:
            return {"ok": False, "name": name,
                    "error": "No such skill in this library"}
        if entry.get("state") not in ("draft", "quarantined",
                                      "admitted"):
            return {"ok": False, "name": name,
                    "error": f"Skill is {entry.get('state')!r}, "
                             "not archivable"}
        skill_dir = self._confined_dir(self.root, entry["name"])
        if skill_dir is None or not skill_dir.is_dir():
            return {"ok": False, "name": name,
                    "error": "Skill directory is missing"}
        prior_state = entry.get("state")
        dest = self.archive_dir / entry["name"]
        if dest.exists() or dest.is_symlink():
            return {"ok": False, "name": name,
                    "error": "An archived copy already exists; "
                             "restore or delete it first, nothing "
                             "was overwritten"}
        shutil.move(str(skill_dir), str(dest))
        entry["state"] = "archived"
        entry["prior_state"] = prior_state
        entry["archived_on"] = date.today().isoformat()
        self._upsert_entry(entry)
        self._sync_sidecar(dest, entry)
        return {"ok": True, "name": name, "state": "archived",
                "archived_on": entry["archived_on"],
                "prior_state": prior_state}

    def restore(self, name: str) -> dict:
        entry = self._entry(name)
        if entry is None or entry.get("state") != "archived":
            return {"ok": False, "name": name,
                    "error": "Skill is not archived"}
        archived_on = entry.get("archived_on", "")
        if entry.get("prior_state") not in ("draft", "quarantined",
                                            "admitted"):
            return {"ok": False, "name": name,
                    "error": "Archived skill record is damaged; "
                             "nothing was restored"}
        try:
            age = (date.today()
                   - date.fromisoformat(archived_on)).days
        except (TypeError, ValueError):
            return {"ok": False, "name": name,
                    "error": "Archived date is unreadable, so the "
                             "recoverable window cannot be "
                             "verified; nothing was restored"}
        if age < 0:
            return {"ok": False, "name": name,
                    "error": "Archived date is in the future, so "
                             "the recoverable window cannot be "
                             "verified; nothing was restored"}
        if age > ARCHIVE_RECOVERABLE_DAYS:
            return {"ok": False, "name": name,
                    "error": f"Archive expired: archived "
                             f"{age} days ago, recoverable for "
                             f"{ARCHIVE_RECOVERABLE_DAYS} days"}
        src = self._confined_dir(self.archive_dir, entry["name"])
        dest = self.root / entry["name"]
        if src is None or not src.is_dir():
            return {"ok": False, "name": name,
                    "error": "Archived directory is missing"}
        if dest.exists() or dest.is_symlink():
            return {"ok": False, "name": name,
                    "error": "A folder with this name already "
                             "exists in the library; move or "
                             "delete it first, nothing was "
                             "overwritten"}
        shutil.move(str(src), str(dest))
        entry["state"] = entry.get("prior_state") or "draft"
        entry.pop("archived_on", None)
        entry.pop("prior_state", None)
        self._upsert_entry(entry)
        self._sync_sidecar(dest, entry)
        result = {"ok": True, "name": name, "state": entry["state"],
                  "can_run": self.can_run(entry["name"])}
        if entry["state"] == "admitted" and not result["can_run"]:
            result["warning"] = (
                "Restored as admitted, but its content changed "
                "while archived, so it cannot run until it is "
                "admitted again.")
        return result

    def true_delete(self, name: str) -> dict:
        """Hard delete: directory, index entry, and cached copy.
        No recovery after this call."""
        if (not isinstance(name, str) or not name
                or name in (".", "..") or "/" in name
                or "\\" in name or Path(name).name != name):
            return {"ok": False, "name": name, "deleted": False,
                    "error": "Not a skill name in this library"}
        if not self.index_status()["readable"]:
            return {"ok": False, "name": name, "deleted": False,
                    "error": "The skills index could not be read; "
                             "nothing was deleted"}
        entry = self._entry(name)
        if entry is not None:
            name = entry["name"]
        recorded = entry is not None or any(
            (base / name / ".vyuk.json").is_file()
            for base in (self.root, self.archive_dir,
                         self.cache_dir))
        if not recorded and any(
                (base / name).exists()
                or (base / name).is_symlink()
                for base in (self.root, self.archive_dir,
                             self.cache_dir)):
            return {"ok": False, "name": name, "deleted": False,
                    "error": "That folder is not a recorded skill; "
                             "nothing was deleted"}
        if not recorded:
            return {"ok": False, "name": name, "deleted": False,
                    "error": "No such skill in this library; "
                             "nothing was deleted"}
        for base in (self.root, self.archive_dir, self.cache_dir):
            candidate = base / name
            if candidate.is_symlink() or candidate.is_file():
                candidate.unlink()
            elif candidate.is_dir():
                if self._confined_dir(base, name) is None:
                    return {"ok": False, "name": name,
                            "deleted": False,
                            "error": "Skill directory is outside "
                                     "the library"}
                shutil.rmtree(candidate)
        self._remove_entry(name)
        return {"ok": True, "name": name, "deleted": True}

    # -- import (SK-5-6)
    def preview_import(self, source_dir) -> dict:
        """Preview BEFORE admit: reads, never writes to the
        library. Imported allowed-tools is reported only as a
        boolean presence flag — the names are never carried."""
        if not isinstance(source_dir, (str, Path)):
            raise ValueError("Import source must be a folder path")
        source = Path(source_dir)
        result = fmt.validate_skill_dir(source)
        steps: list[str] = []
        skill_file = source / "SKILL.md"
        symlinked_skill = skill_file.is_symlink()
        if symlinked_skill:
            return {
                "name": source.name,
                "description": "",
                "steps": [],
                "steps_total": 0,
                "valid": False,
                "findings": [{
                    "code": "symlinked_skill_md",
                    "severity": "error",
                    "message": "Imported SKILL.md is a symlink; "
                               "its target was not read and "
                               "nothing would be imported",
                    "field": "SKILL.md"}],
                "manifest": None,
                "signature_tier_requests": [],
                "allowed_tools_was_present": False,
                "would_write": "",
                "would_state": None,
                "dropped_files": [],
                "dropped_files_total": 0,
            }
        if skill_file.is_file():
            steps = _parse_steps_from_md(
                skill_file.read_text(encoding="utf-8",
                                     errors="replace"))
        raw_text = skill_file.read_text(encoding="utf-8",
                                        errors="replace") \
            if skill_file.is_file() else ""
        _stripped, allowed_present = _strip_allowed_tools_line(raw_text) \
            if raw_text else ("", False)
        dropped = []
        if source.is_dir():
            for path in sorted(source.rglob("*")):
                rel = path.relative_to(source).as_posix()
                if rel != "SKILL.md" and (path.is_file()
                                          or path.is_symlink()):
                    dropped.append(rel)
        preview_name = result.name or source.name
        name_errors = [f for f in fmt.validate_name(
            preview_name, dir_name=preview_name)
            if f.severity == "error"]
        return {
            "name": preview_name,
            "description": _one_line(result.description or ""),
            "steps": steps[:200],
            "steps_total": len(steps),
            "valid": result.valid,
            "findings": [f.to_dict() if hasattr(f, "to_dict") else f
                         for f in result.findings],
            "manifest": result.manifest,
            "signature_tier_requests":
                fmt.signature_tier_requests(result.manifest),
            "allowed_tools_was_present": bool(allowed_present),
            "would_write": "" if name_errors else str(
                self.root / preview_name),
            "would_state": None if name_errors else "quarantined",
            "dropped_files": dropped[:20],
            "dropped_files_total": len(dropped),
        }

    def dry_run_import(self, source_dir) -> dict:
        """Preview + an exact statement of what import would
        write. Writes nothing."""
        preview = self.preview_import(source_dir)
        preview["dry_run"] = True
        preview["writes"] = [
            preview["would_write"] + "/SKILL.md (allowed-tools "
            "stripped)",
            preview["would_write"] + "/.vyuk.json (state sidecar)",
            "index.json entry (state=quarantined, no step text)",
        ] if preview["would_write"] else []
        preview["does_not_write"] = [
            "No funnel tool declarations",
            "No allowed-tools grant of any kind",
        ]
        if preview["dropped_files_total"]:
            preview["does_not_write"].append(
                f"{preview['dropped_files_total']} other file(s) "
                "in the source folder are not copied: "
                + ", ".join(preview["dropped_files"]))
        return preview

    def import_skill(self, source_dir) -> dict:
        """Import into quarantine: DISABLED until explicit
        admit(). Steps readable, runs refused. Imported
        allowed-tools is stripped from the written SKILL.md."""
        if not isinstance(source_dir, (str, Path)):
            return {"ok": False,
                    "error": "Import source must be a folder path"}
        source = Path(source_dir)
        preview = self.preview_import(source)
        name = preview["name"]
        if not name:
            return {"ok": False, "error": "Imported skill has no name"}
        try:
            self._check_name_available(name)
        except ValueError as exc:
            return {"ok": False, "name": name, "error": str(exc)}
        skill_file = source / "SKILL.md"
        if skill_file.is_symlink():
            return {"ok": False, "name": name,
                    "error": "Imported SKILL.md is a symlink; "
                             "nothing was imported"}
        try:
            raw_text = skill_file.read_text(encoding="utf-8") \
                if skill_file.is_file() else ""
        except (OSError, UnicodeDecodeError):
            return {"ok": False, "name": name,
                    "error": "Imported SKILL.md is not readable "
                             "UTF-8 text; nothing was imported"}
        stripped, allowed_present = _strip_allowed_tools_line(raw_text)
        if not raw_text:
            return {"ok": False, "name": name,
                    "error": "Imported skill has no SKILL.md"}
        dest = self.root / name
        dest.mkdir(parents=True, exist_ok=False)
        try:
            store_base.atomic_write(dest / "SKILL.md", stripped)
        except BaseException:
            shutil.rmtree(dest, ignore_errors=True)
            raise
        entry = {"name": name, "state": "quarantined",
                 "aliases": [],
                 "description": preview["description"],
                 "allowed_tools_was_present": bool(allowed_present),
                 "path": str(dest)}
        store_base.save_json_store(
            dest / ".vyuk.json", entry, expect=dict, indent=2)
        self._upsert_entry(entry)
        return {"ok": True, "name": name, "state": "quarantined",
                "allowed_tools_was_present": bool(allowed_present),
                "steps_readable": True, "can_run": False,
                "valid": preview["valid"],
                "dropped_files": preview["dropped_files"],
                "dropped_files_total":
                    preview["dropped_files_total"]}

    # -- export
    def export_skill(self, name: str, dest_path) -> dict:
        """Zip the skill folder to dest_path."""
        entry = self._entry(name)
        if entry is not None and entry.get("state") == "archived":
            return {"ok": False, "name": name,
                    "error": "Skill is archived; restore it "
                             "before exporting"}
        dir_name = entry["name"] if entry is not None else name
        skill_dir = self._confined_dir(self.root, dir_name)
        if skill_dir is None or not skill_dir.is_dir():
            return {"ok": False, "name": name,
                    "error": "No such skill in this library"}
        skill_file = skill_dir / "SKILL.md"
        if skill_file.is_symlink() or not skill_file.is_file():
            return {"ok": False, "name": name,
                    "error": "Skill has no SKILL.md to export"}
        if not isinstance(dest_path, (str, Path)):
            return {"ok": False, "name": name,
                    "error": "Export destination must be a path"}
        dest = Path(dest_path)
        if dest.is_dir():
            return {"ok": False, "name": name,
                    "error": "Export destination is a folder, "
                             "not a zip file path"}
        try:
            if skill_dir.resolve() in dest.resolve().parents:
                return {"ok": False, "name": name,
                        "error": "Export destination is inside "
                                 "the skill folder"}
        except (OSError, RuntimeError):
            return {"ok": False, "name": name,
                    "error": "Export destination could not be "
                             "resolved"}
        replaced = dest.exists()
        dest.parent.mkdir(parents=True, exist_ok=True)
        excluded = []
        included = []
        for path in sorted(skill_dir.rglob("*")):
            rel = path.relative_to(skill_dir).as_posix()
            if path.is_symlink():
                excluded.append(rel)
                continue
            if path.is_file():
                if rel in (".vyuk.json", "SKILL.md.bak") \
                        or _is_secret_export_name(rel):
                    excluded.append(rel)
                    continue
                included.append((path, rel))
        fd, tmp_name = tempfile.mkstemp(
            dir=str(dest.parent), prefix=".vyuk-export-",
            suffix=".tmp")
        os.close(fd)
        tmp_dest = Path(tmp_name)
        try:
            with zipfile.ZipFile(tmp_dest, "w",
                                 compression=zipfile.ZIP_DEFLATED) as zf:
                for path, rel in included:
                    zf.write(path, rel)
            tmp_dest.replace(dest)
        except BaseException:
            tmp_dest.unlink(missing_ok=True)
            raise
        return {"ok": True, "name": name, "zip": str(dest),
                "bytes": dest.stat().st_size,
                "files": [rel for _path, rel in included],
                "excluded_files": excluded,
                "replaced_existing": replaced}
