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
import sys

REQUIRED = ("GEMINI_OAUTH_CLIENT_ID", "GEMINI_OAUTH_CLIENT_SECRET")


def check_oauth_codes(env: dict | None = None) -> tuple[bool, str]:
    """(ok, detail) — ok when both codes are present and non-blank.
    The detail never contains a code value."""
    source = os.environ if env is None else env
    missing = [k for k in REQUIRED if not str(source.get(k) or "").strip()]
    if missing:
        return (False,
                "missing Gemini OAuth code(s): " + ", ".join(missing) +
                " — set them on the build machine (from its secret "
                "store, never committed) before freezing, or the "
                "release ships a dead 'Continue with Google' button.")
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
