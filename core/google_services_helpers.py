"""Part of the core/google_services.py split (B25): google_services_helpers. Move only — see core/google_services.py for the facade."""



GMAIL_SEND_SCOPE = "https://www.googleapis.com/auth/gmail.send"


# Phase 14 (14a, 2026-12-05): the mail-read scope. RESTRICTED —
# public release needs verification + a paid annual CASA
# assessment (plan §1e: no $0 public route found; Testing-mode
# and BYOK are the $0 routes). It is in the default set because
# the app IS in Testing today, where requesting it for listed
# test users is lawful; the public gate is the release
# checklist, not the request (D-A42).
GMAIL_READONLY_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"


# Phase 14 (14a, 2026-12-05): the draft scope — drafts.create
# accepts ONLY gmail.compose / gmail.modify / mail.google.com;
# gmail.send alone does not reach drafts (verified against
# Google's scope reference via third-party guides, 2026-12-05;
# re-check Google's own page at verification time). ALSO
# RESTRICTED, so it joins the same Testing/BYOK-only release
# gate as gmail.readonly — no new $ cost beyond the one CASA
# assessment, but the verification submission must list both
# restricted scopes. It grants no read and no delete, and it
# also permits sending — which gmail.send already permits, so
# it widens nothing VYUK can do beyond the existing send.
GMAIL_COMPOSE_SCOPE = "https://www.googleapis.com/auth/gmail.compose"


CALENDAR_EVENTS_SCOPE = "https://www.googleapis.com/auth/calendar.events"


# Phase 20 (2026-12-06): the YouTube upload scope. SENSITIVE, not
# Restricted (confirmed 2026-12-06 — OAuth verification required, no
# CASA; quota 10,000 units/day/project, 1,600 per insert, ~6/day).
# It is deliberately NOT in VYUK_SCOPES (google_signin.py): R20-YT-2
# recommends opt-in second consent (smallest verification blast
# radius), so the scope is requested only when the owner explicitly
# enables YouTube upload (google_signin.connect_youtube_upload),
# never in the default sign-in. videos.insert is the only call it
# authorises; edits/deletes need youtube.force-ssl below.
YOUTUBE_UPLOAD_SCOPE = "https://www.googleapis.com/auth/youtube.upload"


# W-82 (Wave 3d): the YouTube Studio scope — videos.update /
# videos.delete / channel list. SENSITIVE, not Restricted (same
# family as the upload scope). Also NOT in VYUK_SCOPES, same
# R20-YT-2 opt-in second consent: requested only when the owner
# explicitly enables YouTube Studio management
# (youtube_upload.connect_youtube_studio), never in the default
# sign-in. Quota: update 50 units, delete 50, list 1-3.
YOUTUBE_STUDIO_SCOPE = "https://www.googleapis.com/auth/youtube.force-ssl"


# Commercial Phase 1 (2026-12-03): the narrower calendar-read
# scope. The $0 default scope set reads the calendar through
# calendar.events.readonly (events only) instead of the broader
# calendar.readonly — same reads VYUK actually makes, least
# privilege for the verification submission.
CALENDAR_EVENTS_READONLY_SCOPE = (
    "https://www.googleapis.com/auth/calendar.events.readonly"
)


_LIBS_MISSING = (
    "Google sign-in isn't available in this build of VYUK — "
    "the Google sign-in part didn't make it into the package."
)


_WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
           "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def _short(exc: Exception) -> str:
    """A compact parenthetical for failure strings — enough for the
    GUI tooltip / log layer, short enough to speak around."""
    text = str(exc).strip() or type(exc).__name__
    try:
        from .distribution_hardening import _scrub_text

        text = _scrub_text(text)
    except Exception:
        pass
    return text[:120]


def _auth_detail(exc: Exception) -> str:
    """The full auth-failure text for a user-facing message.

    Commercial Phase 0 (2026-12-02): _short() truncated auth
    errors to 120 chars, so a Google refusal arrived as
    "Couldn't connect to Google (invalid_client…)" with the
    actual cause cut off — the user could not tell a wrong
    client type from an unverified app from a revoked token.
    Auth errors are the one place the full text is the fix, so
    this returns it sanitized at a 300-char cap — long enough
    for a real Google refusal, short enough that no giant
    traceback lands in a QLabel.

    Mac Phase 2: a Testing-mode refusal is NAMED, not just
    quoted. When Google refuses because the app has not
    finished verification (a non-test account hitting an app
    still in Testing — the OAuth error is access_denied, "This
    app isn't verified" / "has not completed the Google
    verification process"), the raw text alone reads as a
    generic denial. The sentence below names the state — the
    same state on macOS and Windows, never a Mac-specific
    error — so the user knows it is the verification wait,
    not their account. Other errors pass through unchanged."""
    text = str(exc).strip() or type(exc).__name__
    try:
        from .distribution_hardening import _scrub_text

        text = _scrub_text(text)
    except Exception:
        pass
    lowered = text.lower()
    if ("access_denied" in lowered
            or "completed the google verification" in lowered
            or "app isn't verified" in lowered
            or "app is not verified" in lowered
            or "unverified app" in lowered):
        return (
            "Google has not finished checking VYUK yet, so "
            "only test accounts can sign in right now. Sign "
            "in with a test account, or wait for Google to "
            "finish.")
    from .plain_errors import sanitize_error_text

    clean = sanitize_error_text(text, limit=300)
    if clean:
        return clean
    return ("Google refused the sign-in, and the reason is "
            "not clear. Sign in again; if it keeps happening, "
            "restart VYUK.")


def _google_api_failure(exc: Exception, thing: str) -> str:
    text = (type(exc).__name__ + ": " + str(exc)).lower()
    status = None
    for attr in ("code", "status_code", "status"):
        value = getattr(exc, attr, None)
        if isinstance(value, int):
            status = value
            break
        resp = getattr(exc, "resp", None)
        value = getattr(resp, "status", None) if resp is not None else None
        if isinstance(value, int):
            status = value
            break
    if status == 429 or any(marker in text for marker in (
            "ratelimitexceeded", "rate limit", "quota",
            "resource_exhausted", "too many requests")):
        return (
            f"The Google allowance for {thing} is used up "
            "for now. Wait a while and try again.")
    if status == 401 or any(marker in text for marker in (
            "invalid_grant", "unauthenticated", "unauthorized")):
        return (
            "Your Google sign-in has expired or was revoked - "
            "open Settings and sign in again, then retry.")
    if status is not None and status >= 500 or any(
            marker in text for marker in (
                "service unavailable", "temporarily unavailable",
                "bad gateway", "gateway timeout", "internal error",
                "backend error")):
        return (
            f"Google is having trouble right now, so {thing} "
            "could not be read. This is not your connection "
            "or your sign-in. Try again in a little while.")
    if isinstance(exc, (ConnectionError, TimeoutError)) or any(
            marker in text for marker in (
                "getaddrinfo", "name resolution", "name or service",
                "dns", "unreachable", "timed out", "timeout",
                "connection", "network")):
        return (
            f"VYUK could not reach Google to read {thing} "
            "just now. Check this PC's internet connection "
            "and try again.")
    from .plain_errors import plain_error_text

    return (f"VYUK could not read {thing} just now. "
            + plain_error_text(exc))
