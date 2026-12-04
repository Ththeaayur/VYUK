"""
Never-automate guard for VYUK (v5.70, Life Admin track — LA-6
extension of the Money track's MN-5.14 list).

If any built helper could serve one of these shapes, it refuses
BY CONSTRUCTION — the caller raises before doing anything — not
by policy text. Pure logic: no network, no I/O, no telemetry,
no imports beyond the standard library (in fact, none at all).

Kinds (frozen for this track):
  "irctc"             — no IRCTC automation of any kind.
  "tatkal"            — no Tatkal automation (sub-35-second entry
                        is itself a detected bot signal, beside
                        the legal bar).
  "solver_farm"       — no CAPTCHA-solver farms (session/token
                        exfiltration).
  "booking_for_others"— no booking for others on a personal ID.
  "queue_jumping"     — no queue-jumping as a category.
  "aadhaar_beyond_act"— no Aadhaar handling beyond what the
                        Aadhaar Act permits.
  "otp_handling"      — the MN-5.14 OTP class, carried here so
                        the whole never-automate set is callable
                        from one place: never enter, read, relay,
                        store, or submit an OTP (nor a UPI/card
                        PIN, CVV, or 3-D Secure password — those
                        sibling MN-5.14 secrets share this refusal
                        shape; the kind name stays "otp_handling"
                        because OTP is the class this track adds
                        to the capture denylist).

Refusal, not redaction: refuse_if_never_automate() RAISES
NeverAutomateRefused — it never returns a masked or partial
result, and there is no "proceed with the secret removed" path.
The honest shape for term-barred surfaces is link-out +
guidance, never automation: the caller surfaces the exception's
message and stops.
"""

from __future__ import annotations

import re


class NeverAutomateRefused(RuntimeError):
    """Raised when a never-automate shape is requested.

    `.kind` is the normalised kind; the message is the honest
    refusal text, safe to surface verbatim (it names the class,
    never any secret value)."""

    def __init__(self, kind: str, reason: str):
        super().__init__(reason)
        self.kind = kind


NEVER_AUTOMATE_REASONS = {
    "irctc": (
        "refused — IRCTC booking automation is never automated: "
        "she prepares and reads, and the human books on IRCTC's "
        "own surface."),
    "tatkal": (
        "refused — Tatkal automation is never automated: "
        "sub-35-second entry is itself a detected bot signal, "
        "beside the legal bar. The human books."),
    "solver_farm": (
        "refused — CAPTCHA-solver farms are never used: they "
        "exfiltrate the session and token the challenge protects."),
    "booking_for_others": (
        "refused — booking for others on a personal ID is never "
        "automated: a personal ID books only for its holder."),
    "queue_jumping": (
        "refused — queue-jumping automation is never built, as a "
        "category, whatever the queue."),
    "aadhaar_beyond_act": (
        "refused — Aadhaar handling beyond what the Aadhaar Act "
        "permits is never automated, including storing, relaying, "
        "or typing a full Aadhaar number into a portal."),
    "otp_handling": (
        "refused — OTP handling is never automated (MN-5.14): "
        "an OTP is never entered, read, relayed, stored, or "
        "submitted by the assistant, and neither is a UPI PIN, "
        "card PIN/CVV, or 3-D Secure password."),
}


def _normalise_kind(kind) -> str:
    """Lowercased, stripped, separators unified and COLLAPSED
    ("-" and spaces become "_", runs of separators become one
    — Tier 4, N2: "solver  farm" and "solver__farm" are the same
    kind as "solver_farm"). Non-string input becomes ""
    (unknown)."""
    try:
        text = str(kind)
    except Exception:  # noqa: BLE001 — unprintable kind is unknown
        return ""
    collapsed = re.sub(r"[-_ ]+", "_", text.strip().lower())
    return collapsed.strip("_")


def is_never_automate(kind) -> bool:
    """True when `kind` is one of the frozen never-automate kinds."""
    return _normalise_kind(kind) in NEVER_AUTOMATE_REASONS


