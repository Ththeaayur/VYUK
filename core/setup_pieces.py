"""The "finish setup" card's per-piece state (loophole batch 7,
#8 + #18).

The old card was binary: it showed while setup_incomplete()
(onboarded but no brain choice stored) and vanished at Finish —
which marks ALL FOUR stages done — even when Google, Gmail,
Calendar, the browser or the mic were never actually set up.
Skipping a piece in the wizard killed the only path back to it.

The close tracks each unfinished piece separately. A piece is:
* "done" - its live signal holds (a token file, a stored mic
  grant, a browser route that is actually connected);
* "declined" — the user explicitly said not now (a wizard skip,
  recorded durably; a stored grant denial for mic/browser);
* "open" — neither. Only open pieces keep the card up.

The card itself is never permanently dismissible (#8): its
"Remind me later" snoozes it for SNOOZE_DAYS (7) — it returns
when the snooze expires. It disappears only when every piece is
done or declined (#18).

Qt-free. The store is a plain dict (tests use dicts; the GUI
builds one from QSettings and persists changes back). Live
signals are probed by live_signals() with injectable data_dir /
grants, so tests never touch live data/ or the real grants store.
"""

from __future__ import annotations

import base64
import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

#: The five setup pieces, in card order. Iterating this yields
#: the ids — a signals dict is {id: bool}, so `{p: False for p
#: in SETUP_PIECES}` is the all-open dict (a (id, label) shape
#: here would silently key the dict by tuples and every piece
#: would read open forever).
SETUP_PIECES: tuple[str, ...] = (
    "google",
    "gmail",
    "calendar",
    "browser",
    "mic",
)

PIECE_IDS = SETUP_PIECES

def _piece_id(value) -> str | None:
    if not isinstance(value, str):
        return None
    folded = value.strip().casefold()
    return folded if folded in PIECE_IDS else None


PIECE_LABELS = {
    "google": "Google sign-in",
    "gmail": "Gmail",
    "calendar": "Calendar",
    "browser": "Browser",
    "mic": "Microphone",
}

#: Dismissing the card snoozes it this long — never kills it.
SNOOZE_DAYS = 7

#: QSettings keys (registered in core/config_spec
#: QSETTINGS_FIELDS): the declined pieces (";"-separated ids)
#: and the snooze deadline (ISO timestamp, "" = not snoozed).
DECLINED_KEY = "firstrun/pieces_declined"
SNOOZED_UNTIL_KEY = "firstrun/setup_card_snoozed_until"


def piece_states(signals: dict[str, bool],
                 declines: set[str] | frozenset[str]) -> dict[str, str]:
    """{piece: "done" | "declined" | "open"}. A done signal wins
    over a decline (the user declined, then completed it — the
    completion stands). Unknown pieces are ignored."""
    if not isinstance(signals, dict):
        signals = {}
    if not isinstance(declines, (set, frozenset, list, tuple)):
        declines = set()
    declines = {pid for pid in (_piece_id(d) for d in declines)
                if pid is not None}
    out = {}
    for pid in PIECE_IDS:
        if signals.get(pid) is True:
            out[pid] = "done"
        elif pid in declines:
            out[pid] = "declined"
        else:
            out[pid] = "open"
    return out


def unfinished_pieces(signals: dict[str, bool],
                      declines: set[str] | frozenset[str]) -> list[str]:
    """The open piece ids, in card order — the pieces the card
    names. Declined pieces are resolved, not unfinished."""
    states = piece_states(signals, declines)
    return [pid for pid in PIECE_IDS if states[pid] == "open"]


def unfinished_labels(signals: dict[str, bool],
                      declines: set[str] | frozenset[str]) -> list[str]:
    """The open pieces' display labels, in card order."""
    return [PIECE_LABELS[pid]
            for pid in unfinished_pieces(signals, declines)]


def snooze_until(days: int = SNOOZE_DAYS,
                 now: datetime | None = None) -> str:
    """An ISO snooze deadline ``days`` from ``now``."""
    base = now if isinstance(now, datetime) else datetime.now()
    try:
        span = float(days)
    except Exception:
        span = float(SNOOZE_DAYS)
    if span != span or span in (float("inf"), float("-inf")) \
            or isinstance(days, bool):
        span = float(SNOOZE_DAYS)
    span = min(max(span, 0.0), 365.0)
    return (base + timedelta(days=span)).isoformat(timespec="seconds")


def is_snoozed(until: str | None,
               now: datetime | None = None) -> bool:
    """True while the snooze deadline is still in the future. An
    empty or unparseable value is not snoozed — a broken pin
    must never hide the card forever."""
    if not until or not isinstance(until, str):
        return False
    try:
        deadline = datetime.fromisoformat(str(until).strip())
    except Exception:  # noqa: BLE001 — unparseable is not snoozed
        return False
    base = now if now is not None else datetime.now()
    if not isinstance(base, datetime):
        base = datetime.now()
    if deadline.tzinfo is not None and base.tzinfo is None:
        deadline = deadline.astimezone().replace(tzinfo=None)
    elif deadline.tzinfo is None and base.tzinfo is not None:
        base = base.astimezone().replace(tzinfo=None)
    if deadline - base > timedelta(days=365):
        return False
    return base < deadline


