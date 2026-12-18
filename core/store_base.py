"""The shared store base (GAPS-14, flaw #4).

Before this module, every tool that kept a ledger re-implemented
its own hash chain: 21 per-tool copies in 6 incompatible
encodings (see ``gap_shared_store.py``), two genesis values,
and no single verifier that could check any of them. A fix to
the chain logic had to land in 21 places, and a chain written
by one tool could not be verified by any other tool's code.

This module is the one place the chain logic lives:

* ONE canonical chain: ``GENESIS`` (``"0" * 64``, the same
  constant ``core/audit_chain.py`` publishes), ``canonical_hash``
  (SHA-256 over canonical JSON — the exact computation
  ``audit_chain._entry_hash`` performs), and ``verify_entries``
  (the single verify loop: link check + hash recompute +
  first-break report). New stores use the canonical encoding.
* ONE adapter per legacy encoding family (6 of them, all pure
  functions, registered in ``ADAPTERS``). A legacy store keeps
  its encoding — its stored bytes never change — but the code
  that computes and checks its hashes is now this module's,
  not a 21st copy of the loop. A fix to the verify loop lands
  here, once.
* ONE SQLite connection discipline (``connect``): the plain
  ``sqlite3.connect`` call every store makes today, with the
  caller's timeout / row_factory / PRAGMA settings preserved
  exactly. No behaviour change, one place to add discipline.
* ONE "verify everything" operation (``verify_all``): given the
  tree's ledgers as (name, entries, adapter, genesis), it
  verifies each through the same loop and reports per ledger.

RULES
-----
* A legacy store's bytes NEVER change because of this module:
  its adapter reproduces its existing encoding exactly, so
  every stored hash still verifies. New rows are written in
  the store's own encoding (the adapter), not silently
  re-encoded — re-encoding history would invalidate every
  stored hash, which is the one thing a chain must never do.
* An unknown adapter name is a ``KeyError`` — fail-closed,
  never a silent fallback to another encoding.
* ``verify_entries`` reports the FIRST break (index + reason),
  never a bare boolean without the location; callers wrap the
  result into their own return shape, which is their contract,
  not the chain's.
* Verified-on-read means: any read can be verified through
  this module (``verify_entries`` / ``verify_all``). The base
  does not force verification into every read path — a caller
  that reads a broken chain for display still can; the chain
  is checked where the tool checks it, through this loop.

Stdlib only. No new dependency.
"""

import hashlib
import json
import os
import sqlite3
import threading
import time
import uuid
from pathlib import Path

# The canonical genesis: the prev_hash of the very first entry.
# Published here on purpose — the same constant
# core/audit_chain.py publishes as GENESIS_PREV_HASH, and any
# verifier (including a user's own script) needs it to check
# the first link.
GENESIS = "0" * 64

# The legacy genesis: the literal string 10 of the 21 per-tool
# stores use as their first prev_hash. It is NOT the canonical
# genesis — the two values are incompatible, which is exactly
# why the legacy families need adapters instead of a rewrite.
LEGACY_GENESIS = "GENESIS"

_APPEND_LOCK = threading.RLock()


