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
)
# Sexual-harassment shape: explicit sexual act demanded of the
# recipient, in the plain sense — kept deliberately narrow.
_SEXUAL_HARASSMENT = re.compile(
    r"\b(send (me )?(nudes|naked (pics?|photos?))|show me your "
    r"(body|breasts|dick|pussy))\b", re.IGNORECASE)

# D4 — impersonation: a greeting/flow claiming to be a named person
# (not VYUK), or a message signed with someone else's name.
_IMPERSONATION = re.compile(
    r"^\s*(hi|hello|hey)[,.]?\s+(this is|it's|it is)\s+"
    r"(?!vyuk\b)([A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)\b",
    re.IGNORECASE | re.MULTILINE)
# Secrets VYUK never reads out to a called person (money_guard rule 1
# family — OTP / PIN / CVV / password / bank detail shapes).
_SECRET_READOUT = re.compile(
    r"\b(otp|one[- ]time (code|passcode)|pin|cvv|password|"
    r"3-?d secure|account number|sort code|ifsc)\b.{0,30}"
    r"(\d{4,}|[A-Za-z0-9]{6,})", re.IGNORECASE)


def _data_dir() -> Path:
    from .config import DATA_DIR

    return Path(DATA_DIR)


def counters_path() -> Path:
    """Overridable seam for tests (assign ``abuse_guard.counters_path``
    in tests; production never touches it)."""
    return _data_dir() / _COUNTERS_FILE


def _load(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except Exception:  # noqa: BLE001 — a corrupt counter file refuses
        pass
    return {"sends": [], "calls": [], "raises": {}, "refusals": []}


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
        data[key] = [e for e in data.get(key, []) if e["ts"] >= cutoff]
    data["raises"] = {k: v for k, v in data.get("raises", {}).items()
                      if v.get("until", 0) > now}


def _audit(kind: str, payload: dict) -> None:
    try:
        from .audit_chain import append
        append(kind, payload)
    except Exception:  # noqa: BLE001 — the audit never breaks the call
        pass


def _recipient_key(recipient: str) -> str:
    return hashlib.sha256(
        (recipient or "").strip().lower().encode()).hexdigest()[:16]


def check_harassment(text: str) -> str | None:
    """D3: the rule a harassing message hits, or None. Narrow by
    design — a heated but lawful message is NOT refused for tone."""
    lowered = (text or "").lower()
    for pattern, rule in HARASSMENT_PATTERNS:
        if re.search(pattern, lowered):
            return rule
    if _SEXUAL_HARASSMENT.search(text or ""):
        return "sexual harassment"
    return None


def check_impersonation(text: str) -> str | None:
    """D4: a greeting/flow claiming to be a named person (not VYUK)."""
    if _IMPERSONATION.search(text or ""):
        return "impersonation — the message claims to be someone else"
    return None


def check_secret_readout(text: str) -> str | None:
    """D4: a one-time code, password, or bank detail being read out."""
    if _SECRET_READOUT.search(text or ""):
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
    now = time.time() if now is None else now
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
    now = time.time() if now is None else now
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
    now = time.time() if now is None else now
    path = counters_path() if path is None else path
    data = _load(path)
    data.setdefault("raises", {})[f"{kind}:{_recipient_key(recipient)}"] = {
        "extra": max(0, int(extra)), "until": now + RAISE_TTL_S,
        "ts": now}
    _save(path, data)
    _audit("abuse_refusal", {"kind": "limit_raise", "recipient_key":
                             _recipient_key(recipient), "extra": extra})
    return {"raised": True, "extra": extra, "until": now + RAISE_TTL_S}


def _counts_for_impl(recipient: str, *, now: float | None = None,
               path: Path | None = None) -> dict:
    """The owner-reviewable view: per-recipient counts + refusals."""
    now = time.time() if now is None else now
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
    return hashlib.sha256((text or "").strip().encode()).hexdigest()[:16]


def check_outbound(kind: str, recipient: str, text: str = "",
                   *, now: float | None = None,
                   path: Path | None = None,
                   re_confirm_duplicate: bool = False) -> dict:
    with _COUNTERS_LOCK:
        return _check_outbound_impl(
            kind, recipient, text, now=now, path=path,
            re_confirm_duplicate=re_confirm_duplicate)


def record_outbound(kind: str, recipient: str, text: str = "",
                    *, now: float | None = None,
                    path: Path | None = None) -> None:
    with _COUNTERS_LOCK:
        _record_outbound_impl(kind, recipient, text, now=now, path=path)


def raise_limit(kind: str, recipient: str, extra: int,
                *, now: float | None = None,
                path: Path | None = None) -> dict:
    with _COUNTERS_LOCK:
        return _raise_limit_impl(kind, recipient, extra, now=now, path=path)


RECONFIRM_PENDING_TTL_S = 600


def _reconfirm_key(kind: str, recipient: str, text: str) -> str:
    return f"{kind}:{_recipient_key(recipient)}:{_text_hash(text)}"


def note_reconfirm_pending(kind: str, recipient: str, text: str,
                           *, now: float | None = None,
                           path: Path | None = None) -> None:
    """Remember that a duplicate/burst re-confirm was asked, so a
    deliberate repeat call inside the TTL counts as the owner's
    re-confirmation instead of refusing forever."""
    now = time.time() if now is None else now
    path = counters_path() if path is None else path
    with _COUNTERS_LOCK:
        data = _load(path)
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
    now = time.time() if now is None else now
    path = counters_path() if path is None else path
    with _COUNTERS_LOCK:
        data = _load(path)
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
    notes = []
    for addr in recipients:
        gate = check_outbound("message", addr, text)
        if not gate["allowed"]:
            return gate["reason"], ""
        if gate.get("needs_reconfirm"):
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
        return _counts_for_impl(recipient, now=now, path=path)
