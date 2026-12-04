"""Part of the core/google_services.py split (B25): google_services_helpers. Move only — see core/google_services.py for the facade."""



GMAIL_SEND_SCOPE = "https://www.googleapis.com/auth/gmail.send"


CALENDAR_EVENTS_SCOPE = "https://www.googleapis.com/auth/calendar.events"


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
    return text[:120]


def _auth_detail(exc: Exception) -> str:
    """The full auth-failure text for a user-facing message.

    Commercial Phase 0 (2026-12-02): _short() truncated auth
    errors to 120 chars, so a Google refusal arrived as
    "Couldn't connect to Google (invalid_client…)" with the
    actual cause cut off — the user could not tell a wrong
    client type from an unverified app from a revoked token.
    Auth errors are the one place the full text is the fix, so
    this returns it whole. The 2000-char cap is only a guard
    against a giant traceback landing in a QLabel; a real
    Google refusal is far shorter, and the cap is high enough
    that no real refusal is ever cut.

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
    lowered = text.lower()
    if ("access_denied" in lowered
            or "completed the google verification" in lowered
            or "app isn't verified" in lowered
            or "app is not verified" in lowered
            or "unverified app" in lowered):
        return (
            text[:2000] + " — VYUK is still waiting for Google "
            "verification (the app is in Testing), so only test "
            "accounts can sign in right now.")
    return text[:2000]