def card_visible(*, onboarded: bool, signals: dict[str, bool],
                 declines: set[str] | frozenset[str],
                 snoozed_until: str | None,
                 now: datetime | None = None) -> bool:
    """Whether the Home setup card shows: the install onboarded,
    at least one piece is still open, and the card is not
    snoozed. A fresh install that never ran the wizard reads
    False (the wizard itself is the way back there)."""
    if onboarded is not True:
        return False
    if not unfinished_pieces(signals, declines):
        return False
    return not is_snoozed(snoozed_until, now=now)


def setup_card_state(*, onboarded: bool, signals: dict[str, bool],
                     declines: set[str] | frozenset[str],
                     snoozed_until: str | None,
                     now: datetime | None = None) -> dict[str, Any]:
    """The one call the Home card makes: {"visible",
    "unfinished", "unfinished_labels", "states"}. Never raises —
    a failed read hides nothing and shows nothing it should not:
    on error the card reads as not-visible (the wizard is the way
    back, same as the old setup_incomplete() failure mode)."""
    try:
        states = piece_states(signals, declines)
        unfin = [pid for pid in PIECE_IDS if states[pid] == "open"]
        visible = bool(onboarded is True and unfin
                       and not is_snoozed(snoozed_until, now=now))
        return {
            "visible": visible,
            "unfinished": unfin,
            "unfinished_labels": [PIECE_LABELS[pid] for pid in unfin],
            "states": states,
        }
    except Exception:  # noqa: BLE001 — a failed read hides the card
        return {"visible": False, "unfinished": [],
                "unfinished_labels": [], "states": {}}


def record_declines(pieces: set[str] | frozenset[str], *,
                    get_fn: Any = None, set_fn: Any = None) -> None:
    """Record ``pieces`` as explicitly declined through the given
    get/set (default: the live QSettings via core/config_spec).
    The one call the wizard's skip handlers make. Never raises —
    a failed write simply leaves the piece open (the card keeps
    showing it, which is the safe direction)."""
    try:
        if get_fn is None or set_fn is None:
            from .config_spec import (qsettings_get as _get,
                                      qsettings_set as _set)
            get_fn, set_fn = _get, _set
        if isinstance(pieces, str) or not isinstance(
                pieces, (set, frozenset, list, tuple)):
            return
        store = {DECLINED_KEY: str(get_fn(DECLINED_KEY) or "")}
        write_declines(store, set(pieces))
        set_fn(DECLINED_KEY, store[DECLINED_KEY])
    except Exception:  # noqa: BLE001 — a failed write leaves the
        pass  # piece open


def record_mic_allow_once(*, get_fn: Any = None,
                          set_fn: Any = None) -> None:
    """Record an explicit microphone allow-once choice as a
    resolved setup piece. The grant itself stays session-only
    and the mic ask still returns next launch, but setup does
    not read as unfinished for a choice the user already made.
    A later durable grant still wins and reads done."""
    record_declines({"mic"}, get_fn=get_fn, set_fn=set_fn)


def read_declines(store: dict) -> set[str]:
    """The declined pieces recorded in the store. Unknown ids
    are dropped (a stale id must never resolve a real piece).
    Never raises."""
    try:
        raw = str(store.get(DECLINED_KEY) or "")
        return {pid for pid in (_piece_id(p) for p in raw.split(";"))
                if pid is not None}
    except Exception:  # noqa: BLE001 — unreadable is undeclined
        return set()


def write_declines(store: dict,
                   pieces: set[str] | frozenset[str]) -> dict:
    """Record ``pieces`` as declined in the store (union with
    what is already there — a decline is never undone by
    recording another). Returns the store. Never raises."""
    try:
        if isinstance(pieces, str) or not isinstance(
                pieces, (set, frozenset, list, tuple)):
            return store
        merged = read_declines(store) | {
            pid for pid in (_piece_id(p) for p in pieces)
            if pid is not None}
        store[DECLINED_KEY] = ";".join(sorted(merged))
    except Exception:  # noqa: BLE001 — a broken store keeps memory
        pass
    return store


def read_snoozed_until(store: dict) -> str:
    """The snooze deadline recorded in the store ("" = none).
    Never raises."""
    try:
        return str(store.get(SNOOZED_UNTIL_KEY) or "")
    except Exception:  # noqa: BLE001 — unreadable is not snoozed
        return ""


def write_snooze(store: dict, until: str) -> dict:
    """Record a snooze deadline in the store. Returns the store.
    Never raises."""
    try:
        text = str(until or "")
        if len(text) > 64:
            text = ""
        store[SNOOZED_UNTIL_KEY] = text
    except Exception:  # noqa: BLE001 — a broken store keeps memory
        pass
    return store


_TOKEN_BACKENDS = ("keyring", "dpapi", "machine-key", "none-plaintext")


