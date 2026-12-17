"""Wave 3 scoped undo 4.3 — the undo record IS the proof.
Stdlib only, no GUI, no network.

A change is recorded with its before-state, its after-state, and
the restorer that can put the before-state back. Undoing runs the
restorer through the same fence as any action: a tripped failsafe
refuses the undo rather than acting blindly, and a restorer
failure is reported as a failed restoration, never as a success.

Freedom earned, with the record shown: :meth:`UndoStore.summary`
renders every record in plain words — what changed, whether it
can be taken back, and whether it was. The CANNOT-UNDO list is
shown upfront by :func:`cannot_undo_list`; a change class on that
list is refused a record that pretends it is undoable — it is
recorded as non-undoable, with the reason, before it happens.

Two keys for big moves (P22, Tier 2 + confirmation): a
consequential step needs two DISTINCT confirmations (two keys
from two separate confirm actions). One key twice, or the same
key reused, never opens the gate. Keys expire; an expired gate
refuses, never silently re-arms.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from .plain_errors import plain_error_text

CANNOT_UNDO = (
    "message sent to another person",
    "payment or purchase completed",
    "file deleted with no backup and no trash copy",
    "message or post published externally",
    "system change that already restarted the machine",
    # Phase 14f: a placed call cannot be un-placed — the other
    # end already rang (or answered). Recorded by the funnel
    # undo hook (send_email) and by place_phone_link_call (14c).
    "call placed",
)

_STORE_LOCK = threading.RLock()

MAX_RECORDS = 200
MAX_RECORD_BYTES = 16 * 1024 * 1024


def _normalised_class(change_class) -> str:
    text = " ".join(str(change_class or "").split()).casefold()
    return text.rstrip(".! ")


_CANNOT_NORMALISED = frozenset(
    _normalised_class(name) for name in CANNOT_UNDO)


class UndoStoreError(RuntimeError):
    """Undo history is unreadable or cannot be safely persisted."""


class UndoUnavailable(ValueError):
    """A restorer refusal that is permanent for this record:
    the entry expired, or its target changed since the change
    was recorded. The store marks the record unavailable so it
    stops claiming it can be taken back and stops blocking
    older undoable records behind it."""


def cannot_undo_list() -> list:
    """The upfront cannot-take-back list. Show this BEFORE a
    change in one of these classes, never after it."""
    return list(CANNOT_UNDO)


class UndoStore:
    """Append-only undo records in a JSON file under a given dir.

    Records are never edited in place: an undo appends a
    'undone' outcome to the record's history. The restorer is
    injected by the caller (it knows how to restore that change
    class); this store never guesses a restoration."""

    def __init__(self, store_path: str):
        self.store_path = str(store_path)
        directory = os.path.dirname(os.path.abspath(store_path))
        if directory:
            os.makedirs(directory, exist_ok=True)
        self._lock = _STORE_LOCK

    def _load(self) -> list:
        try:
            with open(self.store_path, encoding="utf-8") as handle:
                raw = handle.read()
        except FileNotFoundError:
            return []
        except (OSError, UnicodeDecodeError) as exc:
            raise UndoStoreError(
                f"could not read undo history {self.store_path!r}: {exc}"
            ) from exc
        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError,
                RecursionError) as exc:
            raise UndoStoreError(
                f"undo history {self.store_path!r} is corrupt; "
                "refusing to replace it"
            ) from exc
        if not isinstance(data, list):
            raise UndoStoreError(
                f"undo history {self.store_path!r} is not a JSON list; "
                "refusing to replace it")
        for entry in data:
            if not isinstance(entry, dict) \
                    or not isinstance(entry.get("id"), str) \
                    or not isinstance(entry.get("class"), str) \
                    or not isinstance(entry.get("undoable"), bool) \
                    or "before" not in entry or "after" not in entry \
                    or not isinstance(entry.get("history"), list) \
                    or any(not isinstance(h, dict)
                           for h in entry["history"]):
                raise UndoStoreError(
                    f"undo history {self.store_path!r} holds a "
                    "record with the wrong shape; refusing to "
                    "replace it")
        return data

    def _save(self, records: list) -> None:
        directory = os.path.dirname(os.path.abspath(self.store_path))
        fd, tmp_name = tempfile.mkstemp(
            prefix=os.path.basename(self.store_path) + ".", dir=directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(records, handle)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, self.store_path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    def record(self, change_id: str, *, change_class: str,
               before, after, undoable: bool = True) -> dict:
        """Record a change. If its class is on the cannot-undo
        list, ``undoable`` is forced False and the reason is
        written in the record — never a false promise."""
        if _normalised_class(change_class) in _CANNOT_NORMALISED:
            undoable = False
            reason = f"class '{change_class}' cannot be taken back"
        else:
            reason = ""
        entry = {"id": change_id, "class": change_class,
                 "before": before, "after": after,
                 "undoable": bool(undoable), "reason": reason,
                 "history": [], "at": time.time()}
        try:
            encoded = json.dumps(entry)
        except (TypeError, ValueError) as exc:
            raise UndoStoreError(
                "undo record is not JSON-serialisable; "
                "refusing to record it. "
                + plain_error_text(exc)) from exc
        if len(encoded.encode("utf-8")) > MAX_RECORD_BYTES:
            raise UndoStoreError(
                "undo record is too large to store safely; "
                "the change is not recorded as undoable")
        with self._lock:
            records = self._load()
            if any(existing["id"] == change_id
                   for existing in records):
                raise UndoStoreError(
                    f"undo record id {change_id!r} already exists; "
                    "refusing a duplicate that would undo the "
                    "wrong change")
            records.append(entry)
            pruned = 0
            while len(records) > MAX_RECORDS:
                drop = next(
                    (index for index, existing
                     in enumerate(records[:-1])
                     if not existing["undoable"]
                     or any(h.get("action") in
                            ("undone", "undo-unavailable")
                            for h in existing["history"])),
                    0)
                del records[drop]
                pruned += 1
            self._save(records)
            result = dict(entry)
            result["pruned"] = pruned
            return result

    def void(self, change_id: str, reason: str) -> dict:
        with self._lock:
            records = self._load()
            for entry in records:
                if entry["id"] != change_id:
                    continue
                if any(h.get("action") == "undone"
                       for h in entry["history"]):
                    return {"voided": False,
                            "reason": "already taken back"}
                entry["history"].append(
                    {"action": "undo-unavailable",
                     "error": str(reason)})
                self._save(records)
                return {"voided": True, "reason": str(reason)}
            return {"voided": False, "reason": "no such change record"}

    def undo(self, change_id: str, restorer, *,
             failsafe_tripped=None) -> dict:
        """Undo one recorded change via its restorer.

        ``restorer(before)`` must return True on verified
        restoration. A tripped failsafe, a non-undoable record,
        a missing record, or a restorer returning False all
        refuse/fail plainly — none of them is reported as undone."""
        if failsafe_tripped is not None and failsafe_tripped():
            return {"undone": False, "reason": "failsafe-tripped"}
        with self._lock:
            records = self._load()
            for entry in records:
                if entry["id"] != change_id:
                    continue
                if not entry["undoable"]:
                    return {"undone": False,
                            "reason": entry.get("reason") or "not undoable"}
                if any(h.get("action") == "undone"
                       for h in entry["history"]):
                    return {"undone": False,
                            "reason": "this change was already "
                                      "taken back"}
                unavailable_reason = next(
                    (str(h.get("error", ""))
                     for h in reversed(entry["history"])
                     if h.get("action") == "undo-unavailable"), None)
                if unavailable_reason is not None:
                    return {"undone": False,
                            "reason": unavailable_reason
                            or "this change can no longer be undone"}
                try:
                    ok = bool(restorer(entry["before"]))
                except UndoUnavailable as exc:
                    entry["history"].append(
                        {"action": "undo-unavailable",
                         "error": str(exc)})
                    self._save(records)
                    return {"undone": False, "reason": str(exc)}
                except Exception as exc:  # noqa: BLE001 — restorer failure is a failure
                    entry["history"].append(
                        {"action": "undo-failed", "error": str(exc)})
                    self._save(records)
                    return {"undone": False,
                            "reason": f"restorer failed: {exc}"}
                entry["history"].append(
                    {"action": "undone" if ok else "undo-failed"})
                self._save(records)
                return {"undone": ok,
                        "reason": "" if ok else "restorer did not verify restoration"}
            return {"undone": False, "reason": "no such change record"}

    def records(self) -> list:
        """Every record, full entries (including before/after),
        oldest first. The join in undo_completion's last-action
        resolution and "what did you just do?" render reads
        through here, never through the private loader."""
        with self._lock:
            return [dict(entry) for entry in self._load()]

    def summary(self) -> list:
        """Every record, in plain words, for the GUI to show."""
        with self._lock:
            out = []
            for entry in self._load():
                undone = any(h.get("action") == "undone"
                             for h in entry["history"])
                unavailable = any(
                    h.get("action") == "undo-unavailable"
                    for h in entry["history"])
                unavailable_reason = next(
                    (str(h.get("error", ""))
                     for h in reversed(entry["history"])
                     if h.get("action") == "undo-unavailable"), "")
                out.append({
                    "id": entry["id"], "class": entry["class"],
                    "can_be_taken_back": bool(
                        entry["undoable"] and not unavailable
                        and not undone),
                    "taken_back": undone,
                    "unavailable": unavailable,
                    "reason": unavailable_reason
                    or entry.get("reason", ""),
                })
            return out


class TwoKeyGate:
    """Two keys for big moves (P22, Tier 2 + confirmation).

    ``present(key)`` collects distinct keys. The gate opens only
    when two DIFFERENT keys have been presented within the
    expiry window. Presenting the same key twice never opens it,
    and an expired gate refuses until two fresh keys arrive."""

    def __init__(self, expiry_s: float = 300.0, clock=None):
        self.expiry_s = float(expiry_s)
        self._clock = clock or time.time
        self._keys: list[tuple[str, float]] = []

    def present(self, key: str) -> dict:
        now = self._clock()
        self._keys = [(k, t) for k, t in self._keys
                      if now - t <= self.expiry_s]
        if key not in [k for k, _ in self._keys]:
            self._keys.append((key, now))
        distinct = len({k for k, _ in self._keys})
        return {"keys_present": distinct, "open": distinct >= 2,
                "note": "two DIFFERENT keys required; one key twice never opens"}

    def consume(self) -> dict:
        """Open the gate once, then clear the keys. A consumed
        gate never stays open for a second big move."""
        now = self._clock()
        self._keys = [(k, t) for k, t in self._keys
                      if now - t <= self.expiry_s]
        if len({k for k, _ in self._keys}) < 2:
            return {"opened": False, "reason": "two distinct keys required"}
        self._keys = []
        return {"opened": True}
