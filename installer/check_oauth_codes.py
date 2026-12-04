#!/usr/bin/env python3
"""Build-time check for the Gemini OAuth codes (commercial Phase 0).

"Continue with Google" was dead in every build because nothing
ever injected VYUK's own OAuth client codes — ``core/gemini_oauth``
returned ``_NO_CODES`` before a browser opened. The codes live on
the BUILD machine (its own secret store), never in the repo: the
freeze step (``installer/vyuk.spec``) reads them from the
environment and writes them into the frozen bundle. This script
is the loud gate for that step — run it before freezing:

    python installer/check_oauth_codes.py --require

Exit 0: both codes are present in the environment.
Exit 1 (with --require): one or both are missing — the release
build must NOT proceed, or it ships a dead sign-in button.
Without --require it only prints the status and exits 0 (so a
dev box without codes is a note, not a failure).

Stdlib only, so it runs on the build machine with no deps.
"""

from __future__ import annotations

import os
import re
import sys

REQUIRED = ("GEMINI_OAUTH_CLIENT_ID", "GEMINI_OAUTH_CLIENT_SECRET")

# O1: a placeholder passes the old "present and non-blank" gate
# and ships a dead sign-in button — the gate now requires the
# REAL shapes. A Google desktop OAuth client id is
# <digits>-<base64url>.apps.googleusercontent.com; a client
# secret is GOCSPX-<16+ base64url chars>.
_CLIENT_ID_RE = re.compile(
    r"^[0-9]+-[A-Za-z0-9_-]+\.apps\.googleusercontent\.com$")
_CLIENT_SECRET_RE = re.compile(r"^GOCSPX-[A-Za-z0-9_-]{16,}$")

# Whole-value placeholders, case-insensitive: a value that IS
# one of these (or contains one as a word) is not a code.
_PLACEHOLDERS = (
    "id", "secret", "placeholder", "xxx", "todo", "your-client-id",
    "your-client-secret", "change-me", "replace-me", "example",
    "none", "null", "test", "fake",
)


def _placeholder_reason(value: str) -> str | None:
    """Why `value` is not a real code, or None when it looks
    like one. Compares the whole value (case-insensitive) and
    its hyphen/underscore words, so "Your-Client-ID" and
    "xxx-123" are caught but a real code containing "test" as a
    substring is not."""
    lowered = value.strip().lower()
    if lowered in _PLACEHOLDERS:
        return "placeholder"
    words = set(re.split(r"[-_]", lowered))
    if words & set(_PLACEHOLDERS):
        return "placeholder"
    return None


def check_oauth_codes(env: dict | None = None) -> tuple[bool, str]:
    """(ok, detail) — ok when both codes are present, non-blank,
    not placeholders, and shaped like real Google OAuth codes.
    The detail never contains a code value."""
    source = os.environ if env is None else env
    missing = [k for k in REQUIRED if not str(source.get(k) or "").strip()]
    if missing:
        return (False,
                "missing Gemini OAuth code(s): " + ", ".join(missing) +
                " — set them on the build machine (from its secret "
                "store, never committed) before freezing, or the "
                "release ships a dead 'Continue with Google' button.")
    bad: list[str] = []
    client_id = str(source.get("GEMINI_OAUTH_CLIENT_ID") or "").strip()
    client_secret = str(
        source.get("GEMINI_OAUTH_CLIENT_SECRET") or "").strip()
    # Shape first: a real-shaped code always passes, so the
    # placeholder wording can never false-positive on a real
    # code whose random part happens to contain "id" or "test".
    # A non-shaped value gets the friendlier placeholder wording
    # when it looks like one, the shape wording otherwise.
    if not _CLIENT_ID_RE.match(client_id):
        if _placeholder_reason(client_id) is not None:
            bad.append("GEMINI_OAUTH_CLIENT_ID looks like a placeholder")
        else:
            bad.append("GEMINI_OAUTH_CLIENT_ID is not shaped like a "
                       "Google OAuth client id")
    if not _CLIENT_SECRET_RE.match(client_secret):
        if _placeholder_reason(client_secret) is not None:
            bad.append(
                "GEMINI_OAUTH_CLIENT_SECRET looks like a placeholder")
        else:
            bad.append("GEMINI_OAUTH_CLIENT_SECRET is not shaped like "
                       "a Google OAuth client secret")
    if bad:
        return (False,
                "invalid Gemini OAuth code(s): " + "; ".join(bad) +
                " — set the real codes on the build machine (from "
                "its secret store, never committed) before freezing, "
                "or the release ships a dead 'Continue with Google' "
                "button.")
    return (True, "both Gemini OAuth codes are present on this "
                  "build machine.")


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    require = "--require" in args
    ok, detail = check_oauth_codes()
    print(("OK: " if ok else "MISSING: ") + detail)
    if require and not ok:
        print("FAIL: refusing a release freeze without the OAuth "
              "codes (VYUK_REQUIRE_OAUTH_CODES is set).")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