def _token_text_usable(text: str) -> bool:
    text = text.strip()
    if text.startswith("VYUKENC1:"):
        backend, sep, payload = text[len("VYUKENC1:"):].partition(":")
        if not sep or backend not in _TOKEN_BACKENDS or not payload:
            return False
        try:
            decoded = base64.b64decode(payload, validate=True)
        except Exception:
            return False
        if backend == "none-plaintext":
            return _token_text_usable(decoded.decode("utf-8", "replace"))
        return len(decoded) >= 16
    def no_duplicates(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise ValueError("duplicate key")
            obj[key] = value
        return obj

    try:
        data = json.loads(text, object_pairs_hook=no_duplicates)
    except Exception:
        return False
    if not isinstance(data, dict):
        return False
    hidden = frozenset(
        chr(code) for code in (
            *range(0x200B, 0x2010), *range(0x202A, 0x202F),
            *range(0x2060, 0x2065), 0xFEFF, *range(0x80, 0xA0)))
    return any(
        isinstance(data.get(key), str)
        and "".join(ch for ch in data[key]
                    if ch not in hidden).strip()
        for key in ("refresh_token", "token", "access_token"))


def _token_present(path: Path, token_name: str | None = None,
                   allow_keyring: bool = False) -> bool:
    try:
        if allow_keyring and token_name:
            from .google_services_token import _keyring_token_read

            stored = _keyring_token_read(token_name)
            if isinstance(stored, str) and _token_text_usable(stored):
                return True
        if path.is_symlink() or not path.is_file():
            return False
        if path.stat().st_size > 1_000_000:
            return False
        return _token_text_usable(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — unparseable is not signed in
        return False


def browser_connected() -> bool:
    """True only when a browser route is actually live: the
    extension has handshaken, or a CDP session is attached. A
    flipped browser grant alone is not a connection. Never
    raises."""
    try:
        from .browser.extension_route import extension_probe

        available, _reason = extension_probe()
        if available is True:
            return True
    except Exception:
        pass
    try:
        from .desktop.browser_enable import _is_connected

        return _is_connected() is True
    except Exception:
        return False


def declined_pieces() -> set[str]:
    """The declined pieces from the live settings store, plus
    stored mic/browser denials. Never raises."""
    try:
        from .config_spec import qsettings_get

        store = {DECLINED_KEY: str(qsettings_get(DECLINED_KEY) or "")}
        return live_declines(store=store)
    except Exception:
        return set()


def live_signals(*, data_dir: str | Path | None = None,
                 grants: Any = None,
                 browser_probe: Any = None) -> dict[str, bool]:
    """The live done-signals for all five pieces. ``data_dir``
    defaults to the install's data/; ``grants`` defaults to
    core/permission_grants. The browser piece is done only
    when a browser route is actually connected (see
    browser_connected), never on the grant alone.
    ``browser_probe`` is an injectable zero-arg callable for
    tests. Never raises - a failed probe reads as not done."""
    try:
        default_dir = data_dir is None
        blank_dir = isinstance(data_dir, str) \
            and not data_dir.strip()
        if default_dir:
            from .config import DATA_DIR

            data_dir = DATA_DIR
        if blank_dir:
            google = False
            services = False
        else:
            data_dir = Path(data_dir)
            google = _token_present(
                data_dir / "gemini_token.json",
                "gemini_token.json", default_dir)
            services = _token_present(
                data_dir / "google_token.json",
                "google_token.json", default_dir)
        if grants is None:
            from . import permission_grants as _pg

            grants = _pg
        try:
            if browser_probe is not None:
                browser = browser_probe() is True
            else:
                browser = browser_connected()
        except Exception:
            browser = False
        try:
            mic = grants.get_state("microphone") == "granted"
            if not mic:
                has_session = getattr(
                    grants, "has_session_grant", None)
                if callable(has_session):
                    mic = has_session("microphone") is True
        except Exception:
            mic = False
        return {"google": google, "gmail": services,
                "calendar": services, "browser": browser, "mic": mic}
    except Exception:  # noqa: BLE001 — a failed probe is all-open
        return {pid: False for pid in PIECE_IDS}


def live_declines(*, store: dict | None = None,
                  grants: Any = None) -> set[str]:
    """The declined pieces: the store's recorded declines, plus
    mic/browser when their grant record holds a STORED denial.
    A stored denial is read through get_record (state "denied"):
    the blank record is "unknown", so the fail-closed default
    (get_state reads "denied" for mic/camera when the store is
    unreadable or no record exists) never counts as a decline.
    Never raises."""
    try:
        declined = read_declines(store or {})
        if grants is None:
            from . import permission_grants as _pg

            grants = _pg
        # Piece id -> permission id: the grants store calls the
        # mic "microphone" (PERMISSION_IDS), so get_record("mic")
        # would read a blank unknown record forever and a stored
        # mic denial would never count as a decline.
        for pid, grant_id in (("mic", "microphone"),
                              ("browser", "browser")):
            try:
                record = grants.get_record(grant_id)
                if isinstance(record, dict) \
                        and record.get("state") == "denied":
                    declined.add(pid)
            except Exception:  # noqa: BLE001 — unreadable is not
                pass  # a decline
        return declined
    except Exception:  # noqa: BLE001 — a failed read declines
        return set()  # nothing