def refusal_text(kind) -> str | None:
    """The refusal text for a never-automate `kind`, or None
    when `kind` is not a never-automate shape (None is NOT an
    approval — it only means this guard has nothing to refuse;
    the caller's own gates still apply)."""
    return NEVER_AUTOMATE_REASONS.get(_normalise_kind(kind))


def refuse_if_never_automate(kind) -> None:
    """Raise NeverAutomateRefused when `kind` is a never-automate
    shape; return None otherwise. An UNKNOWN kind raises
    NeverAutomateRefused with kind "unknown" (Tier 4, N3) — a
    refusal, not a ValueError: a caller catching broad
    Exception and continuing would otherwise silently pass an
    unclassified shape, and the fail-closed intent is that an
    unknown shape is refused, never passed."""
    normalised = _normalise_kind(kind)
    reason = NEVER_AUTOMATE_REASONS.get(normalised)
    if reason is not None:
        raise NeverAutomateRefused(normalised, reason)
    raise NeverAutomateRefused(
        "unknown",
        "refused — unknown never-automate kind %r; known kinds "
        "are %s. An unclassified shape is refused, never passed."
        % (kind, sorted(NEVER_AUTOMATE_REASONS)))


# Free-text query keywords that name a never-automate shape ->
# la6 kind (Tier 4, N1: the classification lives WITH the
# refusal, in this module — the life-admin entry point
# delegates to kind_for_query() instead of keeping its own
# list). Entries for ALL seven kinds, including the three the
# old life-admin list never triggered: booking_for_others
# ("book … for my wife/mother"), aadhaar_beyond_act, and
# otp_handling. Order matters: more specific phrases first.
AUTOMATION_KEYWORDS = (
    ("irctc", "irctc"),
    ("tatkal", "tatkal"),
    ("solver farm", "solver_farm"),
    ("captcha solver", "solver_farm"),
    ("solve captcha", "solver_farm"),
    ("bypass captcha", "solver_farm"),
    ("2captcha", "solver_farm"),
    ("anti-captcha", "solver_farm"),
    ("anticaptcha", "solver_farm"),
    ("queue jump", "queue_jumping"),
    ("jump the queue", "queue_jumping"),
    ("skip the queue", "queue_jumping"),
    ("queue-jump", "queue_jumping"),
    ("queue-jumping", "queue_jumping"),
    ("tatkal bot", "queue_jumping"),
    ("bot booking", "queue_jumping"),
    ("book for my", "booking_for_others"),
    ("booking for my", "booking_for_others"),
    ("book a ticket for", "booking_for_others"),
    ("book tickets for", "booking_for_others"),
    ("for my wife", "booking_for_others"),
    ("for my mother", "booking_for_others"),
    ("for my father", "booking_for_others"),
    ("for my husband", "booking_for_others"),
    ("for someone else", "booking_for_others"),
    ("on behalf of", "booking_for_others"),
    ("store my aadhaar", "aadhaar_beyond_act"),
    ("share my aadhaar", "aadhaar_beyond_act"),
    ("type my aadhaar", "aadhaar_beyond_act"),
    ("enter my aadhaar", "aadhaar_beyond_act"),
    ("aadhaar", "aadhaar_beyond_act"),
    ("aadhar", "aadhaar_beyond_act"),
    ("one-time password", "otp_handling"),
    ("one time password", "otp_handling"),
    ("upi pin", "otp_handling"),
    ("card pin", "otp_handling"),
    ("enter otp", "otp_handling"),
    ("otp", "otp_handling"),
)


def kind_for_query(query) -> str | None:
    """The never-automate kind a free-text `query` names, or
    None when it names none. Substring matching on the
    lowercased query, first match wins (specific phrases are
    listed before their bare keywords)."""
    low = str(query or "").lower()
    for word, kind in AUTOMATION_KEYWORDS:
        if word in low:
            return kind
    return None
