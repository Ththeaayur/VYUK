"""Wave 3 distribution hardening (3b) — CODE and SUPPORT only.
Stdlib only, no network, no hosting, no signing, no paid CI.

What this module is:
  * Installer-validation SUPPORT: the Windows compile checklist,
    the clean-machine install checklist, and the uninstall
    checklist (R4-G), as data the owner or free-minutes CI works
    through. It does NOT compile a Windows installer here, and
    it does not claim one compiles.
  * Minimal-update-feed CODE without hosting (D-7): a feed
    manifest can be parsed and structurally validated from a
    local file, and a release entry can be checked for the fields
    a real feed needs. No feed is hosted, fetched, or served here;
    the bucket/host decision is deferred and stays deferred.
  * Crash-report path in EXPLICIT-SEND-ONLY shape: a crash dump
    is written locally, listed locally, and sent ONLY when the
    caller passes explicit_send=True AND injects a transport.
    With no transport, or without the explicit flag, sending
    refuses. Nothing here ever uploads silently.
  * Matrix completion support: a matrix row can be recorded only
    with its source (lab vs owner run) stated. A lab row never
    masquerades as an owner row, and a row with no source is
    refused.

GATED, named here and never asserted (R4-G, §3.3):
  * Sandbox / Hyper-V availability — UNKNOWN, because the owner's
    Windows edition is unknown.
  * The Zone.Identifier claim — TO-BE-CHECKED on his machine.
    Review 4's memory of it is not a verified fact.
Both appear in every R4-G checklist this module produces, marked
GATED, so a checklist can never be read as clearing them.

Deferred, never built here: EV/OV signing (builds stay unsigned
in fact), feed bucket/host, paid CI beyond free minutes, HSM,
and any Flow use (Hosted-Flow terms interaction still owed).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
import uuid

from . import store_base

GATED_R4G = {
    "sandbox_hyperv_availability": (
        "GATED: UNKNOWN — the owner's Windows edition is unknown, "
        "so Sandbox / Hyper-V availability cannot be asserted"
    ),
    "zone_identifier_claim": (
        "GATED: TO-BE-CHECKED on his machine — Review 4's memory "
        "of the Zone.Identifier claim is not a verified fact"
    ),
}

INSTALLER_CHECKLIST = [
    "Compile the installer on Windows (owner's machine or free-minutes CI only)",
    "Install over the same existing folder, without wiping .env or models",
    "Confirm version and About line on the installed build",
    "Confirm no integrity warning on first launch",
    "Confirm the previous version's data still loads",
]

CLEAN_MACHINE_CHECKLIST = [
    "First run on a clean machine shows first-run guidance, not a crash",
    "No step assumes a file from a previous install",
    "Uninstall removes the installed files and leaves user data handling explicit",
]

FEED_REQUIRED_FIELDS = ("version", "url", "sha256", "notes")


def installer_validation_checklist() -> dict:
    """R4-G installer + clean-machine + uninstall checklists, with
    the two gated unknowns attached, never cleared."""
    return {
        "installer": list(INSTALLER_CHECKLIST),
        "clean_machine": list(CLEAN_MACHINE_CHECKLIST),
        "uninstall": [
            "Uninstall script removes installed files",
            "Uninstall states what happens to user data, explicitly",
            "Uninstall does not silently delete .env or models",
        ],
        "gated": dict(GATED_R4G),
        "signing": "DEFERRED: builds stay unsigned in fact until EV/OV signing is bought",
        "feed_hosting": "DEFERRED: no feed bucket/host; feed code here is local-only",
    }


def validate_feed_manifest(manifest: dict) -> dict:
    """Structural validation of a local update-feed manifest.

    Checks required fields and sha256 shape only. This is NOT a
    trust verdict on a remote feed: it proves nothing about a
    host, a signature, or a download, and it fetches nothing."""
    if not isinstance(manifest, dict):
        return {"ok": False, "reason": "manifest is not an object"}
    releases = manifest.get("releases")
    if not isinstance(releases, list):
        return {"ok": False, "reason": "manifest has no releases list"}
    problems = []
    for entry in releases:
        if not isinstance(entry, dict):
            problems.append("release entry is not an object")
            continue
        for field in FEED_REQUIRED_FIELDS:
            if not entry.get(field):
                problems.append(f"release missing field '{field}'")
        digest = str(entry.get("sha256", ""))
        if digest and (len(digest) != 64 or
                       any(c not in "0123456789abcdef" for c in digest.lower())):
            problems.append("release sha256 is not a 64-hex digest")
    return {"ok": not problems, "problems": problems,
            "releases": len(releases),
            "note": "structural only; no host, signature, or download is verified here"}


def feed_entry_for(version: str, url: str, file_bytes: bytes,
                   notes: str = "") -> dict:
    """Build one feed entry for a local file, with its real sha256.
    Building the entry does not publish, host, or serve it."""
    return {"version": version, "url": url,
            "sha256": hashlib.sha256(file_bytes).hexdigest(),
            "notes": notes}


class CrashReports:
    """Explicit-send-only crash reports, stored locally.

    Dumps live in the given directory as JSON files. ``send`` does
    nothing unless the caller passes explicit_send=True AND an
    injected ``transport`` callable; with no transport it reports
    'no-transport' and sends nothing. A dump is never uploaded by
    construction, by a timer, or by a crash handler here.

    Gaps batch (C-01/C-02) — two hardenings, both in this class:
    * Collision-proof filenames: the dump name carries a random
      suffix and the file is created with O_EXCL, so two crashes
      in the same second NEVER overwrite each other — the second
      gets its own file (the old second-resolution name + open
      "w" overwrote silently).
    * Allowlisted + recursively sanitized payloads: a dump
      carries exactly the keys error/context/at, every nesting
      level is scrubbed (sensitive key names at every level,
      secret-shaped text inside strings, including the error
      string itself), and ``preview_dump`` returns exactly the
      payload ``send`` transmits — the user sees the sanitized
      report before anything is sent. Over-redaction is
      deliberate: a crash report that drops a benign long token
      is safe; one that ships a secret is not.
    """

    def __init__(self, dump_dir: str):
        self.dump_dir = str(dump_dir)
        os.makedirs(self.dump_dir, exist_ok=True)

    def write_dump(self, *, error: str, context: dict | None = None) -> str:
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        payload = sanitize_report(str(error), context, stamp=stamp)
        path, handle = _unique_dump_file(self.dump_dir, stamp)
        with handle:
            json.dump(payload, handle)
        return path

    def list_dumps(self) -> list:
        return sorted(
            os.path.join(self.dump_dir, name)
            for name in os.listdir(self.dump_dir)
            if name.startswith("crash-") and name.endswith(".json"))

    def preview_dump(self, path: str) -> dict:
        """The EXACT payload ``send`` would transmit for this dump.

        The stored file is re-sanitized on read, so a dump written
        before the gaps batch (possibly carrying secrets) is
        sanitized at preview/send time too, and preview == sent
        by construction — both go through this function.
        """
        if not os.path.isfile(path):
            raise FileNotFoundError(f"dump file not found: {path}")
        with open(path, encoding="utf-8") as handle:
            payload = json.load(handle)
        if not isinstance(payload, dict):
            raise ValueError("dump file is not a JSON object")
        return sanitize_report(
            payload.get("error", ""), payload.get("context"),
            stamp=payload.get("at", ""))

    def send(self, path: str, *, explicit_send: bool,
             transport=None) -> dict:
        if not explicit_send:
            return {"sent": False,
                    "reason": "send requires explicit_send=True"}
        if transport is None:
            return {"sent": False, "reason": "no-transport: dump stays local"}
        if not os.path.isfile(path):
            return {"sent": False, "reason": "dump file not found"}
        try:
            payload = self.preview_dump(path)
        except Exception as e:  # noqa: BLE001 — never send unsanitized
            return {"sent": False,
                    "reason": f"dump could not be previewed: {e}"}
        transport(payload)
        return {"sent": True, "path": path}


# --- Gaps batch (C-01/C-02): crash-dump filename + sanitization ---

_SENSITIVE_KEY_WORDS = (
    "key", "token", "secret", "password", "passwd", "auth",
    "credential", "bearer", "private", "passphrase", "cookie",
    "authorization",
)
_SENSITIVE_KEY_EXACT = frozenset({"pin", "otp", "passcode"})

# Secret-shaped text inside otherwise ordinary strings. Each
# pattern replaces only the secret part, keeping the surrounding
# words so the report stays readable.
_CREDENTIAL_ASSIGN_RE = re.compile(
    r"(?i)\b([a-z0-9_-]*(?:api[_-]?key|access[_-]?token"
    r"|auth[_-]?token|refresh[_-]?token|id[_-]?token|token|secret"
    r"|password|passwd|passphrase|bearer|pin|otp|passcode|cookie"
    r"|authorization))\b\s*[:=]\s*(\"[^\"]*\"|'[^']*'|\S+)")
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9_\-\.~+/=]+")
_BASIC_AUTH_RE = re.compile(
    r"(?i)(\bAuthorization\s*:\s*Basic\s+)\S+")
_URL_CREDENTIAL_RE = re.compile(r"(?i)(://[^:/@\s]+:)[^@\s]+@")
_LONG_TOKEN_RE = re.compile(r"[A-Za-z0-9_\-]{32,}")
_PREFIXED_TOKEN_RE = re.compile(
    r"\b(?:sk_live_|sk_test_|rk_live_|rk_test_|whsec_|glpat-"
    r"|xoxa-|xoxr-|ghs_|ghr_|dop_v1_)[A-Za-z0-9_\-]{8,}"
    r"|\b(?:npm_|hf_)[A-Za-z0-9_\-]{16,}"
    r"|\bSG\.[A-Za-z0-9_\-]{16,}(?:\.[A-Za-z0-9_\-]+)?")

# Loophole batch 3 (L-33): credential shapes the original scrub
# missed — a password in a run_command lands in the receipt, the
# archive and the backup unless these are masked too.
# * `-u user:pass` / `--user user:pass` (curl / basic-auth flag):
#   the value must contain a colon, so `python -u script.py`
#   (a bare flag) never matches.
_BASIC_AUTH_FLAG_RE = re.compile(
    r"(?i)(--user(?:name)?(?:\s+|=)|-u\s+)"
    r"(\"[^\"]*:[^\"]*\"|'[^']*:[^']*'|[^\s\"']+:[^\s\"']+)")
# * `--password <value>` / `--password=<value>` / `-p <value>`.
_PASSWORD_FLAG_RE = re.compile(
    r"(?i)(--password(?:\s+|=)|-p\s+)"
    r"(\"[^\"]*\"|'[^']*'|\S+)")
# * `password is X` / `passphrase is X` (prose — the assign rule
#   above only covers `password:` / `password=`).
_PASSWORD_IS_RE = re.compile(
    r"(?i)\b(password|passwd|passphrase|api[_-]?key|secret|pin"
    r"|otp|passcode|token)\b\s+is\s+"
    r"(\"[^\"]*\"|'[^']*'|\S+)")
# * Bare `user:pass@host` with no URL scheme in front of it.
#   The password may itself contain "@" (it is matched greedily
#   up to the LAST "@" before the host), so `alice:MyP@ss123@`
#   still masks. The host must carry a dot (or be localhost) so
#   `word: word` prose and `host:port` never match; the lookbehind
#   keeps the URL rule's already-scrubbed `://user:[redacted]@`
#   untouched, and the scheme lookahead keeps a `mailto:` /
#   `tel:` URI from reading as a credential (its "user" would be
#   the scheme word).
_BARE_CREDENTIAL_RE = re.compile(
    r"(?i)(?<![\w/.:-])(?!(?:mailto|tel|sms):)"
    r"([A-Za-z0-9._%+\-]+):([^\s]+)@"
    r"([A-Za-z0-9.\-]*\.[A-Za-z]{2,}|localhost)")


def _scrub_text(text: str) -> str:
    """Remove secret-shaped values from one string, keeping prose."""
    text = _CREDENTIAL_ASSIGN_RE.sub(r"\1: [redacted]", text)
    text = _BEARER_RE.sub("Bearer [redacted]", text)
    text = _BASIC_AUTH_RE.sub(r"\1[redacted]", text)
    text = _URL_CREDENTIAL_RE.sub(r"\1[redacted]@", text)
    text = _BASIC_AUTH_FLAG_RE.sub(r"\1[redacted]", text)
    text = _PASSWORD_FLAG_RE.sub(r"\1[redacted]", text)
    text = _PASSWORD_IS_RE.sub(r"\1 is [redacted]", text)
    text = _BARE_CREDENTIAL_RE.sub(r"\1:[redacted]@\3", text)
    text = _PREFIXED_TOKEN_RE.sub("[redacted]", text)
    text = _LONG_TOKEN_RE.sub(_long_token_replacement, text)
    return text


def _contains_secret_shaped(text: str) -> bool:
    if not isinstance(text, str) or not text:
        return False
    step = 8192
    overlap = 1024
    start = 0
    while start < len(text):
        chunk = text[start:start + step + overlap]
        if _scrub_text(chunk) != chunk:
            return True
        if start + step >= len(text):
            break
        start += step
    return False


def _long_token_replacement(match) -> str:
    token = match.group(0)
    segments = [seg for seg in re.split(r"[-_]+", token) if seg]
    if len(segments) > 1 and all(
            (seg.isalpha() and seg.islower()) or seg.isdigit()
            for seg in segments):
        return token
    return "[redacted]"


def _sanitize_value(value):
    """Recursively sanitize one value: sensitive key names at
    EVERY nesting level become [redacted]; strings are scrubbed
    of secret-shaped text; numbers/bools/None pass through.

    Loophole batch 3 (L-33): a dict whose values NAME a
    credential — {"key": "my_password", "value": "hunter2"} —
    carries the secret in a SIBLING value, under a generic key
    ("value") no key-name rule can see. When a string value in
    the dict names a credential (token-exact, so "author" and
    "spinning" never trigger), every OTHER string value in that
    dict is masked: it is the credential itself. The naming value
    is kept — it says WHAT was refused, not the secret — but
    scrubbed, so an embedded shape in it ("password is hunter2")
    still masks. A command that merely mentions the word
    ("grep password file.txt") is the naming value itself, so it
    is kept in full: the audit trail keeps the command."""
    if isinstance(value, dict):
        naming_keys = {k for k, item in value.items()
                       if isinstance(item, str)
                       and (str(k).lower() == "key"
                            or not any(
                                word in str(k).lower()
                                for word in _SENSITIVE_KEY_WORDS))
                       and _value_names_credential(item)}
        out = {}
        for key, item in value.items():
            if key in naming_keys:
                out[key] = _scrub_text(item) \
                    if isinstance(item, str) else _sanitize_value(item)
                continue
            lowered = str(key).lower()
            segments = {part for part in
                        re.split(r"[^a-z0-9]+", lowered) if part}
            if segments & _SENSITIVE_KEY_EXACT or any(
                    word in lowered
                    for word in _SENSITIVE_KEY_WORDS):
                out[key] = "[redacted]"
            elif naming_keys and isinstance(item, str):
                out[key] = "[redacted]"
            else:
                out[key] = _sanitize_value(item)
        return out
    if isinstance(value, (list, tuple)):
        return [_sanitize_value(item) for item in value]
    if isinstance(value, str):
        return _scrub_text(value)
    return value


# Credential words as whole tokens (loophole batch 3, L-33): a
# VALUE that names a credential — "my_password", "api key" —
# marks its dict. Deliberately narrower than
# _SENSITIVE_KEY_WORDS: "key", "auth" and "private" are ordinary
# words as values ("the key point is…"), so they do not trigger.
_CREDENTIAL_VALUE_WORDS = frozenset({
    "password", "passwd", "passphrase", "token", "secret",
    "credential", "credentials", "apikey", "pin", "passcode",
    "bearer", "privatekey", "accesstoken", "refreshtoken",
    "otp", "sessiontoken",
})


def _value_names_credential(text: str) -> bool:
    """True when one string value names a credential (whole-token
    match on the credential words above)."""
    normalized = str(text or "").lower()
    tokens = re.split(r"[^a-z0-9]+", normalized)
    if (any(char.isdigit() for char in normalized)
            or any(len(token) > 20 for token in tokens)):
        return False
    return any(t in _CREDENTIAL_VALUE_WORDS for t in tokens)


def _dict_names_credential(mapping: dict) -> bool:
    """True when any string value in `mapping` names a credential.
    Used by the confirm gate's summarize_args, so both share one
    definition of "this call's args name a credential"."""
    return any(isinstance(item, str)
               and _value_names_credential(item)
               for item in mapping.values())


def sanitize_report(error: str, context: dict | None, *,
                    stamp: str = "") -> dict:
    """The allowlisted crash-report payload: exactly the keys
    error/context/at, fully sanitized. Anything else a caller
    tries to smuggle in is dropped, not carried."""
    return {
        "error": _scrub_text(str(error)),
        "context": _sanitize_value(context or {}),
        "at": str(stamp),
    }


def _unique_dump_file(dump_dir: str, stamp: str):
    """Create a new dump file with O_EXCL (C-01): the name carries
    a random suffix, and exclusive-create guarantees a second
    dump in the same second never overwrites the first — on a
    (near-impossible) suffix collision it retries with a fresh
    suffix, then falls back to a counter. Returns (path, handle).
    """
    for _ in range(100):
        path = os.path.join(
            dump_dir, f"crash-{stamp}-{uuid.uuid4().hex[:8]}.json")
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            return path, os.fdopen(fd, "w", encoding="utf-8")
        except FileExistsError:
            continue
    counter = 0
    while True:
        counter += 1
        path = os.path.join(
            dump_dir, f"crash-{stamp}-c{counter}.json")
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            return path, os.fdopen(fd, "w", encoding="utf-8")
        except FileExistsError:
            continue


class MatrixBook:
    """Matrix completion support. Every row carries its source.

    ``source`` must be 'owner' (a run on his machine, his verdict)
    or 'lab' (a run in this environment). Lab rows are stored
    marked lab and can never be re-labelled owner; a row with no
    source is refused outright."""

    def __init__(self, book_path: str):
        self.book_path = str(book_path)
        directory = os.path.dirname(os.path.abspath(book_path))
        if directory:
            os.makedirs(directory, exist_ok=True)

    def _load(self) -> list:
        try:
            with open(self.book_path, encoding="utf-8") as handle:
                data = json.load(handle)
            return data if isinstance(data, list) else []
        except (OSError, ValueError):
            return []

    def record(self, row_id: str, result: str, *, source: str,
               note: str = "") -> dict:
        if source not in ("owner", "lab"):
            return {"recorded": False,
                    "reason": "source must be 'owner' or 'lab'"}
        rows = self._load()
        entry = {"row": row_id, "result": result, "source": source,
                 "note": note, "at": time.time()}
        rows.append(entry)
        store_base.save_json_store(
            self.book_path, rows, expect=list)
        return {"recorded": True, "entry": entry}

    def owner_rows(self) -> list:
        return [row for row in self._load() if row["source"] == "owner"]

    def summary(self) -> dict:
        rows = self._load()
        return {"total": len(rows),
                "owner": sum(1 for r in rows if r["source"] == "owner"),
                "lab": sum(1 for r in rows if r["source"] == "lab"),
                "note": "only owner rows count toward a wave's field exit"}
