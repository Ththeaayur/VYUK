"""
VYUK's build version — the single source of truth (v5.10).

`VERSION` is what core/health/updater.py compares the update feed against
and what the staging/backup bookkeeping records. The Settings About
label derives from this value (v5.3) — this module is the only place
the version is written down.

Version strings are dotted numerics ("5.2.0"). Comparison is
numeric-tuple based — "5.10.0" is NEWER than "5.9.0" — via
`parse_version` below; never compare version strings lexically.
"""

from __future__ import annotations

VERSION = "1.0.0"


def parse_version(text: object) -> tuple[int, ...] | None:
    """Parses a dotted-numeric version string into a comparable
    tuple of ints, or None when the text isn't one. Each component
    must be a non-negative ASCII integer; anything else ("5.x",
    "v5.2", "", None, non-ASCII digits) is unparseable rather
    than silently coerced. Never raises: str.isdigit() accepts
    characters int() rejects (superscripts), so the digit test
    is ASCII-explicit."""
    if not isinstance(text, str) or len(text) > 64:
        return None
    parts = text.strip().split(".")
    if not parts or len(parts) > 8 or any(
            not p or len(p) > 9
            or any(c not in "0123456789" for c in p) for p in parts):
        return None
    return tuple(int(p) for p in parts)


def canonical_version(text: object) -> str | None:
    """The one spelling of a version, or None when unparseable.
    Identity comparisons (revoked lists, bad-version marks,
    staged markers) must use this, never the raw string:
    "01.1.0", " 1.1.0 " and "1.1" are the same build as
    "1.1.0", and a respelled feed version must not slip past a
    revocation or a bad-version mark. Trailing zero components
    drop, then the result pads to three components."""
    parsed = parse_version(text)
    if parsed is None:
        return None
    parts = list(parsed)
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    while len(parts) < 3:
        parts.append(0)
    return ".".join(str(p) for p in parts)


def version_newer(candidate: str, current: str) -> bool:
    """True when `candidate` is strictly newer than `current`.
    Unparseable input is never "newer" — a garbled feed must not
    trigger an update. Shorter tuples pad with zeros, so "5.2"
    equals "5.2.0"."""
    cand = parse_version(candidate)
    cur = parse_version(current)
    if cand is None or cur is None:
        return False
    width = max(len(cand), len(cur))
    cand += (0,) * (width - len(cand))
    cur += (0,) * (width - len(cur))
    return cand > cur