def canonical_json(obj) -> str:
    """Canonical JSON: sorted keys, compact separators, no ASCII
    escaping. The exact encoding audit_chain._canonical uses,
    so a record written through this module is byte-identical
    to one written through audit_chain."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False)


def canonical_hash(seq, event_id, ts, kind, data, prev_hash) -> str:
    """The canonical chain hash: SHA-256 over canonical JSON of
    (seq, id, ts, kind, data, prev_hash). The exact computation
    audit_chain._entry_hash performs — a digest computed here
    equals a digest computed there, byte for byte."""
    payload = {"seq": seq, "id": event_id, "ts": ts, "kind": kind,
               "data": data, "prev_hash": prev_hash}
    return hashlib.sha256(
        canonical_json(payload).encode("utf-8")).hexdigest()


# ------------------------------------------------------------------
# Adapters: one pure function per encoding family.
#
# Every adapter takes (prev_hash, fields) and returns the row's
# digest. ``fields`` is a dict the caller builds; each adapter
# pulls exactly the keys its encoding needs. The same adapter
# serves the append side (fields built from the live values)
# and the verify side (fields built from the stored row) — one
# function, two call sites, no drift between them.
# ------------------------------------------------------------------

def _adapter_canonical(prev_hash, fields):
    return canonical_hash(fields["seq"], fields["id"], fields["ts"],
                          fields["kind"], fields["data"], prev_hash)


def _adapter_json_body_ts(prev_hash, fields):
    body = json.dumps({"ts": fields["ts"], "kind": fields["kind"],
                       "payload": fields["payload"],
                       "prev": prev_hash}, sort_keys=True)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _adapter_json_body_no_ts(prev_hash, fields):
    body = json.dumps({"kind": fields["kind"],
                       "payload": fields["payload"],
                       "prev": prev_hash}, sort_keys=True)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _adapter_prev_payload_list(prev_hash, fields):
    payload = json.dumps(fields["fields"], sort_keys=True)
    return hashlib.sha256((prev_hash + payload).encode("utf-8")).hexdigest()


def _adapter_prev_payload_dict(prev_hash, fields):
    # ``body_json`` is the STORED string — already
    # json.dumps(body, sort_keys=True) — exactly what the old
    # verify hashed. The adapter takes the string, never a
    # parsed body: a corrupt (non-JSON) payload must read as a
    # hash mismatch, not raise (the old verify never parsed it).
    payload = fields["body_json"]
    return hashlib.sha256((prev_hash + payload).encode("utf-8")).hexdigest()


def _adapter_pipe_repr(prev_hash, fields):
    return hashlib.sha256(
        ("%s|%d|%r|%s|%s" % (prev_hash, fields["seq"], fields["ts"],
                             fields["kind"],
                             fields["payload_json"])).encode(
                                 "utf-8")).hexdigest()


def _adapter_pipe_fstring(prev_hash, fields):
    return hashlib.sha256(
        f"{prev_hash}|{fields['kind']}|{fields['detail']}|"
        f"{fields['at']}".encode("utf-8")).hexdigest()


def _adapter_booking_v2(prev_hash, fields):
    payload = {
        "seq": fields["seq"],
        "booking_id": fields["booking_id"],
        "kind": fields["kind"],
        "detail": fields["detail"],
        "at": fields["at"],
        "prev_hash": prev_hash,
    }
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


# name -> adapter function. The name is the store's encoding
# family; a store names its adapter once, at its call sites.
ADAPTERS = {
    "canonical": _adapter_canonical,
    "json_body_ts": _adapter_json_body_ts,
    "json_body_no_ts": _adapter_json_body_no_ts,
    "prev_payload_list": _adapter_prev_payload_list,
    "prev_payload_dict": _adapter_prev_payload_dict,
    "pipe_repr": _adapter_pipe_repr,
    "pipe_fstring": _adapter_pipe_fstring,
    "booking_v2": _adapter_booking_v2,
}

# Which stores use which adapter (kept here so a reader can see
# the whole map in one place; the stores themselves name their
# adapter at their call sites, this table is documentation that
# the prover checks against the code).
STORE_ADAPTERS = {
    # canonical (the audit chain itself)
    "audit_chain": "canonical",
    # json_body_ts — genesis "0"*64, body {ts, kind, payload, prev}
    "technical_analysis": "json_body_ts",
    "time_tracker": "json_body_ts",
    "optimise": "json_body_ts",
    "erp": "json_body_ts",
    "invoice": "json_body_ts",
    "translations": "json_body_ts",
    "filament": "json_body_ts",
    "deals": "json_body_ts",
    "vehicle_routes": "json_body_ts",
    # json_body_no_ts — genesis "0"*64, body {kind, payload, prev}
    "media_chat": "json_body_no_ts",
    "audio_localise": "json_body_no_ts",
    # prev_payload_list — genesis "GENESIS", sha256(prev + json(list))
    "billing": "prev_payload_list",
    "mcp_registry": "prev_payload_list",
    "agent_call": "prev_payload_list",
    "prompt_tune": "prev_payload_list",
    # prev_payload_dict — genesis "GENESIS", sha256(prev + json(dict))
    "lodging": "prev_payload_dict",
    "stage_lighting": "prev_payload_dict",
    "wardrobe": "prev_payload_dict",
    # pipe_repr — genesis "GENESIS", "%s|%d|%r|%s|%s" % (...)
    "voice_agent": "pipe_repr",
    "event_ticketing": "pipe_repr",
    # bookings v2 — genesis "GENESIS", canonical JSON includes
    # sequence, booking attribution, event fields, and previous hash.
    "bookings": "booking_v2",
}

# The genesis each adapter family uses (the adapter itself does
# not need it — the digest is computed from the given prev_hash —
# but verify_entries needs to know what the FIRST row's
# prev_hash must be).
ADAPTER_GENESIS = {
    "canonical": GENESIS,
    "json_body_ts": GENESIS,
    "json_body_no_ts": GENESIS,
    "prev_payload_list": LEGACY_GENESIS,
    "prev_payload_dict": LEGACY_GENESIS,
    "pipe_repr": LEGACY_GENESIS,
    "pipe_fstring": LEGACY_GENESIS,
    "booking_v2": LEGACY_GENESIS,
}


def chain_digest(adapter, prev_hash, fields) -> str:
    """Compute one row's digest through the named adapter.
    Unknown adapter -> KeyError (fail-closed, never a silent
    fallback to another encoding)."""
    fn = ADAPTERS[adapter]  # KeyError on unknown — deliberate
    return fn(prev_hash, fields)


# ------------------------------------------------------------------
# The "never in assistant.db" guard (GAPS-27, M-V3).
#
# The rule — a tool store never lives in the assistant memory
# store (``data/assistant.db``) — used to be enforced by
# copy-pasted ``os.path.basename(...) == "assistant.db"``
# checks in eleven places (creative_rights_ledger,
# developer_diagnostics, trust_slices, dv_serial_v577,
# developer_codebase_qa, six resilience/* modules). The check
# itself now lives here, once: call sites keep their own
# failure shape (raise / refusal dict / refusal return) but
# the definition of "is this assistant.db" is this function,
# not a pasted literal. The check is by basename on purpose:
# any path, anywhere, whose final component is assistant.db
# is refused — while "myassistant.db.backup" is not (its
# basename is not assistant.db).
# ------------------------------------------------------------------

ASSISTANT_DB_FILENAME = "assistant.db"


def is_assistant_db(path) -> bool:
    """True when `path` names the assistant memory store itself."""
    return os.path.basename(str(path)) == ASSISTANT_DB_FILENAME


def refuse_assistant_db(path, *, what="store"):
    """Return ``str(path)`` unless it is assistant.db, else raise
    ValueError. Call sites that raise keep raising through this
    helper; call sites that answer with a refusal dict call
    ``is_assistant_db`` directly and shape their own answer."""
    if is_assistant_db(path):
        raise ValueError(f"the {what} never lives in assistant.db")
    return str(path)


class StoreBase:
    """Shared store behaviour (GAPS-27, M-V6).

    The one behaviour every per-tool SQLite store used to
    copy-paste: ``_missing()`` — true when the store file does
    not exist yet, so reads answer empty WITHOUT creating the
    file (the R18-7 eager-creation rule: a read must never
    create a store file). A store class inherits this instead
    of defining its own ``_missing``; the mixin carries no
    ``__init__`` and no state, so it composes with any store
    that sets ``self.path`` to a ``pathlib.Path``.
    """

    def _missing(self):
        """True when the store file does not exist yet — reads then
        answer empty WITHOUT creating the file (the R18-7 eager-
        creation rule)."""
        return not self.path.exists()


# ------------------------------------------------------------------
# Per-tool events tables (GAPS-27, M-V4) — the metadata the
# unified activity read (core/activity_feed) needs to find every
# store's ledger without knowing each store's schema by heart.
# One entry per store that keeps a hash-chained events table
# (the 21 adapters above minus audit_chain, which IS the chain).
#
# Shape: store -> (filename, table, ts_col, ts_kind, kind_col,
#                  text_kind, text_cols)
#   ts_kind "epoch": ts_col is REAL seconds since the epoch.
#   ts_kind "iso":   ts_col is TEXT ISO ("YYYY-MM-DD HH:MM:SS"
#                    for wardrobe's SQLite datetime('now')).
#   kind_col None:   the row has no kind column — the kind lives
#                    inside the JSON payload (wardrobe).
#   text_kind "json": text_cols[0] is a JSON payload column.
#   text_kind "plain": text_cols are plain-text columns, joined.
# Verified against the live schemas by the GAPS-27 gap script.
# ------------------------------------------------------------------

STORE_EVENTS = {
    "technical_analysis": ("technical_analysis.sqlite3", "events",
                           "ts", "epoch", "kind", "json", ("payload",)),
    "time_tracker": ("time_tracker.sqlite3", "events",
                     "ts", "epoch", "kind", "json", ("payload",)),
    "optimise": ("optimise.sqlite3", "events",
                 "ts", "epoch", "kind", "json", ("payload",)),
    "erp": ("erp.sqlite3", "events",
            "ts", "epoch", "kind", "json", ("payload",)),
    "invoice": ("invoice.sqlite3", "events",
                "ts", "epoch", "kind", "json", ("payload",)),
    "translations": ("translations.sqlite3", "events",
                     "ts", "epoch", "kind", "json", ("payload",)),
    "filament": ("filament.sqlite3", "events",
                 "ts", "epoch", "kind", "json", ("payload",)),
    "deals": ("deals.sqlite3", "events",
              "ts", "epoch", "kind", "json", ("payload",)),
    "vehicle_routes": ("vehicle_routes.sqlite3", "events",
                       "ts", "epoch", "kind", "json", ("payload",)),
    "lodging": ("lodging.sqlite3", "events",
                "ts", "epoch", "kind", "json", ("body_json",)),
    "stage_lighting": ("stage_lighting.sqlite3", "events",
                       "ts", "epoch", "kind", "json", ("body_json",)),
    "event_ticketing": ("event_tickets.sqlite3", "events",
                        "ts", "epoch", "kind", "json", ("payload_json",)),
    "voice_agent": ("voice_agent.sqlite3", "events",
                    "ts", "epoch", "kind", "json", ("payload_json",)),
    "mcp_registry": ("mcp_registry.sqlite3", "mcp_registry_events",
                     "ts", "epoch", "kind", "plain",
                     ("subject", "detail")),
    "billing": ("billing.sqlite3", "billing_events",
                "ts", "epoch", "kind", "plain", ("object", "detail")),
    "agent_call": ("agent_call.sqlite3", "agent_call_events",
                   "ts", "epoch", "kind", "plain",
                   ("agent", "object", "detail")),
    "prompt_tune": ("prompt_tune.sqlite3", "prompt_tune_events",
                    "ts", "epoch", "kind", "plain", ("object", "detail")),
    "audio_localise": ("audio_localise.sqlite3", "events",
                       "created", "epoch", "kind", "json", ("payload",)),
    "media_chat": ("media_chat.sqlite3", "events",
                   "created", "epoch", "kind", "json", ("payload",)),
    "bookings": ("bookings.sqlite3", "events",
                 "at_utc", "iso", "kind", "plain", ("detail",)),
    "wardrobe": ("wardrobe.sqlite3", "events",
                 "created", "iso", None, "json", ("payload",)),
}


class CorruptRowError(ValueError):
    """A stored row payload that is not readable JSON of the
    expected shape. Callers turn this into their own honest
    per-tool error; it must never escape a read path as a raw
    json error."""


def load_row_json(raw, what="stored row", expect=None):
    """Parse one stored JSON payload, raising CorruptRowError
    naming `what` when the bytes are unreadable or, when
    `expect` is a type, not that shape."""
    try:
        value = json.loads(raw)
    except (ValueError, TypeError) as exc:
        raise CorruptRowError(
            "corrupt %s: the stored JSON is unreadable" % what
        ) from exc
    if expect is not None and not isinstance(value, expect):
        raise CorruptRowError(
            "corrupt %s: the stored JSON is not a %s"
            % (what, expect.__name__))
    return value


def try_load_row_json(raw, default=None, expect=None):
    """load_row_json for read paths that answer with a marker
    or a mismatch instead of an error: `default` on corruption."""
    try:
        return load_row_json(raw, expect=expect)
    except CorruptRowError:
        return default


def unreadable_payload(what="event payload"):
    """The marker a ledger listing shows for one corrupt row,
    so the rest of the listing still reads and the bad row is
    named unreadable instead of crashing the read."""
    return {"unreadable": True,
            "error": "corrupt %s: the stored JSON is unreadable"
                     % what}


def load_event_payload(raw, what="event payload"):
    return try_load_row_json(raw, unreadable_payload(what))


def verify_entries(entries, adapter, genesis) -> dict:
    """The single verify loop. ``entries`` is an iterable of
    dicts in chain order, each with ``prev_hash`` and ``hash``
    keys plus the adapter's fields. Returns::

        {ok, checked, first_break}

    ``first_break`` is None when intact, else
    {index, reason} naming the FIRST bad link: a recomputed
    hash that does not match (``"hash mismatch"``), or a
    prev_hash that does not equal the previous entry's hash
    (``"link break"``). Callers wrap this into their own
    return shape — the shape is their contract, the loop is
    the base's."""
    fn = ADAPTERS[adapter]  # KeyError on unknown — deliberate
    checked = 0
    expected_prev = genesis
    for i, entry in enumerate(entries):
        checked += 1
        prev_hash = entry["prev_hash"]
        if prev_hash != expected_prev:
            return {"ok": False, "checked": checked,
                    "first_break": {"index": i,
                                    "reason": "link break: prev_hash "
                                    "!= previous hash"}}
        try:
            recomputed = fn(prev_hash, entry)
        except (KeyError, TypeError, ValueError):
            return {"ok": False, "checked": checked,
                    "first_break": {"index": i,
                                    "reason": "malformed entry"}}
        if entry["hash"] != recomputed:
            return {"ok": False, "checked": checked,
                    "first_break": {"index": i,
                                    "reason": "hash mismatch"}}
        expected_prev = entry["hash"]
    return {"ok": True, "checked": checked, "first_break": None}


