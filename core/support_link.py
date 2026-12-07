"""The in-app Help entry's destination (installer plan I3, §2.2).

One constant, one builder. The support page is the project's
GitHub Issues page — the live support surface today (the §2.2
download page, Phase 5, will own a support page of its own; when
it exists, repoint SUPPORT_URL here and every Help entry follows).
The version is prefilled into the new-issue title and body from
``core.version.VERSION`` — never typed by hand, never hardcoded.
Nothing here opens a browser: the caller does (QDesktopServices),
so this module stays stdlib-only and Qt-free.
"""

from __future__ import annotations

from urllib.parse import quote

#: Where support happens today. The Issues page is the destination
#: the project's own docs already point at (see
#: installer/MAC_RELEASE_NOTES.md) — the in-app Help entry links
#: there until the Phase 5 download page provides its own.
SUPPORT_URL = "https://github.com/Ththeaayur/VYUK/issues"


def support_url(version: str | None = None) -> str:
    """The "get help" link with the app version prefilled: a new
    issue whose title and body already carry the version, so the
    user never has to find it. ``version`` defaults to the real
    app version (``core.version.VERSION``) — callers pass one
    only to test. Never raises on a bad version: an unusable
    version still links to the support page, without a prefill."""
    try:
        from .version import VERSION
    except Exception:  # noqa: BLE001 — unknown version, no prefill
        VERSION = "unknown"  # type: ignore[assignment]
    ver = str(version if version is not None else VERSION).strip()
    if not ver or ver == "unknown":
        return SUPPORT_URL
    title = quote(f"VYUK {ver} — help")
    body = quote(f"VYUK version: {ver}\n\nWhat happened:\n")
    return f"{SUPPORT_URL}/new?title={title}&body={body}"


def support_page_url() -> str:
    """The support page itself, without a prefill — the fallback
    when there is no version to carry."""
    return SUPPORT_URL
