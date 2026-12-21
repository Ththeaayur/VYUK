"""S3 Gallery (v5.67 Skills track, Leaf 3): first-party-only catalogue.

Launch posture (SK-6.5, ADOPT): the Gallery lists ONLY first-party
signed skills. There is no third-party catalogue admission path in
this module, in any form. Distributing third-party executable skills
creates distributor exposure, and the legal-counsel review of the
distributor position (plan section 14.20) is a HARD GATE that is NOT
cleared. Every refusal below names that gate in plain words.

WHY FIRST-PARTY ONLY (context, not code)
----------------------------------------
Every open voice/app skill store is a graveyard or a cautionary
tale: the Alexa open store, Actions on Google (shut down 13 June
2023), the GPT Store spam flood. The living models are curated
galleries (Apple) and give-away-the-format (Anthropic). VYUK
launches as a curated Gallery, and the open third-party
catalogue idea is REJECTED on that unanimous graveyard
evidence. Nothing in
this module is shaped like a storefront: no catalogue admission
for outsiders, no catalogue listing for outsiders, and no
commercial catalogue flow of any kind.

STANDALONE BY DESIGN — SUPERSEDED, Phase 10 item 10b (#22)
-----------------------------------------------------------
This module USED to import no other VYUK skill module (no Leaf 1
format module, no Leaf 2 gate/signing module): the coordinator was
meant to compose this catalogue model with the signing gate
afterwards, and this module checked ADMISSION POLICY only — source,
signer key-id pin, signature presence, and hash pin — while
cryptographic signature verification lived in the S2 gate/signing
module. That split left a hole: `admission_refusal` checked that a
signature blob was PRESENT, never that it VERIFIED, so any blob
(including the `make_entry` placeholder string) passed as "signed"
— and no caller in the tree ever performed the verification the
design assumed. The L13/L14 fix moves verification INTO `admit()`:
it now verifies the entry's signature cryptographically over the
entry's canonical manifest bytes (skill_signing's
`verify_manifest_signature`, the same primitive the signed-manifest
verifier uses), and refuses when no public key is supplied — a
signature blob on its own proves nothing. `sign_entry` is the
release-time signing step; the signed manifest must be regenerated
+ re-signed at release time (a release step, not a ruling).
No network I/O anywhere in this module: imports are hashlib,
zipfile, copy, base64, and skill_signing (pure stdlib, no network
library). The suite rigs socket/urllib and asserts zero calls, and
scans this source for network imports.

SKILL-RECORD DICT FIELDS (the contract the coordinator wires)
--------------------------------------------------------------
- ``name``: str, skill name, unique within a catalogue.
- ``version``: str, skill version (e.g. "1.2.0").
- ``source``: str, where the entry claims to come from. ONLY
  ``"first-party"`` is admissible in a catalogue. Other values
  seen in the wild: ``"third-party-registry"`` (an outside
  registry), ``"person-to-person"`` (a skill shared person to
  person -- sharing lands through the import gate, preview
  before admit plus dry-run plus quarantine, lands disabled,
  NEVER routed in as a catalogue entry).
- ``signer_key_id``: str or None, the key that signed the entry.
  Must equal the catalogue's pinned signer key-id. A changed
  signer key is a refusal, not a warning.
- ``signature``: str or None, the entry's signature blob. None
  or empty means UNSIGNED, which is a refusal.
- ``capabilities``: list[str], the capability manifest (e.g.
  ``["read_files", "run_command"]``). Capability gains drive
  re-consent on update (see ``propose_update``).
- ``card``: str, the scan-derived card text shown to the user.
- ``steps``: list[str], the readable step list shown to the user.
- ``files``: dict[str, str], the skill's files by filename,
  including ``"SKILL.md"``. File contents are text.
- ``pinned_hashes``: dict[str, str], SHA-256 hex digests of each
  file in ``files``, pinned by the catalogue version. Loading
  verifies content against these pins; a mismatch refuses the
  entry, never loads it hopefully.
- ``export``: dict, the export record (see ``export_record``).

CATALOGUE DICT FIELDS
---------------------
- ``catalogue_version``: str, the catalogue release version.
- ``signer_key_id``: str, the ONE pinned first-party signer key.
- ``source``: str, must be ``"first-party"``. A catalogue whose
  own source is anything else is rejected wholesale.
- ``entries``: list[skill-record dict].
- ``pins`` (optional): dict[name, dict[filename, sha256 hex]].
  When present, a catalogue version pins every entry's hashes at
  the catalogue level too: an entry whose ``pinned_hashes``
  disagree with the catalogue pins for its name is refused.

BEHAVIOURS
----------
- Single-source + pinned: ``load_catalogue`` admits an entry
  only when its source, signer key, signature verification, and
  hashes all check out. Anything else lands in ``refused`` with
  a plain reason. A refused entry is never loaded hopefully.
- Inspect-before-run: ``inspect_entry`` returns the card and
  step list for reading WITHOUT admitting or executing anything.
  It is a pure function: it mutates nothing and records no
  admission.
- Pinned updates only: ``propose_update`` diffs files and
  capabilities, refuses unpinned/unsigned/wrong-key candidates,
  requires re-consent on any capability gain, and allows the
  auto-apply lane ONLY for a no-capability-change update that
  passes a scan (``scan_clean=True``). ``apply_update``
  enforces the consent rule.
- EOL / export promise (SK-6.2 lesson): every catalogue entry
  carries an export record, and ``export_entry`` writes the
  skill as a plain-folder zip -- ``SKILL.md`` plus its files,
  verbatim, in no hostage format -- so the skill keeps working
  even if the Gallery goes away.
- No network I/O anywhere in this module: imports are hashlib,
  zipfile, and copy only. The suite rigs socket/urllib and
  asserts zero calls, and scans this source for network imports.

No catalogue admission, listing, or flow for outside parties
exists here, by design, until the section 14.20 counsel gate is
cleared and the owner rules otherwise.
"""