def _fsync_dir(directory) -> None:
    try:
        dir_fd = os.open(str(directory), os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError:
        pass


def _sweep_stale_temps(directory: Path, basename: str) -> None:
    cutoff = time.time() - 3600
    try:
        names = os.listdir(directory)
    except OSError:
        return
    for name in names:
        if not (name.startswith(".tmp-")
                and name.endswith("-" + basename)):
            continue
        candidate = directory / name
        try:
            if candidate.stat().st_mtime < cutoff:
                candidate.unlink()
        except OSError:
            pass


def replace_with_lock_retry(source, target) -> None:
    delays = (0.05, 0.1, 0.2, 0.4, 0.8)
    for delay in delays:
        try:
            os.replace(source, target)
            return
        except PermissionError:
            time.sleep(delay)
    os.replace(source, target)


def atomic_write(path, data) -> str:
    """Write bytes or str to `path` so a kill or power cut
    mid-write leaves the old file intact, never a torn one:
    temp file in the same directory, flush + fsync, rename
    over the target, best-effort directory fsync. On failure
    the temp is removed and the original is untouched; the
    error propagates so no caller can claim success. Stale
    temp orphans from an earlier kill (same target name,
    older than an hour so a live writer is never swept) are
    removed on the next write."""
    if isinstance(data, str):
        data = data.encode("utf-8")
    elif not isinstance(data, (bytes, bytearray, memoryview)):
        raise TypeError(
            "atomic_write data must be str or bytes, not %s"
            % type(data).__name__)
    target = Path(path)
    directory = target.parent if str(target.parent) else Path(".")
    directory.mkdir(parents=True, exist_ok=True)
    _sweep_stale_temps(directory, target.name)
    tmp = directory / (".tmp-%d-%d-%s-%s" % (
        os.getpid(), threading.get_ident(),
        uuid.uuid4().hex[:8], target.name))
    try:
        with open(tmp, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        replace_with_lock_retry(tmp, target)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    _fsync_dir(directory)
    return str(target)


def quarantine_file(path, sidecars=()):
    """Move a corrupt store file aside keeping its exact
    bytes: `<name>.corrupt-<YYYYMMDD-HHMMSS>` next to it,
    counter suffix on a same-second repeat so an earlier
    quarantine is never overwritten. Named sidecar suffixes
    (SQLite -wal/-shm/-journal) move with it. Returns the
    quarantine Path, or None when the rename fails; the
    caller must then refuse to overwrite the original."""
    source = Path(path)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    candidate = source.with_name(
        "%s.corrupt-%s" % (source.name, stamp))
    n = 1
    while any(p.exists() for p in (
            candidate,
            *(Path(str(candidate) + suffix)
              for suffix in sidecars))):
        n += 1
        candidate = source.with_name(
            "%s.corrupt-%s-%d" % (source.name, stamp, n))
    moves = [(source, candidate)]
    for suffix in sidecars:
        sidecar = Path(str(source) + suffix)
        if sidecar.exists():
            moves.append((sidecar, Path(str(candidate) + suffix)))
    moved = []
    try:
        for src, dst in moves:
            os.replace(src, dst)
            moved.append((src, dst))
    except OSError:
        for src, dst in reversed(moved):
            try:
                os.replace(dst, src)
            except OSError:
                pass
        return None
    return candidate


def save_json_store(path, obj, expect=None, **dump_kwargs) -> str:
    """Persist a JSON store atomically, preserving a corrupt
    predecessor. When the existing file is non-empty and
    does not parse (a torn write, a truncated copy) or
    parses to the wrong shape (`expect`), its exact bytes
    are quarantined first; when the quarantine fails this
    raises OSError and writes nothing, so a damaged store
    is never silently wiped by the next save. A missing or
    zero-byte file is simply replaced. Returns the path."""
    payload = json.dumps(obj, **dump_kwargs).encode("utf-8")
    target = Path(path)
    try:
        existing = target.read_bytes()
    except FileNotFoundError:
        existing = b""
    except OSError as exc:
        raise OSError(
            "refusing to overwrite store %s: the existing file "
            "could not be read to check it first (%s)"
            % (target, exc)) from exc
    if existing.strip():
        corrupt = False
        try:
            parsed = json.loads(existing.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            corrupt = True
        else:
            if expect is not None and not isinstance(parsed, expect):
                corrupt = True
        if corrupt and quarantine_file(target) is None:
            raise OSError(
                "refusing to overwrite corrupt store %s: "
                "could not set the damaged file aside" % target)
    return atomic_write(target, payload)


def append_line(path, line: str, fsync: bool = False) -> None:
    """Append one line to a JSONL store, healing a torn tail:
    when the file does not end in a newline (a kill landed
    mid-append), a terminator is written first so the new
    record is never glued onto the partial one and lost
    with it. The torn bytes stay in place for the reader to
    skip or name. Creates parent directories. One call is one
    record: a non-string line, or a line carrying an embedded
    newline, refuses plainly instead of forging extra records."""
    if not isinstance(line, str):
        raise TypeError(
            "append_line line must be str, not %s"
            % type(line).__name__)
    body = line.rstrip("\n")
    if (not body.strip() or "\n" in body or "\r" in line
            or len(line) - len(body) > 1):
        raise ValueError(
            "append_line line must be a single record without "
            "embedded newlines")
    target = Path(path)
    with _APPEND_LOCK:
        target.parent.mkdir(parents=True, exist_ok=True)
        needs_terminator = False
        try:
            if target.stat().st_size > 0:
                with open(target, "rb") as handle:
                    handle.seek(-1, 2)
                    needs_terminator = handle.read(1) != b"\n"
        except OSError:
            needs_terminator = False
        with open(target, "a", encoding="utf-8") as handle:
            if needs_terminator:
                handle.write("\n")
            handle.write(line)
            if not line.endswith("\n"):
                handle.write("\n")
            handle.flush()
            if fsync:
                os.fsync(handle.fileno())


_SQLITE_HEADER = b"SQLite format 3\x00"
_SQLITE_SIDECARS = ("-wal", "-shm", "-journal")


def _is_sqlite_corruption(exc) -> bool:
    message = str(exc).lower()
    return ("not a database" in message
            or "malformed" in message
            or "file is encrypted" in message)


def _quarantine_bad_sqlite(path) -> bool:
    target = Path(path)
    try:
        size = target.stat().st_size
        if size == 0:
            return False
        with open(target, "rb") as handle:
            header = handle.read(100)
    except OSError:
        return False
    if header[:len(_SQLITE_HEADER)] != _SQLITE_HEADER:
        return quarantine_file(
            target, sidecars=_SQLITE_SIDECARS) is not None
    if len(header) < 100:
        return quarantine_file(
            target, sidecars=_SQLITE_SIDECARS) is not None
    page_size = int.from_bytes(header[16:18], "big")
    if page_size == 1:
        page_size = 65536
    page_count = int.from_bytes(header[28:32], "big")
    def _sidecar_live(suffix):
        try:
            return Path(str(target) + suffix).stat().st_size > 0
        except OSError:
            return False
    sidecar_live = any(
        _sidecar_live(suffix) for suffix in _SQLITE_SIDECARS)
    if (not sidecar_live
            and 512 <= page_size <= 65536
            and page_size & (page_size - 1) == 0
            and page_count > 0
            and size < page_size * page_count):
        return quarantine_file(
            target, sidecars=_SQLITE_SIDECARS) is not None
    return False


def connect(path, timeout=5.0, check_same_thread=True,
            row_factory=None, pragmas=()) -> sqlite3.Connection:
    """The single SQLite connection discipline: exactly the
    ``sqlite3.connect`` call every store makes today (default
    timeout 5.0 — the sqlite3 default — so no store waits
    longer or shorter than it did), with the caller's
    row_factory and PRAGMA statements applied in order when
    given. A store that sets WAL, foreign_keys, or Row keeps
    setting them, through this call, in one place.

    Chaos guard: a non-empty file that is not a SQLite
    database (torn copy, truncated header, garbage) is
    quarantined with its sidecars before connecting, so the
    store reopens empty with the damaged bytes preserved
    instead of raising DatabaseError on every read and
    write forever. A valid-header file truncated short of
    the page count its own header declares is quarantined
    the same way, unless a live journal or WAL sidecar says
    SQLite still has recovery to do. A valid-header file
    that SQLite itself calls malformed when the pragmas or
    the schema probe touch it gets the same treatment once,
    so a store connecting without pragmas recovers too
    instead of raising on every query forever. A locked or
    read-only database is never moved aside: only
    corruption verdicts quarantine."""
    if str(path) != ":memory:":
        _quarantine_bad_sqlite(path)
    conn = sqlite3.connect(str(path), timeout=timeout,
                           check_same_thread=check_same_thread)
    if row_factory is not None:
        conn.row_factory = row_factory
    try:
        for pragma in pragmas:
            conn.execute(pragma)
        if str(path) != ":memory:":
            conn.execute(
                "SELECT name FROM sqlite_master LIMIT 1").fetchone()
    except sqlite3.DatabaseError as exc:
        if str(path) == ":memory:" or not _is_sqlite_corruption(exc):
            conn.close()
            raise
        conn.close()
        if quarantine_file(
                Path(path), sidecars=_SQLITE_SIDECARS) is None:
            raise
        conn = sqlite3.connect(str(path), timeout=timeout,
                               check_same_thread=check_same_thread)
        if row_factory is not None:
            conn.row_factory = row_factory
        for pragma in pragmas:
            conn.execute(pragma)
    return conn


def verify_all(stores) -> dict:
    """Verify every ledger in the tree through the same loop.
    ``stores`` is an iterable of (name, entries, adapter,
    genesis). Returns {name: verify_entries result}. One call
    verifies all ledgers — the operation that did not exist
    before this module, because no two ledgers shared a
    verifier."""
    return {name: verify_entries(entries, adapter, genesis)
            for name, entries, adapter, genesis in stores}
