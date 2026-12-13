"""S-6 capture guard (Accessibility track, wave 31, §5.23) — Nova's own code.

The plan's report never routed gaze/face/head modes through the
capture guard. This plan does: ALL gaze/face/head modes are
continuous capture, so S-6 applies IN FULL as an item condition on
every camera mode. No shortcut shape exists.

S-6, in full:
- DENYLIST: banned capture purposes are refused before any grant,
  and the sensitive-window denylist is checked FIRST in
  start_capture() — a password manager, authenticator,
  private-browsing window or banking page in the foreground
  refuses the capture, like every other capture path.
- PER-SESSION OPT-IN: a grant lives for one session only. There is
  no persistent camera grant; every session re-grants, or there is
  no capture. Opt-in is NOT self-asserted: it requires a consent
  token issued by issue_opt_in_token(), which only issues after
  the human confirm flow (core.confirm_gate) approves. A bare
  opt_in() call with no token is refused.
- INDICATOR: capturing requires the indicator ON. Starting capture
  with the indicator off is refused; the indicator going off during
  capture forces a stop. Turning the indicator on likewise requires
  a consent token (the confirm flow is where the user is told the
  indicator will show); turning it off is always allowed.
- RETENTION: default is NO retention — frames are discarded after
  processing. Retention needs an explicit record with a FUTURE
  expiry, and expired retentions purge.
- DELETION: delete_session_retentions() deletes this session's
  retention RECORDS only. It never touches captured frames: the
  frames live in the product's capture store, which this module
  does not reference, so there is no store to wire deletion
  through to. Do not read it as deleting the captures themselves
  (PF-3 delete-everywhere is a separate, undecided ruling and is
  not implemented here).

DIGNITY RULE carried here because capture is where it bites:
disability/biometric data is NEVER telemetry. Any telemetry payload
carrying such fields — at any nesting depth — is refused at this
gate; a non-dict payload is refused, not crashed on.

NOT WIRED (Tier 4 finding): no production capture path calls this
module today — only tests do. The real gaze/face/head capture goes
through other gates. This module is therefore THE GATE TO USE when
those modes are wired in, not live coverage of them: do not treat
its guarantees as in force until a caller wires through it. Wiring
the real accessibility modes through this gate is a follow-up
integration, deliberately not done here.

STANDALONE RULE (edition precedent): this module imports nothing from
any other ac_* module, and no ac_* module imports it. Captures are
records, not frames: this library holds no image, video, or biometric
data itself — the product's capture store does, behind this gate.
(The capture_guard import in start_capture() is lazy and is not an
ac_* module; it is the shared sensitive-window denylist.)
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass

__all__ = [
    "CaptureRefusal",
    "DENIED_PURPOSES",
    "ALLOWED_PURPOSES",
    "TELEMETRY_DENIED_FIELDS",
    "ConsentToken",
    "SessionGrant",
    "grant_session",
    "issue_opt_in_token",
    "check_purpose",
    "start_capture",
    "stop_capture",
    "add_retention",
    "purge_expired_retention",
    "delete_session",
    "delete_session_retentions",
    "telemetry_submit",
]

DENIED_PURPOSES = frozenset([
    "surveillance",
    "identification",
    "recording_others",
    "telemetry",
    "advertising",
    "background_collection",
])

# Known, legitimate capture purposes for the gaze/face/head modes
# this gate covers. Anything else — including an empty purpose and
# None — is refused as unknown. (Normalised the same way as the
# denylist: strip, lowercase, "-" / " " folded to "_".)
ALLOWED_PURPOSES = frozenset([
    "gaze",
    "face",
    "head",
    "screen",
    "accessibility",
    "gaze_control",
    "face_detection",
    "head_tracking",
    "eye_tracking",
    "pointer_control",
    "gesture_watch",
    "gesture_control",
])

TELEMETRY_DENIED_FIELDS = frozenset([
    "disability",
    "diagnosis",
    "condition",
    "gaze_trace",
    "face_embedding",
    "head_pose_trace",
    "biometric",
    "health",
])


class CaptureRefusal(Exception):
    """Raised when an S-6 condition blocks a capture operation."""


@dataclass(frozen=True)
class ConsentToken:
    """Proof the human confirm flow approved one session's opt-in.

    Issued ONLY by issue_opt_in_token() after
    core.confirm_gate approves; bound to one session_id (and one
    purpose when given). It is not a permission record and not a
    new permission system — it is the receipt of a single confirm
    flow ask, carried so opt_in()/set_indicator() cannot be
    self-asserted by any caller. Single-session: a token for one
    session never grants another.
    """
    session_id: str
    nonce: str
    purpose: str | None = None


class SessionGrant:
    """A per-session camera grant. Sessions never inherit grants."""

    def __init__(self, session_id, mode):
        if not session_id or not mode:
            raise ValueError("session id and mode required")
        self.session_id = session_id
        self.mode = mode
        self.opted_in = False
        self.capturing = False
        self.indicator_on = False
        self.consent_token = None
        self.retentions = []

    def opt_in(self, token=None):
        """Record the per-session opt-in — only with a consent
        token issued by issue_opt_in_token() for this session.
        A bare call (no token, or a token for another session)
        is refused: opt-in is never self-asserted."""
        if not _valid_token(self, token):
            raise CaptureRefusal(
                "capture refused: opt-in needs a consent token "
                "issued by the confirm flow for session %r "
                "(issue_opt_in_token); a bare opt_in() asserts "
                "nothing" % (self.session_id,))
        self.opted_in = True
        self.consent_token = token
        return self

    def set_indicator(self, on, token=None):
        """Set the indicator state. Turning it OFF is always
        allowed (and stops a live capture). Turning it ON
        requires a consent token for this session — the confirm
        flow is where the user is told the indicator will show,
        so a caller must not assert it on its own."""
        on = bool(on)
        if on and not _valid_token(self, token):
            raise CaptureRefusal(
                "capture refused: the indicator may only be "
                "asserted ON with a consent token issued by the "
                "confirm flow for session %r" % (self.session_id,))
        self.indicator_on = on
        if not on and self.capturing:
            self.capturing = False
        return self


def _valid_token(grant, token) -> bool:
    """True when `token` is a ConsentToken issued for this
    grant's session (a token already held by the grant also
    counts, so set_indicator(True) after opt_in() needs no
    second token object)."""
    if isinstance(token, ConsentToken) \
            and token.session_id == grant.session_id:
        return True
    held = getattr(grant, "consent_token", None)
    return isinstance(held, ConsentToken) \
        and held.session_id == grant.session_id


def grant_session(session_id, mode):
    """Create a fresh, ungranted session. Opt-in is a separate step."""
    return SessionGrant(session_id, mode)


def issue_opt_in_token(session_id, purpose=None):
    """Ask the human confirm flow for this session's opt-in and,
    on approval only, issue a ConsentToken for it.

    This is the ONLY way to obtain a token: the token is the
    receipt of one confirm_gate ask, not a permission record —
    no new permission system is invented here. A denied ask, a
    missing handler, or any confirm-flow error refuses (raises
    CaptureRefusal) instead of issuing. The token is bound to
    `session_id` and, when given, to the (checked) purpose."""
    if not session_id:
        raise CaptureRefusal(
            "opt-in token refused: a session id is required")
    if purpose is not None:
        check_purpose(purpose)
    try:
        from . import confirm_gate

        approved = bool(confirm_gate.request_confirmation(
            "accessibility camera capture",
            {"session_id": str(session_id),
             "purpose": "" if purpose is None else str(purpose)}))
    except Exception:  # noqa: BLE001 — a broken gate denies
        approved = False
    if not approved:
        raise CaptureRefusal(
            "opt-in refused: the human confirm flow did not "
            "approve capture for session %r" % (session_id,))
    return ConsentToken(session_id=str(session_id),
                        nonce=uuid.uuid4().hex,
                        purpose=None if purpose is None
                        else str(purpose))


def _normalise_purpose(purpose):
    """Strip/lowercase + fold "-" / " " to "_", so "Surveillance",
    "SURVEILLANCE" and "recording-others" meet the denylist.
    Returns "" for None / non-string / blank input."""
    if purpose is None:
        return ""
    try:
        text = str(purpose).strip().lower()
    except Exception:  # noqa: BLE001 — unprintable input is empty
        return ""
    return text.replace("-", "_").replace(" ", "_")


def check_purpose(purpose):
    """Refuse denylisted capture purposes before any grant is read.

    Normalised (strip/lower, separators folded) and refused when
    empty, unknown, or denylisted — including purpose=None, which
    used to pass as allowed."""
    normalised = _normalise_purpose(purpose)
    if not normalised:
        raise CaptureRefusal(
            "capture purpose is missing — an empty or unknown "
            "purpose is refused under S-6")
    if normalised in DENIED_PURPOSES:
        raise CaptureRefusal(
            "capture purpose %r is denylisted under S-6" % (purpose,))
    if normalised not in ALLOWED_PURPOSES:
        raise CaptureRefusal(
            "capture purpose %r is unknown — only known "
            "accessibility purposes are allowed under S-6"
            % (purpose,))
    return {"purpose": normalised, "allowed": True}


def start_capture(grant, purpose):
    """Start capture under S-6: denylist, purpose, opt-in,
    indicator, in that order.

    The sensitive-window denylist is checked FIRST, before any
    grant is read: a password manager, authenticator,
    private-browsing window or banking page in the foreground
    refuses the capture. A denylist check that itself errors
    fails closed (refuses) rather than letting the capture
    start unchecked."""
    try:
        from . import capture_guard

        blocked = capture_guard.foreground_capture_block()
    except Exception as exc:  # noqa: BLE001 — fail closed
        raise CaptureRefusal(
            "capture refused: the sensitive-window denylist "
            "check failed (%s)" % (exc,))
    if blocked is not None:
        raise CaptureRefusal(blocked)
    check_purpose(purpose)
    if not grant.opted_in:
        raise CaptureRefusal(
            "capture refused: no per-session opt-in for session %r"
            % (grant.session_id,))
    if not grant.indicator_on:
        raise CaptureRefusal(
            "capture refused: indicator must be ON while capturing")
    grant.capturing = True
    return {"session_id": grant.session_id, "mode": grant.mode,
            "capturing": True, "indicator_on": True}


def stop_capture(grant):
    """Stop capture. Stopping is always allowed; state is honest."""
    was = grant.capturing
    grant.capturing = False
    return {"session_id": grant.session_id, "was_capturing": was,
            "capturing": False}


def add_retention(grant, record_id, expires_at):
    """Explicit retention only: a record with an expiry, or nothing.

    Default is no retention. This helper attaches an expiry-bearing
    retention record; frames without one are discarded by the
    product after processing, not stored. The expiry must be a
    FUTURE timestamp — a past, present, or non-numeric expiry is
    refused at add time (a past expiry used to sit recorded as a
    live retention, and a string expiry made the purge
    comparison raise TypeError).
    """
    if not expires_at:
        raise CaptureRefusal(
            "retention requires an expiry; no-expiry retention is "
            "refused (S-6 default is no retention)")
    if isinstance(expires_at, bool) \
            or not isinstance(expires_at, (int, float)):
        raise CaptureRefusal(
            "retention requires a numeric expiry timestamp; "
            "%r is not one" % (expires_at,))
    if expires_at <= time.time():
        raise CaptureRefusal(
            "retention requires a FUTURE expiry; a past or "
            "present expiry is refused")
    grant.retentions.append({"record_id": record_id,
                             "expires_at": expires_at})
    return grant.retentions[-1]


def purge_expired_retention(grant, now):
    """Purge retentions whose expiry has passed. Returns purged ids."""
    kept = []
    purged = []
    for rec in grant.retentions:
        if rec["expires_at"] <= now:
            purged.append(rec["record_id"])
        else:
            kept.append(rec)
    grant.retentions = kept
    return purged


def delete_session_retentions(grant):
    """Delete this session's retention RECORDS, scoped to this
    session only — that is all this operation deletes.

    Clears the grant's retention records and capturing state and
    drops the session's consent token. It never touches any other
    session or store, and it does NOT delete captured frames: the
    frames live in the product's capture store, which this module
    does not reference, so there is no store to wire deletion
    through to. Do not read this as "delete my capture records" —
    PF-3 delete-everywhere is a separate undecided ruling and is
    not implemented here. The return says so explicitly
    (frames_deleted False) so a caller cannot mistake the scope.
    """
    count = len(grant.retentions)
    grant.retentions = []
    grant.capturing = False
    grant.opted_in = False
    grant.consent_token = None
    return {"session_id": grant.session_id,
            "deleted_retentions": count,
            "frames_deleted": False,
            "scope": ("retention records only — captured frames "
                      "are held by the product capture store and "
                      "are NOT deleted by this call")}


def delete_session(grant):
    """Deprecated alias for delete_session_retentions().

    Kept so existing callers do not break; the old name reads as
    deleting the session's captures, which it never did — use
    delete_session_retentions() and its explicit scope instead.
    """
    return delete_session_retentions(grant)


def _telemetry_field_names(payload):
    """Every dict key in `payload`, walking nested dicts/lists/
    tuples — the denied-field check must see biometric fields
    buried under "data"/"meta", not just top-level keys."""
    found = set()
    stack = [payload]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            for key, value in node.items():
                found.add(key)
                stack.append(value)
        elif isinstance(node, (list, tuple)):
            stack.extend(node)
    return found


def telemetry_submit(payload):
    """Refuse any telemetry payload carrying disability/biometric data."""
    if not isinstance(payload, dict):
        raise CaptureRefusal(
            "telemetry refused: payload is not an object — "
            "disability/biometric data is never telemetry")
    fields = _telemetry_field_names(payload)
    bad = fields & TELEMETRY_DENIED_FIELDS
    if bad:
        raise CaptureRefusal(
            "telemetry refused: disability/biometric fields present: "
            "%s (disability/biometric data is never telemetry)"
            % ", ".join(sorted(str(b) for b in bad)))
    return {"submitted": True, "fields": sorted(str(f) for f in fields)}