import base64
import copy
import hashlib
import os
import tempfile
import zipfile
from pathlib import Path

from . import skill_signing as _signing  # Phase 10 item 10b (#22): admit() verifies signatures cryptographically; see the docstring note above

__all__ = [
    "SOURCE_FIRST_PARTY",
    "SOURCE_THIRD_PARTY_REGISTRY",
    "SOURCE_PERSON_TO_PERSON",
    "COUNSEL_GATE_REASON",
    "EXPORT_FORMAT",
    "sha256_text",
    "compute_pinned_hashes",
    "make_entry",
    "sign_entry",
    "verify_entry_signature",
    "export_record",
    "hash_mismatches",
    "verify_hashes",
    "verify_entry_signature",
    "sign_entry",
    "admission_refusal",
    "admit",
    "inspect_entry",
    "diff_update",
    "propose_update",
    "apply_update",
    "export_entry",
    "Gallery",
    "UpdateRefused",
]

SOURCE_FIRST_PARTY = "first-party"
SOURCE_THIRD_PARTY_REGISTRY = "third-party-registry"
SOURCE_PERSON_TO_PERSON = "person-to-person"

# Pinned catalogue signer key-id for this track's first-party
# catalogue. A catalogue dict carries its own signer_key_id;
# this constant is the default pin used by make_entry and by
# the suite's fixtures, so a changed signer key is detectable
# as a mismatch against the catalogue pin.
#
# Tier 7 (E-H4): this value is a LABEL, not a public key — so
# admission can never verify a signature against it, and
# entries pinned to it are refused (fail-closed) with a plain
# reason. A catalogue that wants admission must pin the
# signer's real key-id: the 32-byte Ed25519 public key's hex
# (core/skill_signing.key_id_for_public_key), the value
# sign_entry() writes. No release key is invented here.
FIRST_PARTY_SIGNER_KEY_ID = "vyuk-gallery-first-party-v1"

# Plain reason naming the hard gate, used verbatim by every
# non-first-party refusal so the user always sees WHY, not
# just a bare rejection.
COUNSEL_GATE_REASON = (
    "Refused: only first-party signed skills are admitted to the "
    "Gallery. Third-party catalogue admission needs the section "
    "14.20 legal-counsel review of the distributor position, "
    "which is NOT cleared, so no third-party admission path "
    "ships in this track."
)

