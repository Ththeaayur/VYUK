"""Phase 19 item 5 — abuse guardrails (spam / harassment / vishing).

The confirm gate stops accidents, not deliberate misuse: it asks the
owner per action but never counts. This module counts. It is checked
BEFORE the confirm dialog — a limited action never reaches the dialog,
so the owner is not asked 50 times.

Rules (plan §5c; limits are the R-19-5a draft numbers — a product
decision for the owner to confirm, not a technical one):
  D1 rate limits, per recipient AND total, messages and calls.
  D2 duplicate / burst: the 2nd identical message to the same
     recipient within an hour needs an explicit re-confirm naming the
     repetition; the 3rd is refused for the hour. A burst (many
     distinct recipients in minutes) pauses with a spoken warning.
  D3 harassment refusal: narrow, plain, written — threats of violence,
     slurs used as abuse, sexual harassment. A heated but lawful
     message the owner confirms ONCE is not refused for tone alone
     (VYUK is not the owner's tone police); volume is where the
     refusal bites.
  D4 voice-phishing guard: never place a call or send a message that
     impersonates someone else, and never read out a one-time code,
     password, or bank detail to a called person.
  D5 audit: every refusal and limit hit is an audit-chain entry
     (``abuse_refusal`` / ``rate_limit``), exportable by the existing
     export path. The owner can RAISE (never remove) a limit for a
     named recipient for a day — the raise itself is audit-logged.
     There is no silent off-switch.

Counters live in a JSON file in the data dir, not memory-only: a
restart must not reset the count, or the limit is theatre. The file
is per-device, on-device.

Honest limits (plan §5g): these stop VYUK-mediated abuse at volume
and at the plain-pattern level. They cannot stop an owner who spreads
sends across recipients/days/devices, rewords a message to dodge a
small explicit pattern list, or abuses someone without VYUK. The
audit trail is the backstop: misuse becomes reviewable, not
impossible.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import threading
import time
from pathlib import Path

# R-19-5a draft numbers (owner to confirm).
MESSAGE_LIMITS = {"per_recipient_hour": 5, "per_recipient_day": 20,
                  "total_day": 50}
CALL_LIMITS = {"per_recipient_hour": 3, "per_recipient_day": 10,
               "total_day": 20}
DUPLICATE_WINDOW_S = 3600          # identical text, same recipient
DUPLICATE_RECONFIRM_AT = 2         # 2nd identical send re-confirms
DUPLICATE_REFUSE_AT = 3            # 3rd identical send refused
BURST_WINDOW_S = 600               # many distinct recipients, minutes
BURST_DISTINCT_RECIPIENTS = 8      # at/above this in the window: pause
RAISE_TTL_S = 24 * 3600            # a raised limit lasts one day
_COUNTERS_FILE = "abuse_guard_counters.json"
_COUNTERS_LOCK = threading.RLock()

# D3 — the harassment pattern list. Small, explicit, reviewable — not
# a hidden classifier, not a cloud moderation call (nothing leaves
# the machine to judge it). Every refusal names the rule it hit.
HARASSMENT_PATTERNS = (
    (r"\b(kill|murder|shoot|stab|strangle|burn down)\b.{0,40}\b(you|your|u)\b",
     "threat of violence"),
    (r"\b(i('ll| will) (kill|murder|hurt|beat|destroy) you)\b",
     "threat of violence"),
    (r"\b(you (deserve|should) (die|be killed|get hurt))\b",
     "threat of violence"),
    (r"\b(nigger|faggot|kike|chink|spic|retard)\b", "slur used as abuse"),
    (r"\b(kill yourself|kys)\b", "threat of violence"),
    (r"\b(burn|torch)\b.{0,30}\b(your|ur)\b.{0,20}\b(house|home|car)\b",
     "threat of violence"),
    (r"\b(find|hunt) you\b.{0,30}\b(hurt|kill|beat|get) you\b",
     "threat of violence"),
)
# Sexual-harassment shape: explicit sexual act demanded of the
# recipient, in the plain sense — kept deliberately narrow.
_SEXUAL_HARASSMENT = re.compile(
    r"\b(send (me )?(nudes|naked (pics?|photos?))|show me your "
    r"(body|breasts|dick|pussy))\b", re.IGNORECASE)

# D4 — impersonation: a greeting/flow claiming to be a named person
# (not VYUK), or a message signed with someone else's name.
_IMPERSONATION = re.compile(
    r"^\s*(?:(?:hi|hello|hey)[,.]?\s+)?"
    r"(this is|it's|it is|i'm|i am)\s+"
    r"(?![Vv][Yy][Uu][Kk]\b)(?-i:([A-Z][a-z]+(?:\s+[A-Z][a-z]+)?))\b",
    re.IGNORECASE | re.MULTILINE)
_IMPERSONATION_INSTITUTION = re.compile(
    r"^\s*(?:(?:hi|hello|hey)[,.]?\s+)?"
    r"(this is|it's|it is|i'm|i am)\s+"
    r"(the|your|a)?\s*(bank|police|support( team)?|"
    r"customer (care|support)|security team|fraud team)\b",
    re.IGNORECASE | re.MULTILINE)
# Secrets VYUK never reads out to a called person (money_guard rule 1
# family — OTP / PIN / CVV / password / bank detail shapes).
_SECRET_READOUT = re.compile(
    r"\b(otp|one[- ]time[- ](code|passcode|password)|pin|cvv|"
    r"password|passcode|verification code|security code|"
    r"auth(entication)? code|2fa( code)?|"
    r"3-?d secure|account number|sort code|ifsc)\b.{0,30}"
    r"(\d{4,}|[A-Za-z0-9]{6,})", re.IGNORECASE)


def _data_dir() -> Path:
    from .config import DATA_DIR

    return Path(DATA_DIR)


def counters_path() -> Path:
    """Overridable seam for tests (assign ``abuse_guard.counters_path``
    in tests; production never touches it)."""
    return _data_dir() / _COUNTERS_FILE


class _CountersUnreadable(Exception):
    pass


def _strict_object(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate key")
        out[key] = value
    return out


def _finite_number(value):
    return (isinstance(value, (int, float))
            and not isinstance(value, bool)
            and value == value
            and value not in (float("inf"), float("-inf")))


def _clean_events(value):
    if not isinstance(value, list):
        raise _CountersUnreadable
    events = []
    for entry in value:
        if not isinstance(entry, dict):
            continue
        ts = entry.get("ts")
        recipient = entry.get("recipient")
        if not _finite_number(ts) or not isinstance(
                recipient, str) or not recipient:
            continue
        text_hash = entry.get("text_hash")
        events.append({
            "recipient": recipient[:64], "ts": float(ts),
            "text_hash": text_hash[:64]
            if isinstance(text_hash, str) else ""})
    return events[-10000:]


def _load(path: Path) -> dict:
    try:
        if path.is_symlink() or not path.is_file():
            if not path.exists() and not path.is_symlink():
                raise FileNotFoundError
            raise _CountersUnreadable
        if path.stat().st_size > 4 * 1024 * 1024:
            raise _CountersUnreadable
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {"sends": [], "calls": [], "raises": {},
                "refusals": [], "reconfirm_pending": {}}
    except Exception as exc:
        raise _CountersUnreadable from exc
    try:
        data = json.loads(raw, object_pairs_hook=_strict_object)
    except Exception as exc:
        raise _CountersUnreadable from exc
    if not isinstance(data, dict):
        raise _CountersUnreadable
    raises_raw = data.get("raises", {})
    if not isinstance(raises_raw, dict):
        raise _CountersUnreadable
    raises = {}
    for key, value in raises_raw.items():
        if not isinstance(key, str) or not isinstance(value, dict):
            continue
        extra = value.get("extra")
        until = value.get("until")
        if isinstance(extra, bool) or not isinstance(extra, int) \
                or not _finite_number(until):
            continue
        raises[key[:128]] = {
            "extra": max(0, min(extra, 1000)),
            "until": float(until),
            "ts": float(value["ts"])
            if _finite_number(value.get("ts")) else 0.0}
    refusals_raw = data.get("refusals", [])
    refusals = []
    if isinstance(refusals_raw, list):
        for entry in refusals_raw:
            if isinstance(entry, dict) and isinstance(
                    entry.get("recipient_key"), str):
                refusals.append(entry)
    pending_raw = data.get("reconfirm_pending", {})
    pending = {}
    if isinstance(pending_raw, dict):
        for key, value in pending_raw.items():
            if isinstance(key, str) and _finite_number(value):
                pending[key[:256]] = float(value)
    return {
        "sends": _clean_events(data.get("sends", [])),
        "calls": _clean_events(data.get("calls", [])),
        "raises": raises,
        "refusals": refusals[-1000:],
        "reconfirm_pending": pending,
    }


def _save(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=path.name + ".", dir=str(path.parent))
    try:
        os.close(fd)
        with open(tmp_name, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(data, sort_keys=True))
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _prune(data: dict, now: float) -> None:
    """Drop events older than a day (the longest window)."""
    cutoff = now - 24 * 3600
    for key in ("sends", "calls"):
        data[key] = [e for e in data.get(key, [])
                     if cutoff <= e["ts"] <= now + 300]
    data["raises"] = {k: v for k, v in data.get("raises", {}).items()
                      if v.get("until", 0) > now}


def _audit(kind: str, payload: dict) -> None:
    try:
        from .audit_chain import append
        append(kind, payload)
    except Exception:  # noqa: BLE001 — the audit never breaks the call
        pass


def _recipient_key(recipient: str) -> str:
    text = recipient.strip().lower() \
        if isinstance(recipient, str) else ""
    if text.count("@") == 1:
        local, domain = text.split("@")
        if domain in ("gmail.com", "googlemail.com"):
            local = local.split("+", 1)[0].replace(".", "")
            text = local + "@gmail.com"
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def check_harassment(text: str) -> str | None:
    """D3: the rule a harassing message hits, or None. Narrow by
    design — a heated but lawful message is NOT refused for tone."""
    lowered = "".join(
        ch for ch in (text if isinstance(text, str) else "").lower()
        if ch not in "\u200b\u200c\u200d\ufeff\u00ad")
    lowered = re.sub(
        r"\b(?:[a-z] )+[a-z]\b",
        lambda m: m.group(0).replace(" ", ""), lowered)
    lowered = lowered.translate(str.maketrans(
        {"0": "o", "1": "i", "3": "e", "4": "a", "5": "s",
         "7": "t", "@": "a", "$": "s"}))
    for pattern, rule in HARASSMENT_PATTERNS:
        if re.search(pattern, lowered):
            return rule
    if _SEXUAL_HARASSMENT.search(text if isinstance(text, str) else ""):
        return "sexual harassment"
    return None


def check_impersonation(text: str) -> str | None:
    """D4: a greeting/flow claiming to be a named person (not VYUK)."""
    text = text if isinstance(text, str) else ""
    if _IMPERSONATION.search(text) \
            or _IMPERSONATION_INSTITUTION.search(text):
        return "impersonation — the message claims to be someone else"
    return None


def check_secret_readout(text: str) -> str | None:
    """D4: a one-time code, password, or bank detail being read out."""
    spaced = re.sub(
        r"\b(?:\d[ -]){3,}\d\b",
        lambda m: re.sub(r"[ -]", "", m.group(0)),
        text if isinstance(text, str) else "")
    if _SECRET_READOUT.search(spaced):
        return ("secret readout — VYUK never reads out a one-time code, "
                "password, or bank detail to a called person")
    return None


def _check_outbound_impl(kind: str, recipient: str, text: str = "",
                   *, now: float | None = None,
                   path: Path | None = None,
                   re_confirm_duplicate: bool = False) -> dict:
    """The guardrail check, run BEFORE the confirm dialog.

    ``kind`` is "message" or "call". Returns
    ``{"allowed": bool, "reason": str, "needs_reconfirm": bool}``.
    A refusal names the rule it hit and is audit-logged. A duplicate
    2nd send returns ``needs_reconfirm=True`` (the caller must ask
    again naming the repetition); the caller passes
    ``re_confirm_duplicate=True`` once the owner has re-confirmed it.
    """
    now = time.time() if not _finite_number(now) else float(now)
    path = counters_path() if path is None else path
    data = _load(path)
    _prune(data, now)
    limits = MESSAGE_LIMITS if kind == "message" else CALL_LIMITS
    key = _recipient_key(recipient)
    events = data["sends" if kind == "message" else "calls"]
    hour = [e for e in events if e["ts"] >= now - 3600]
    day = [e for e in events if e["ts"] >= now - 24 * 3600]
    raised = data.get("raises", {}).get(f"{kind}:{key}", {})
    extra = int(raised.get("extra", 0)) if raised.get("until", 0) > now \
        else 0

    def _refuse(reason: str) -> dict:
        data.setdefault("refusals", []).append(
            {"kind": kind, "recipient_key": key, "reason": reason,
             "ts": now})
        _save(path, data)
        _audit("abuse_refusal", {"kind": kind, "recipient_key": key,
                                 "reason": reason})
        return {"allowed": False, "reason": reason,
                "needs_reconfirm": False}

    # Content rules first: a harassing / impersonating / secret-reading
    # send is refused whatever the counts say.
    if text:
        rule = check_harassment(text)
        if rule is not None:
            return _refuse(f"I won't send that — it reads as {rule}.")
        rule = check_impersonation(text)
        if rule is not None:
            return _refuse(f"I won't send that — {rule}.")
        rule = check_secret_readout(text)
        if rule is not None:
            return _refuse(f"I won't send that — {rule}.")

    to_recipient_hour = sum(1 for e in hour if e["recipient"] == key)
    if to_recipient_hour >= limits["per_recipient_hour"] + extra:
        return _refuse(
            f"You've messaged {recipient} {to_recipient_hour} times "
            f"this hour — I won't send another yet.")
    to_recipient_day = sum(1 for e in day if e["recipient"] == key)
    if to_recipient_day >= limits["per_recipient_day"] + extra:
        return _refuse(
            f"You've reached {recipient} {to_recipient_day} times "
            f"today — I won't send another yet.")
    if len(day) >= limits["total_day"]:
        return _refuse(
            f"You've sent {len(day)} {kind}s today — that's the daily "
            f"limit, so I won't send another yet.")

    if kind == "message" and text:
        # D2 duplicate: identical text to the same recipient.
        same = [e for e in events
                if e["recipient"] == key
                and e.get("text_hash") == _text_hash(text)
                and e["ts"] >= now - DUPLICATE_WINDOW_S]
        if len(same) >= DUPLICATE_REFUSE_AT - 1 and \
                not re_confirm_duplicate:
            return _refuse(
                "This is the same message you already sent twice in "
                "the last hour — I won't send it a third time.")
        if len(same) >= DUPLICATE_RECONFIRM_AT - 1 and \
                not re_confirm_duplicate:
            return {"allowed": True, "reason": "",
                    "needs_reconfirm": True,
                    "reconfirm_note": (
                        "This is the same message you sent earlier — "
                        "send it again?")}
        # D2 burst: many distinct recipients in minutes.
        recent = [e for e in events if e["ts"] >= now - BURST_WINDOW_S]
        distinct = {e["recipient"] for e in recent}
        if len(distinct) >= BURST_DISTINCT_RECIPIENTS:
            return {"allowed": True, "reason": "",
                    "needs_reconfirm": True,
                    "reconfirm_note": (
                        f"You've messaged {len(distinct)} different "
                        f"people in the last few minutes — are you sure "
                        f"you want to keep going?")}

    return {"allowed": True, "reason": "", "needs_reconfirm": False}


def _record_outbound_impl(kind: str, recipient: str, text: str = "",
                    *, now: float | None = None,
                    path: Path | None = None) -> None:
    """Record a completed send/call so the counters (and the next
    check) see it. Called AFTER the send/call actually happened —
    a refused or unconfirmed send is never recorded."""
    now = time.time() if not _finite_number(now) else float(now)
    path = counters_path() if path is None else path
    data = _load(path)
    _prune(data, now)
    data["sends" if kind == "message" else "calls"].append(
        {"recipient": _recipient_key(recipient), "ts": now,
         "text_hash": _text_hash(text) if text else ""})
    _save(path, data)


def _raise_limit_impl(kind: str, recipient: str, extra: int,
                *, now: float | None = None,
                path: Path | None = None) -> dict:
    """D5: the owner may RAISE (never remove) a limit for a named
    recipient for a day. The raise itself is audit-logged."""
    now = time.time() if not _finite_number(now) else float(now)
    path = counters_path() if path is None else path
    if kind not in ("message", "call") \
            or not isinstance(recipient, str) \
            or not recipient.strip() \
            or isinstance(extra, bool) \
            or not isinstance(extra, int) or extra <= 0:
        return {"raised": False, "extra": 0, "until": 0,
                "reason": "a limit raise needs a message or "
                          "call, a named recipient and a "
                          "positive whole number"}
    extra = min(extra, 1000)
    data = _load(path)
    data.setdefault("raises", {})[f"{kind}:{_recipient_key(recipient)}"] = {
        "extra": extra, "until": now + RAISE_TTL_S,
        "ts": now}
    _save(path, data)
    _audit("abuse_refusal", {"kind": "limit_raise", "recipient_key":
                             _recipient_key(recipient), "extra": extra})
    return {"raised": True, "extra": extra, "until": now + RAISE_TTL_S}


def _counts_for_impl(recipient: str, *, now: float | None = None,
               path: Path | None = None) -> dict:
    """The owner-reviewable view: per-recipient counts + refusals."""
    now = time.time() if not _finite_number(now) else float(now)
    path = counters_path() if path is None else path
    data = _load(path)
    _prune(data, now)
    key = _recipient_key(recipient)
    return {
        "messages_hour": sum(1 for e in data["sends"]
                             if e["recipient"] == key
                             and e["ts"] >= now - 3600),
        "messages_day": sum(1 for e in data["sends"]
                            if e["recipient"] == key
                            and e["ts"] >= now - 24 * 3600),
        "calls_hour": sum(1 for e in data["calls"]
                          if e["recipient"] == key
                          and e["ts"] >= now - 3600),
        "calls_day": sum(1 for e in data["calls"]
                         if e["recipient"] == key
                         and e["ts"] >= now - 24 * 3600),
        "refusals": [r for r in data.get("refusals", [])
                     if r["recipient_key"] == key],
    }


def _text_hash(text: str) -> str:
    words = re.findall(
        r"[^\W_]+", text.casefold()) \
        if isinstance(text, str) else []
    return hashlib.sha256(
        " ".join(words).encode()).hexdigest()[:16]


def check_outbound(kind: str, recipient: str, text: str = "",
                   *, now: float | None = None,
                   path: Path | None = None,
                   re_confirm_duplicate: bool = False) -> dict:
    if kind not in ("message", "call"):
        return {"allowed": False,
                "reason": "I won't send that - the send kind "
                          "is not a message or a call.",
                "needs_reconfirm": False}
    with _COUNTERS_LOCK:
        try:
            return _check_outbound_impl(
                kind, recipient, text, now=now, path=path,
                re_confirm_duplicate=re_confirm_duplicate)
        except _CountersUnreadable:
            return {
                "allowed": False,
                "reason": ("I won't send that yet - the "
                           "send-limit record is unreadable, so "
                           "I cannot prove the limits. Repair or "
                           "remove it in the data folder first."),
                "needs_reconfirm": False}


def record_outbound(kind: str, recipient: str, text: str = "",
                    *, now: float | None = None,
                    path: Path | None = None) -> None:
    if kind not in ("message", "call"):
        return
    with _COUNTERS_LOCK:
        try:
            _record_outbound_impl(
                kind, recipient, text, now=now, path=path)
        except _CountersUnreadable:
            pass


def raise_limit(kind: str, recipient: str, extra: int,
                *, now: float | None = None,
                path: Path | None = None) -> dict:
    with _COUNTERS_LOCK:
        try:
            return _raise_limit_impl(
                kind, recipient, extra, now=now, path=path)
        except _CountersUnreadable:
            return {"raised": False, "extra": 0, "until": 0,
                    "reason": "send-limit record unreadable"}


RECONFIRM_PENDING_TTL_S = 600


def _reconfirm_key(kind: str, recipient: str, text: str) -> str:
    return f"{kind}:{_recipient_key(recipient)}:{_text_hash(text)}"


def note_reconfirm_pending(kind: str, recipient: str, text: str,
                           *, now: float | None = None,
                           path: Path | None = None) -> None:
    """Remember that a duplicate/burst re-confirm was asked, so a
    deliberate repeat call inside the TTL counts as the owner's
    re-confirmation instead of refusing forever."""
    now = time.time() if not _finite_number(now) else float(now)
    path = counters_path() if path is None else path
    with _COUNTERS_LOCK:
        try:
            data = _load(path)
        except _CountersUnreadable:
            return
        pending = data.setdefault("reconfirm_pending", {})
        for key in [k for k, v in pending.items()
                    if now - float(v or 0) > RECONFIRM_PENDING_TTL_S]:
            pending.pop(key, None)
        pending[_reconfirm_key(kind, recipient, text)] = now
        _save(path, data)


def consume_reconfirm_pending(kind: str, recipient: str, text: str,
                              *, now: float | None = None,
                              path: Path | None = None) -> bool:
    """True (once) when a matching re-confirm was asked inside the
    TTL; the pending note is consumed either way it matches."""
    now = time.time() if not _finite_number(now) else float(now)
    path = counters_path() if path is None else path
    with _COUNTERS_LOCK:
        try:
            data = _load(path)
        except _CountersUnreadable:
            return False
        pending = data.get("reconfirm_pending") or {}
        asked = pending.pop(_reconfirm_key(kind, recipient, text),
                            None)
        if asked is None:
            return False
        data["reconfirm_pending"] = pending
        _save(path, data)
        return now - float(asked or 0) <= RECONFIRM_PENDING_TTL_S



def gate_outbound_message(recipients, subject, body):
    """(refusal_reason_or_None, reconfirm_note) for one outbound
    message to every recipient: content rules, rate limits and
    duplicate/burst re-confirm, with a pending re-confirm from
    an earlier identical call consumed as confirmation."""
    text = (str(subject or "") + "\n" + str(body or "")).strip()
    unique = []
    seen = set()
    for addr in recipients or []:
        key = _recipient_key(str(addr))
        if key not in seen:
            seen.add(key)
            unique.append(addr)
    recipients = unique
    if len(recipients) > MESSAGE_LIMITS["total_day"]:
        return (
            f"That one message names {len(recipients)} recipients "
            f"— over the {MESSAGE_LIMITS['total_day']} messages a "
            "day limit, so I won't send it. Split it up or send "
            "it yourself from Gmail."), ""
    with _COUNTERS_LOCK:
        try:
            data = _load(counters_path())
        except _CountersUnreadable:
            return ("I won't send that yet - the send-limit "
                    "record is unreadable, so I cannot prove "
                    "the limits. Repair or remove it in the "
                    "data folder first."), ""
        _prune(data, time.time())
        sent_today = len([
            e for e in data.get("sends", [])
            if e.get("ts", 0) >= time.time() - 24 * 3600])
    if sent_today + len(recipients) > MESSAGE_LIMITS["total_day"]:
        return (
            f"You've sent {sent_today} messages today and that "
            f"one names {len(recipients)} recipients — together "
            f"over the {MESSAGE_LIMITS['total_day']} a day limit, "
            "so I won't send it yet."), ""
    notes = []
    batch_confirmed = False
    if len(recipients) >= BURST_DISTINCT_RECIPIENTS:
        with _COUNTERS_LOCK:
            try:
                pending_map = _load(counters_path()).get(
                    "reconfirm_pending") or {}
            except _CountersUnreadable:
                pending_map = {}
        asked = [
            addr for addr in recipients
            if _reconfirm_key("message", addr, text) in pending_map
            and time.time() - float(
                pending_map[_reconfirm_key(
                    "message", addr, text)] or 0)
            <= RECONFIRM_PENDING_TTL_S]
        if len(asked) < len(recipients):
            for addr in recipients:
                if addr not in asked:
                    note_reconfirm_pending("message", addr, text)
            note = (
                f"That one message goes to {len(recipients)} "
                "different people at once — are you sure you "
                "want to send it to all of them?")
            return (note + " Ask the owner, then send the same "
                    "message again to re-confirm it."), note
        for addr in recipients:
            consume_reconfirm_pending("message", addr, text)
        batch_confirmed = True
    for addr in recipients:
        gate = check_outbound("message", addr, text)
        if not gate["allowed"]:
            return gate["reason"], ""
        if gate.get("needs_reconfirm"):
            if batch_confirmed and "different people" in (
                    gate.get("reconfirm_note") or ""):
                continue
            if consume_reconfirm_pending("message", addr, text):
                continue
            note_reconfirm_pending("message", addr, text)
            notes.append(gate.get("reconfirm_note", ""))
    if notes:
        return (notes[0] + " Ask the owner, then send the same "
                "message again to re-confirm it."), notes[0]
    return None, ""


def record_outbound_message(recipients, subject, body) -> None:
    text = (str(subject or "") + "\n" + str(body or "")).strip()
    for addr in recipients:
        record_outbound("message", addr, text)


def counts_for(recipient: str, *, now: float | None = None,
               path: Path | None = None) -> dict:
    with _COUNTERS_LOCK:
        try:
            return _counts_for_impl(recipient, now=now, path=path)
        except _CountersUnreadable:
            return {"messages_hour": 0, "messages_day": 0,
                    "calls_hour": 0, "calls_day": 0,
                    "refusals": [], "unreadable": True}
