"""The Google publishing state this build ships in, and the
Testing sign-in expiry notice that hangs off it.

One source of truth, readable from core and (through
core/gui_facade) from the GUI: the constant below flips to
"published" in the release that follows Google verification,
and every surface that gates copy on the state reads it from
here — onboarding's sign-in gate, and the expiry sentences in
core/google_services_token and core/gemini_oauth. The
environment override exists so the published and closed pages
can be rehearsed before that release; an unknown value reads
as the shipped state, never as a guess.

While the state is "testing", Google expires the sign-in
about every 7 days. The sentence saying so is appended at the
expiry sites so the weekly re-sign-in reads as expected, not
as a fault. The first-expiry marker is a small persisted file
written at sign-in: the first unrecoverable expiry after a
sign-in carries the sentence, later ones in the same sign-in
cycle do not repeat it at the token site. The marker holds no
token material, only timestamps and a shown flag.
"""

from __future__ import annotations

import datetime
import json
import os
from pathlib import Path

GOOGLE_RELEASE_STATE = "testing"
GOOGLE_RELEASE_STATES = ("testing", "published", "closed")

TESTING_EXPIRY_SENTENCE = (
    "While VYUK is in Google Testing, sign-in expires about "
    "every 7 days, so signing in again is expected.")

_MARKER_FILENAME = "google_testing_expiry_notice.json"


def google_release_state() -> str:
    """The release state in force: the environment override
    when it names a known state, else the shipped constant."""
    override = str(os.environ.get(
        "VYUK_GOOGLE_RELEASE_STATE") or "").strip().lower()
    if override in GOOGLE_RELEASE_STATES:
        return override
    return GOOGLE_RELEASE_STATE


def is_testing(state=None) -> bool:
    """True while VYUK ships in Google's Testing stage."""
    if state is None:
        state = google_release_state()
    return str(state).strip().lower() == "testing"


def testing_expiry_sentence(state=None) -> str:
    """The expiry sentence while Testing, else "". ASCII only:
    two of its sites are brain-facing."""
    return TESTING_EXPIRY_SENTENCE if is_testing(state) else ""


def _marker_path() -> Path:
    from .profiles import effective_data_dir

    return Path(effective_data_dir()) / _MARKER_FILENAME


def _read_marker() -> dict:
    try:
        data = json.loads(_marker_path().read_text(
            encoding="utf-8"))
    except Exception:  # noqa: BLE001 — no marker is a normal state
        return {}
    return data if isinstance(data, dict) else {}


def _write_marker(marker: dict) -> None:
    try:
        path = _marker_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(marker), encoding="utf-8")
    except Exception:  # noqa: BLE001 — the notice never breaks auth
        pass


def note_signin() -> None:
    """Record a fresh sign-in: the next unrecoverable expiry
    is a first expiry again and carries the sentence."""
    _write_marker({
        "signed_in_at": datetime.datetime.now(
            datetime.timezone.utc).isoformat(),
        "expiry_notice_shown": False,
    })


def first_expiry_sentence(state=None) -> str:
    """The Testing sentence at the first unrecoverable expiry
    after a sign-in, consumed once; "" when not Testing, or
    when this sign-in cycle already showed it. A missing
    marker (an install that signed in before the marker
    existed) still counts as a first expiry: the sentence is
    owed once, then the marker records that it was shown."""
    if not is_testing(state):
        return ""
    marker = _read_marker()
    if marker.get("expiry_notice_shown"):
        return ""
    marker["expiry_notice_shown"] = True
    marker["expiry_notice_shown_at"] = datetime.datetime.now(
        datetime.timezone.utc).isoformat()
    _write_marker(marker)
    return TESTING_EXPIRY_SENTENCE