EXPORT_FORMAT = "plain-folder-zip"

EXPORT_RECORD_TEMPLATE = {
    "format": EXPORT_FORMAT,
    "works_without_gallery": True,
    "note": (
        "Plain-folder export: SKILL.md plus the skill files, "
        "verbatim, in no hostage format. The skill keeps "
        "working even if the Gallery goes away."
    ),
}


class UpdateRefused(Exception):
    """Raised by apply_update when the update may not proceed."""


def sha256_text(text):
    """SHA-256 hex digest of a text file's contents."""
    if isinstance(text, str):
        text = text.encode("utf-8")
    return hashlib.sha256(text).hexdigest()


def compute_pinned_hashes(files):
    """Pin every file: {filename: sha256 hex}."""
    return {name: sha256_text(content) for name, content in files.items()}


def export_record(entry):
    """The EOL/export record carried by a catalogue entry.

    Returns a fresh dict (never a shared mutable template) so
    callers cannot mutate one entry's record into another's.
    """
    record = copy.deepcopy(EXPORT_RECORD_TEMPLATE)
    record["skill_name"] = entry.get("name")
    record["skill_version"] = entry.get("version")
    record["files"] = sorted((entry.get("files") or {}).keys())
    return record


def make_entry(name, version, capabilities, card, steps, files,
               source=SOURCE_FIRST_PARTY,
               signer_key_id=FIRST_PARTY_SIGNER_KEY_ID,
               signature="signed-by-first-party"):
    """Build a well-formed skill-record dict with hashes pinned.

    ``files`` must include ``"SKILL.md"``. The export record is
    attached by construction, so every entry made this way
    carries the EOL/export promise from birth.

    The default ``signature`` is a PLACEHOLDER, not a
    cryptographic signature: ``admit()`` refuses the entry until
    ``sign_entry()`` signs it with the catalogue key (the
    release-time step). A placeholder proves nothing.
    """
    if "SKILL.md" not in files:
        raise ValueError("a skill record must include SKILL.md")
    entry = {
        "name": name,
        "version": version,
        "source": source,
        "signer_key_id": signer_key_id,
        "signature": signature,
        "capabilities": list(capabilities),
        "card": card,
        "steps": list(steps),
        "files": dict(files),
        "pinned_hashes": compute_pinned_hashes(files),
    }
    entry["export"] = export_record(entry)
    return entry


def hash_mismatches(entry):
    """Filenames whose content disagrees with the pinned hash.

    Also reports pinned files with no content, and content files
    with no pin (an unpinned file is a mismatch: the catalogue
    version pins EVERY entry hash, so a file outside the pin
    set is not loadable).
    """
    if not isinstance(entry, dict):
        return ["<damaged entry>"]
    files = entry.get("files")
    pinned = entry.get("pinned_hashes")
    if not isinstance(files, dict) or not isinstance(pinned, dict) \
            or not files or not pinned:
        return ["<damaged entry>"]
    bad = []
    for name, digest in pinned.items():
        content = files.get(name)
        if not isinstance(name, str) \
                or not isinstance(digest, str) \
                or not isinstance(content, (str, bytes)) \
                or sha256_text(content) != digest:
            bad.append(name if isinstance(name, str)
                       else "<damaged entry>")
    for name in files:
        if name not in pinned:
            bad.append(name if isinstance(name, str)
                       else "<damaged entry>")
    return sorted(set(bad))


def verify_hashes(entry):
    """True only when every file matches its pinned hash."""
    return hash_mismatches(entry) == []


def verify_entry_signature(entry, public_key):
    """True only when ``entry["signature"]`` is a valid Ed25519
    signature over the entry's canonical manifest bytes.

    The signed bytes are ``skill_signing.manifest_bytes()`` of the
    entry's ``pinned_hashes`` — the same canonical form
    ``write_signed_manifest`` signs over — so a catalogue entry is
    verified exactly like a signed skill directory, without a
    directory round-trip. The signature field is base64 of the
    64-byte detached signature (the ``.sig`` sidecar convention).
    ``public_key`` is 32 bytes, or a 64-hex-char str (the trust
    store's ``public_key_hex`` form). Never raises: malformed
    anything reads as unverified.
    """
    try:
        if isinstance(public_key, str):
            public_key = bytes.fromhex(public_key)
        signature = entry.get("signature")
        if not isinstance(signature, str) or not signature.strip():
            return False
        signature_bytes = base64.b64decode(signature.strip(),
                                           validate=True)
        manifest = entry.get("pinned_hashes") or {}
        if not isinstance(manifest, dict):
            return False
        return bool(_signing.verify_manifest_signature(
            public_key, manifest, signature_bytes))
    except Exception:  # noqa: BLE001 — malformed anything is unverified
        return False


def sign_entry(entry, seed):
    """Sign an entry's pinned hashes with an externally supplied
    32-byte seed; stores the base64 detached signature in
    ``entry["signature"]`` and returns it. Release-time use only:
    the seed is supplied by the caller and never stored. The
    signed bytes are the canonical manifest bytes of the entry's
    ``pinned_hashes`` — the same form ``verify_entry_signature``
    checks — so the signed manifest must be regenerated +
    re-signed whenever the entry's files change (release step).
    """
    signature = _signing.sign_manifest_bytes(
        seed, entry.get("pinned_hashes") or {})
    entry["signature"] = base64.b64encode(signature).decode("ascii")
    return entry["signature"]


def admission_refusal(entry, catalogue_signer_key_id, public_key=None):
    """Plain reason the entry may NOT be admitted, or None.

    Check order is deliberate: source first (the counsel-gate
    refusal is the headline for every outside entry), then
    signature presence, then signer-key pin, then hash pin, then
    cryptographic verification of the signature over the pinned
    hashes (Phase 10 item 10b, #22 — presence alone used to pass
    any blob as "signed"). Verification runs AFTER the hash pin:
    the signature covers the pins, so it is only meaningful once
    the files match the pins. ``public_key`` is the catalogue's
    pinned public key (32 bytes, or 64-hex-char str); without it
    the signature cannot be verified and the entry is refused —
    fail-closed, never presence-only.
    """
    if not isinstance(entry, dict):
        return "Refused: damaged catalogue entry."
    source = entry.get("source")
    if source != SOURCE_FIRST_PARTY:
        if source == SOURCE_PERSON_TO_PERSON:
            return (
                COUNSEL_GATE_REASON + " A person-to-person shared "
                "skill is not a catalogue entry: sharing lands "
                "through the import gate (preview before admit, "
                "dry-run, quarantine, lands disabled), never "
                "routed in as a catalogue entry."
            )
        return COUNSEL_GATE_REASON
    if not entry.get("signature"):
        return (
            "Refused: unsigned entry. Only first-party signed "
            "skills are admitted to the Gallery, and this entry "
            "carries no signature."
        )
    if entry.get("signer_key_id") != catalogue_signer_key_id:
        return (
            "Refused: signer key does not match the catalogue "
            "pin. The entry's signer key changed, so it is not "
            "admitted under the pinned first-party key."
        )
    files = entry.get("files")
    if not isinstance(files, dict) \
            or not isinstance(files.get("SKILL.md"), (str, bytes)) \
            or not files.get("SKILL.md"):
        return (
            "Refused: entry carries no SKILL.md content, so "
            "there is no skill to admit."
        )
    bad = hash_mismatches(entry)
    if bad:
        return (
            "Refused: hash mismatch for file(s): %s. The "
            "catalogue version pins every entry hash; a "
            "mismatched entry is refused, never loaded "
            "hopefully." % ", ".join(bad)
        )
    if public_key is None:
        return (
            "Refused: the entry's signature cannot be verified — "
            "no catalogue public key was supplied. A signature "
            "blob on its own proves nothing; only a signature "
            "that verifies against the catalogue's pinned public "
            "key admits an entry."
        )
    if not verify_entry_signature(entry, public_key):
        return (
            "Refused: the entry's signature does not verify "
            "against the catalogue's public key (wrong key, or a "
            "file changed after signing). The entry is not "
            "admitted under the pinned first-party key."
        )
    return None


def admit(entry, catalogue_signer_key_id, public_key=None):
    """Admit-or-refuse for one entry: (admitted, reason|None).

    ``public_key`` is the catalogue's pinned public key (32 bytes,
    or 64-hex-char str). It is REQUIRED for admission: without it
    the signature cannot be verified and the entry is refused.
    """
    reason = admission_refusal(entry, catalogue_signer_key_id,
                               public_key=public_key)
    return (reason is None, reason)


def inspect_entry(entry):
    """Inspect-before-run: card + step list for reading only.

    Pure: returns fresh copies, mutates nothing, admits
    nothing, executes nothing. Callers show this to the user
    BEFORE any admission decision.
    """
    if not isinstance(entry, dict):
        entry = {}

    def _text_list(value):
        if not isinstance(value, (list, tuple)):
            return []
        return [item for item in value if isinstance(item, str)]

    def _clean(value):
        if not isinstance(value, str):
            return value
        cleaned = "".join(
            ch for ch in value
            if ord(ch) >= 32 and ord(ch) != 127
            and ch not in "\u200e\u200f\u202a\u202b\u202c"
            "\u202d\u202e\u2066\u2067\u2068\u2069")
        return " ".join(cleaned.split())[:1000]

    return {
        "name": _clean(entry.get("name")),
        "version": _clean(entry.get("version")),
        "source": _clean(entry.get("source")),
        "card": _clean(entry.get("card")),
        "steps": [_clean(step)
                  for step in _text_list(entry.get("steps"))],
        "capabilities": _text_list(entry.get("capabilities")),
        "admitted": False,
    }


def diff_update(old, new):
    """Diff two entries: files + capability delta.

    Returns added/removed/changed files, added/removed
    capabilities, and the two summary flags the update rules
    turn on: ``capability_gain`` (any capability added) and
    ``content_changed`` (any file added, removed, or changed).
    """
    if not isinstance(old, dict):
        old = {}
    if not isinstance(new, dict):
        new = {}
    old_files = old.get("files") \
        if isinstance(old.get("files"), dict) else {}
    new_files = new.get("files") \
        if isinstance(new.get("files"), dict) else {}

    def _caps(entry):
        value = entry.get("capabilities")
        if not isinstance(value, (list, tuple, set, frozenset)):
            return set()
        return {cap for cap in value if isinstance(cap, str)}

    old_caps = _caps(old)
    new_caps = _caps(new)
    files_added = sorted(set(new_files) - set(old_files))
    files_removed = sorted(set(old_files) - set(new_files))
    files_changed = sorted(
        name for name in set(old_files) & set(new_files)
        if old_files[name] != new_files[name]
    )
    caps_added = sorted(new_caps - old_caps)
    caps_removed = sorted(old_caps - new_caps)
    return {
        "files_added": files_added,
        "files_removed": files_removed,
        "files_changed": files_changed,
        "capabilities_added": caps_added,
        "capabilities_removed": caps_removed,
        "capability_gain": bool(caps_added),
        "content_changed": bool(files_added or files_removed or files_changed),
    }


def propose_update(old, new, catalogue_signer_key_id, scan_clean,
                   scan_verified=False, public_key=None):
    """Propose a pinned update, with its consent requirement.

    Rules (same rule as the import gate):
    - The candidate must itself be admissible (first-party,
      signed, pinned key, hashes verify, and -- when the
      catalogue carries pins for it -- matching the catalogue
      pins). Otherwise the proposal is invalid with a reason.
      "Signed" means cryptographically verified against
      ``public_key`` (Phase 10 item 10b, #22); without the key
      the candidate is refused, like ``admit()`` refuses.
    - ``requires_reconsent`` is True on ANY capability gain.
    - The auto-apply lane is open ONLY when there is no
      capability gain AND the scan is clean AND the scan was
      verified (``scan_verified`` — Tier 7, L7: a bare
      caller-supplied ``scan_clean`` bool is a claim, not
      evidence, so it no longer opens the lane on its own; the
      caller that actually ran the scan passes
      ``scan_verified=True``). A dirty or unverified scan
      closes the lane.
    - The diff is always shown, even for auto-apply updates.
    """
    admitted, reason = admit(new, catalogue_signer_key_id,
                             public_key=public_key)
    if not admitted:
        return {
            "valid": False,
            "reason": reason,
            "diff": diff_update(old, new),
            "requires_reconsent": True,
            "auto_apply_allowed": False,
        }
    diff = diff_update(old, new)
    requires_reconsent = diff["capability_gain"]
    auto_apply_allowed = ((not diff["capability_gain"])
                          and scan_clean is True
                          and scan_verified is True)
    return {
        "valid": True,
        "reason": None,
        "diff": diff,
        "requires_reconsent": requires_reconsent,
        "auto_apply_allowed": auto_apply_allowed,
    }


def apply_update(old, proposal, consent_given=False):
    """Apply a proposed update, enforcing the consent rule.

    Raises UpdateRefused when the proposal is invalid, when
    re-consent is required and not given, or when the
    auto-apply lane is claimed without a clean scan. Returns
    the NEW entry dict (the caller supplies it via the
    proposal's ``new_entry`` key -- see Gallery.update).
    """
    if not isinstance(proposal, dict) \
            or proposal.get("valid") is not True:
        reason = proposal.get("reason") \
            if isinstance(proposal, dict) else None
        raise UpdateRefused(reason or "invalid update proposal")
    if proposal.get("requires_reconsent") is True \
            and consent_given is not True:
        raise UpdateRefused(
            "Re-consent required: this update gains capabilities "
            "(%s). It may not apply without the user's consent."
            % ", ".join(proposal["diff"]["capabilities_added"])
        )
    # Tier 7 (L6): an explicit user consent overrides the
    # dirty/unverified-scan auto-apply refusal for a
    # no-capability-gain update — the user was shown the diff
    # and chose to apply it anyway. Without consent the lane
    # stays closed.
    if proposal.get("requires_reconsent") is not True \
            and proposal.get("auto_apply_allowed") is not True \
            and consent_given is not True:
        raise UpdateRefused(
            "Auto-apply not allowed: no capability change but "
            "the scan was not clean, so this update needs "
            "explicit consent."
        )
    new_entry = proposal.get("new_entry")
    if new_entry is None:
        raise UpdateRefused("proposal carries no new entry to apply")
    return copy.deepcopy(new_entry)


def export_entry(entry, zip_path):
    """Export an entry as a plain-folder zip (no hostage format).

    The zip contains ``SKILL.md`` plus every file in the entry,
    verbatim, at the zip root -- so unzipping yields a plain
    folder that works without the Gallery. Returns the path
    written. Refuses entries whose hashes do not verify, so an
    export can never launder a tampered skill.
    """
    if not verify_hashes(entry):
        raise ValueError(
            "refused export: hash mismatch for file(s): %s"
            % ", ".join(hash_mismatches(entry))
        )
    files = entry.get("files") or {}
    if "SKILL.md" not in files:
        raise ValueError("refused export: entry has no SKILL.md")
    # Tier 7 (L4): zip-slip — a filename carrying ``..`` or an
    # absolute path would escape the export folder on unzip.
    for name in files:
        parts = name.replace("\\", "/").split("/") \
            if isinstance(name, str) else []
        if not isinstance(name, str) or not name \
                or name.startswith(("/", "\\")) \
                or ".." in parts or "" in parts \
                or ":" in parts[0] \
                or any(ord(ch) < 32 or ord(ch) == 127
                       for ch in name):
            raise ValueError(
                "refused export: unsafe filename %r in entry" % name)
    dest = Path(zip_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(dest.parent), prefix=".vyuk-gallery-",
        suffix=".tmp")
    os.close(fd)
    try:
        with zipfile.ZipFile(tmp_name, "w",
                             zipfile.ZIP_DEFLATED) as zf:
            for name in sorted(files):
                zf.writestr(name, files[name])
        Path(tmp_name).replace(dest)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise
    return zip_path


class Gallery:
    """A single-source, pinned first-party catalogue.

    ``load_catalogue`` splits a catalogue dict into admitted
    entries and refused entries with plain reasons. A refused
    entry is NEVER in ``admitted`` -- there is no hopeful load.
    """

    def __init__(self, catalogue):
        if not isinstance(catalogue, dict):
            catalogue = {}
        self.catalogue_version = catalogue.get("catalogue_version")
        self.signer_key_id = catalogue.get("signer_key_id")
        self.source = catalogue.get("source")
        self.admitted = []
        self.refused = []
        self._admitted_names = set()
        entries = catalogue.get("entries")
        if not isinstance(entries, (list, tuple)):
            entries = []
        if self.source != SOURCE_FIRST_PARTY:
            for entry in entries:
                name = entry.get("name") \
                    if isinstance(entry, dict) else None
                self.refused.append((name, COUNSEL_GATE_REASON))
            return
        pins = catalogue.get("pins")
        if not isinstance(pins, dict):
            pins = {}
        for entry in entries:
            if not isinstance(entry, dict):
                self.refused.append(
                    (None, "Refused: damaged catalogue entry."))
                continue
            name = entry.get("name")
            # Tier 7 (L5): duplicate entry names no longer
            # silently coexist (inspect/update hit the first
            # match) — the second entry with a name is refused.
            folded = name.casefold() \
                if isinstance(name, str) else None
            if folded is not None and (
                    folded in self._admitted_names or any(
                        isinstance(n, str)
                        and n.casefold() == folded
                        for n, _r in self.refused)):
                self.refused.append((
                    name,
                    "Refused: duplicate entry name %r in this "
                    "catalogue — names are unique, so the second "
                    "entry with this name is refused, never "
                    "loaded alongside the first." % name,
                ))
                continue
            catalogue_pin = pins.get(name)
            if catalogue_pin is not None and entry.get("pinned_hashes") != catalogue_pin:
                self.refused.append((
                    name,
                    "Refused: catalogue pin mismatch for %s. The "
                    "catalogue version pins every entry hash; "
                    "this entry's hashes disagree with the "
                    "catalogue pin, so it is refused, never "
                    "loaded hopefully." % name,
                ))
                continue
            admitted, reason = admit(entry, self.signer_key_id)
            if admitted:
                self.admitted.append(copy.deepcopy(entry))
                if isinstance(name, str):
                    self._admitted_names.add(name.casefold())
            else:
                self.refused.append((name, reason))

    def inspect(self, name):
        """Inspect-before-run for an admitted entry, by name.

        Reading the card + steps does not change admission
        state: the entry was already admitted at load, and
        inspecting it admits nothing new and executes nothing.
        """
        for entry in self.admitted:
            if entry.get("name") == name:
                return inspect_entry(entry)
        return None

    def update(self, name, candidate, scan_clean, consent_given=False,
               scan_verified=False):
        """Propose + apply a pinned update for an admitted entry.

        Returns (new_entry, proposal). Raises UpdateRefused
        when the update may not proceed. ``scan_verified`` is
        the Tier 7 (L7) flag: only a scan the caller actually
        ran opens the auto-apply lane.
        """
        for entry in self.admitted:
            if entry.get("name") == name:
                if not isinstance(candidate, dict) \
                        or candidate.get("name") != name:
                    raise UpdateRefused(
                        "update candidate is a different skill "
                        "than %r; an update cannot swap identity"
                        % name)
                proposal = propose_update(
                    entry, candidate, self.signer_key_id, scan_clean,
                    scan_verified=scan_verified)
                proposal["new_entry"] = candidate
                new_entry = apply_update(entry, proposal,
                                         consent_given=consent_given)
                entry.clear()
                entry.update(copy.deepcopy(new_entry))
                return new_entry, proposal
        raise UpdateRefused("no admitted entry named %r to update" % name)
