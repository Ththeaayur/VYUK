"""WhatsApp + Telegram send via the official Click to Chat links
(wa.me / t.me), with the owner sending by voice (SOCIAL — Phase
1, approved design; Telegram since Wave 4a, W-51, D-51) — and,
since Phase 14 (14b), with VYUK sending by its own Enter press
when the owner chooses (the 2026-12-05 owner reversal removes
the D-06 block below: the fallback the docstring already
named — wa.me + Enter, VYUK presses Enter — is now the primary
path, and the Voice Access path is kept as the fallback).

VYUK prepares everything — resolves the recipient from contact
cards (never guesses), drafts the exact text, shows the exact
text and the exact recipient for approval — then opens the
platform's own official link to the right chat, verifies the
conversation really is the right person's (and the pre-filled
text really is the approved text), and sends it: the `send`
action re-runs the guard and presses Enter through the desktop
input ladder (SendInput, the same ladder that clicks anything
else), then `verify` reads the thread back. The owner may still
send by voice instead — he says "press Enter" and Windows Voice
Access (the OS's own accessibility layer) presses Enter; the
owner chooses per send, and the choice is recorded (send_mode
"vyuk" / "voice" / "tap").

Narrow re-ruling D-06 (approved 2026-11-13 ~01:34 IST), cited in
full: "SO-3.1 still blocks automated WhatsApp sending. The wa.me
Click to Chat route — VYUK prepares, the owner sends, VYUK types
nothing — is outside the block's scope, because nothing is
automated." The Voice Access refinement (accepted 2026-11-13
~01:52 IST) sits inside it: the send is the owner's action via
the OS accessibility layer, so nothing is automated by VYUK.
Fallback order if the Voice Access field check fails: wa.me +
Enter (VYUK presses Enter — smallest automation, same ToS letter
as the desktop driver), then one-tap wa.me (the floor) — the
owner's call at that point. Phase 14 (14b) promotes that
fallback to the primary path by owner order (2026-12-05): the
`send` action IS VYUK pressing Enter after the guard passes,
and Voice Access stays as the fallback for when VYUK's own press
fails or the owner prefers to send by voice.

Actions (one tool, two platforms — WhatsApp first, Telegram
since Wave 4a (W-51, D-51): the same chain over the official
t.me link; Messenger and Instagram stay deferred by owner
decision):
  prepare — resolve the recipient + draft the exact text. Returns
    the draft (draft_id, recipient, number, link) for the confirm
    gate. A missing number or an ambiguous name refuses, plainly.
  open — re-validates the draft (the text must hash-match the
    approved draft), opens the chat link, and runs the guard: the
    conversation header and the pre-filled text are read back and
    compared to the resolved recipient and the approved text. Both
    match -> "Ready — say 'press Enter' to send". Either fails ->
    `failed`, "don't send", nothing typed anywhere, and NO fallback
    to typing.
  send — Phase 14 (14b): the VYUK press. Re-runs the guard on the
    open conversation (header + pre-filled text must still match
    the approved draft), refuses a second send to the same
    recipient within a minute without a fresh confirm (the draft
    must have been prepared after the earlier send's receipt),
    records a `send_attempted` receipt, then presses Enter through
    the desktop input ladder. The state becomes "sent" — a
    re-press of the same draft is refused; only `verify` can
    close it.
  verify — reads the thread back after the send. `done` only when
    the message is seen in the thread AND the send was confirmed
    (the owner said "press Enter" while a send was pending, VYUK
    pressed Enter itself, or the owner tapped send on the
    one-tap path). Anything less is `unverified` with the
    reason, never "sent" on a guess.
  read — Wave 4a (W-50): opens a named person's thread (bare
    chat link, no text) and returns the recent incoming messages
    as read, newest at the end. Reading is not sending: no draft
    state, no receipt, no confirm of its own.
  status / events — reads: the pending send (if any), the Voice
    Access state, and recent receipts.

Receipts only (F-07): the ledger (the shared hash chain, via
record_family.append_event) stores who, when, the platform, and
the outcome — NEVER the message text. The draft text exists only
in the confirm dialog, transiently in the link URL, and
transiently within one call; the pending-draft state file holds
only a SHA-256 of the text (so open/verify can prove the text
matches the approved draft without storing it). The funnel's
own audit log hashes any argument named "text"
(audit.redact_args), so the
parameter is deliberately named `text`.

Voice Access coordination: the tool reports whether Voice Access
is on (registry state, Windows only — see _voice_access_status)
and guides the owner when it is not. While a send is pending,
VYUK must ignore "press Enter" — both VYUK and Voice Access
listen, and the phrase belongs to Voice Access. The voice loop
calls should_ignore_utterance() before dispatching a turn; when
it answers True, note_press_enter_heard() records the owner's
send confirmation and the turn is consumed, not treated as a
VYUK command.

Own code, stdlib only. No new dependency, no new provider, no
paid call, no FatihMakes code (CC BY-NC 4.0, non-commercial —
cannot be adopted); the only thing taken from Fatih is the idea
of honest outcomes (done / unverified / failed) and the guard
idea, which are ideas, not code.

Field check owed (cannot be done from the lab): on his Windows
machine, with real WhatsApp - a real message to a real person
sent by VYUK's own press, the guard proven on the right
conversation, a deliberate wrong-conversation test refused (the
intended name visible only in the chat list must refuse), the
header geometry proven at his window sizes and display scaling,
and the Voice Access step proven (the owner says "press Enter"
and the message sends). Phase 14 (14b) pays that debt with the
real-send proof; the open-tab question (D-A48) is probed there
too - whether wa.me reuses the logged-in WhatsApp Web session
or opens a second one. Until that check, session reuse is
untested: if wa.me opens a fresh logged-out session, the header
cannot verify and the send refuses rather than guessing.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import threading
import time
import urllib.parse
import webbrowser
from pathlib import Path

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_PLATFORM = "whatsapp"
# Wave 4a (W-51, D-51): Telegram next — Messenger and Instagram
# stay deferred by owner decision. Every platform below is a
# real, built platform; the tool refuses anything else by name.
_PLATFORMS = ("whatsapp", "telegram")
# Wave 4a (W-50): "read" lists recent incoming messages from a
# named person's thread, read aloud — reading is not sending,
# so the read action carries no confirm of its own (the funnel's
# whole-tool confirm still covers the call, like status/events).
_ACTIONS = ("prepare", "open", "send", "verify", "status", "events",
            "read")

_MAX_TEXT_CHARS = 4000
_MAX_NAME_CHARS = 200
_DRAFT_TTL_SECONDS = 30 * 60  # a prepared draft expires after 30 minutes
# Phase 14 (14b, D-A47): a second send to the same recipient
# within this window needs a draft prepared after the earlier
# send's receipt (a fresh confirm) — the confirm is per message,
# never per session.
_THROTTLE_SECONDS = 60

_STATE_FILE_NAME = "social_send_state.json"
_RECEIPT_KIND = "social_send_receipt"
_RECEIPT_LIMIT = 20

# "press Enter" and its near-variants — the phrases that belong to
# Windows Voice Access while a send is pending, not to VYUK.
_PRESS_ENTER_PHRASES = (
    "press enter",
    "press the enter key",
    "enter",
    "press return",
    "press the return key",
)

# Voice Access state, from the registry (Windows only). The
# AccessibilityTemp signal is forum-sourced (ProcMon diagnosis,
# ElevenForum, Feb 2026 — the key SystemSettings.exe reads when
# toggling Voice Access), NOT Microsoft-documented — so an absent
# or unreadable value answers "unknown", never a guessed on/off.
_VA_TEMP_KEY = (
    r"Software\Microsoft\Windows NT\CurrentVersion\AccessibilityTemp"
)
_VA_TEMP_VALUE = "voiceaccess"
_VA_ON = 3
_VA_OFF = 1
_VA_CONFIG_KEY = (
    r"Software\Microsoft\Windows NT\CurrentVersion\Accessibility"
)
_VA_CONFIG_VALUE = "Configuration"

# Seams (module-level overridables, following the tree's seam
# discipline — cf. connector_sync.sync_state_path). Tests replace
# these; production code never touches them.
screen_reader = None
registry_reader = None     # callable(key, value) -> int | str | None
url_opener = None          # callable(url) -> bool
# Phase 14 (14b): the Enter press seam. callable() -> str, the
# press_hotkey result string ("Pressed hotkey: ..." on success).
# Tests replace it; production uses _default_presser (the desktop
# input ladder, lazily imported so this module stays stdlib-only
# at import time).
key_presser = None         # callable() -> str
_STATE_LOCK = threading.RLock()


def _default_presser() -> str:
    """Press Enter through the desktop input ladder (the
    click-anywhere / SendInput ladder, 10d). Never raises: an
    unavailable ladder answers with its refusal string, and the
    caller treats anything not starting with "Pressed hotkey:"
    as a failed press."""
    try:
        from .desktop.control_input import press_hotkey
        return press_hotkey("enter")
    except Exception as exc:  # noqa: BLE001 — no ladder, no press
        return ("Hotkey control unavailable: %s" % exc)


def _data_dir() -> Path:
    from .config import DATA_DIR

    return Path(DATA_DIR)


def state_path() -> Path:
    """The pending-draft state file. Overridable in tests by
    assigning social_send.state_path = lambda: <tmp path>."""
    return _data_dir() / _STATE_FILE_NAME


# ---------------------------------------------------------------------------
# Pure helpers — phone numbers, links, hashes, the guard
# ---------------------------------------------------------------------------

def normalize_number(raw) -> str | None:
    """Digits-only international number (no '+'), or None when the
    input is not a phone number: 7-15 digits after stripping
    spaces, dashes, parentheses and dots. A leading '+' or '00'
    international prefix is allowed and dropped (wa.me takes
    digits only)."""
    from .skills_admin_helpers import phone_digits

    return phone_digits(raw)


def looks_like_number(raw) -> bool:
    """True when the recipient was given as a phone number rather
    than a name: an optional '+' followed by digits, spaces,
    dashes, parentheses or dots — and nothing else."""
    if raw is None:
        return False
    text = str(raw).strip()
    if not text:
        return False
    if text.startswith("+"):
        text = text[1:]
    return bool(re.fullmatch(r"[\d\s\-().]+", text)) and any(
        ch.isdigit() for ch in text)


def build_wa_link(number_digits: str, text: str) -> str:
    """The official Click to Chat link. The text is URL-encoded;
    the link pre-fills the message and never sends it."""
    return ("https://wa.me/%s?text=%s"
            % (number_digits, urllib.parse.quote(str(text), safe="")))


def build_tg_link(number_digits: str, text: str) -> str:
    """The Telegram equivalent (Wave 4a, W-51, D-51): the
    official t.me link for a phone number, with the text
    pre-filled — the same shape as wa.me, against Telegram Web
    (web.telegram.org) instead of WhatsApp Web. The link
    pre-fills the message and never sends it; the guard still
    proves the conversation and the pre-filled text before
    anything is pressed, and the field check on real Windows
    proves the pre-fill lands (a missing pre-fill is a
    box_mismatch refusal, never a silent send of nothing)."""
    return ("https://t.me/+%s?text=%s"
            % (number_digits, urllib.parse.quote(str(text), safe="")))


def build_send_link(number_digits: str, text: str,
                    platform: str) -> str:
    """The pre-filled chat link for the platform: wa.me for
    WhatsApp, t.me for Telegram."""
    if str(platform or "").strip().lower() == "telegram":
        return build_tg_link(number_digits, text)
    return build_wa_link(number_digits, text)


def build_chat_link(number_digits: str, platform: str) -> str:
    """The bare chat link for the platform — no text parameter,
    so opening it navigates to the thread and pre-fills nothing
    (Wave 4a, W-50: the read action opens the thread to read it,
    never to send)."""
    if str(platform or "").strip().lower() == "telegram":
        return "https://t.me/+%s" % number_digits
    return "https://wa.me/%s" % number_digits


def text_sha(text: str) -> str:
    """SHA-256 of the exact text — the pending draft stores this,
    never the text, so open/verify can prove the text matches the
    approved draft without storing it (the same shape the funnel's
    audit redaction uses for `text` arguments)."""
    return hashlib.sha256(str(text).encode("utf-8")).hexdigest()


def _norm(text) -> str:
    """Casefolded, whitespace-collapsed text for comparisons."""
    import unicodedata
    folded = unicodedata.normalize("NFC", str(text or ""))
    return " ".join(folded.split()).casefold()


def _clean_echo(value, cap=200) -> str:
    cleaned = "".join(
        ch for ch in " ".join(str(value or "").split())
        if ord(ch) >= 32 and ord(ch) != 127
        and not 0x202A <= ord(ch) <= 0x202E
        and not 0x2066 <= ord(ch) <= 0x2069
        and not 0xD800 <= ord(ch) <= 0xDFFF
        and ord(ch) not in (0x200B, 0xFEFF))
    if len(cleaned) > cap:
        cleaned = cleaned[:cap] + "..."
    return cleaned


def is_press_enter_phrase(text) -> bool:
    """True when the utterance is a press-Enter phrase — the words
    that belong to Windows Voice Access while a send is pending."""
    if not isinstance(text, str):
        return False
    visible = "".join(
        ch for ch in text
        if ord(ch) not in (0x200B, 0x200C, 0x200D, 0xFEFF)
        and not 0x202A <= ord(ch) <= 0x202E
        and not 0x2066 <= ord(ch) <= 0x2069)
    cleaned = _norm(visible).strip(" .!?")
    for prefix in ("please ", "ok ", "okay "):
        if cleaned.startswith(prefix):
            cleaned = cleaned[len(prefix):].strip(" .!?")
    if cleaned.endswith(" now"):
        cleaned = cleaned[:-len(" now")].strip(" .!?")
    if cleaned.endswith(" please"):
        cleaned = cleaned[:-len(" please")].strip(" .!?")
    return cleaned in _PRESS_ENTER_PHRASES


def _header_matches(header_text, recipient_name, number_digits,
                    exclude_text="") -> bool:
    """Does the OPEN conversation header text show the recipient?

    ``header_text`` is only the header region of the open
    conversation pane (see ``extract_header_text``), never the
    whole screen: a name in the chat list, in another window, or
    in the browser address bar is not evidence about which
    conversation is open. The name must match as whole words (a
    bare substring would let "Al" match "Alice"), or the resolved
    number must appear (spaced, dashed or parenthesised; WhatsApp
    shows the bare number when it is not in contacts).
    ``exclude_text`` is removed first so the message itself
    mentioning the recipient ("hello Mum") cannot satisfy the
    header check. Empty header text is False, never a pass.
    """
    if header_text is None or not str(header_text).strip():
        return False
    first_line = next(
        (line for line in str(header_text).splitlines()
         if line.strip()), "")
    corpus = _norm(first_line)
    header_corpus = (corpus.replace(_norm(exclude_text), "")
                     if str(exclude_text or "").strip() else corpus)
    name_ok = False
    if recipient_name:
        name_norm = _norm(recipient_name)
        if header_corpus == name_norm:
            name_ok = True
        elif header_corpus.startswith(name_norm + " "):
            remainder = header_corpus[len(name_norm) + 1:].strip()
            exact_status = (
                "online", "en l\u00ednea", "en ligne", "typing",
                "typing...", "view contact", "click here",
                "tap here", "click here for contact info",
                "tap here for contact info", "last seen",
                "last seen recently", "was online recently")
            name_ok = remainder in exact_status or bool(
                re.fullmatch(
                    r"last seen(?: (?:today|yesterday|recently|at|on|"
                    r"within|a|long|time|ago|week|month|"
                    r"\d{1,2}(?::\d{2})?\s*(?:am|pm)?|"
                    r"[\d/.,-]+))*",
                    remainder))
    number_ok = False
    if number_digits:
        spaced = r"\D?".join(re.escape(d) for d in number_digits)
        number_ok = re.search(
            r"(?<!\d)(?<!\d[\s\-().])" + spaced
            + r"(?!\d)(?![\s\-().]\d)",
            header_corpus) is not None
    return bool(name_ok or number_ok)


_PANE_LEFT_FRACTION = 0.30
_CHROME_MIN_PX = 64
_CHROME_FRACTION = 0.085
_HEADER_BAND_FRACTION = 0.28
_CHROME_LINE_MARKERS = ("wa.me", "web.whatsapp", "t.me/",
                        "web.telegram", "whatsapp.com")


def _word_box(word):
    if not isinstance(word, dict):
        return None
    text = str(word.get("text") or word.get("word") or "").strip()
    if not text:
        return None
    try:
        left = float(word["left"])
        top = float(word["top"])
        right = float(word["right"])
        bottom = float(word["bottom"])
    except (KeyError, TypeError, ValueError):
        return None
    import math
    if not all(math.isfinite(v) for v in (left, top, right, bottom)):
        return None
    if right <= left or bottom <= top:
        return None
    return {"text": text, "left": left, "top": top,
            "right": right, "bottom": bottom}


def _word_lines(boxes):
    lines = []
    for box in sorted(boxes, key=lambda b: (b["top"], b["left"])):
        height = box["bottom"] - box["top"]
        placed = False
        for line in lines:
            tolerance = max(6.0, 0.6 * max(height, line["height"]))
            if abs(box["top"] - line["top"]) <= tolerance:
                line["boxes"].append(box)
                line["height"] = max(line["height"], height)
                placed = True
                break
        if not placed:
            lines.append({"top": box["top"], "height": height,
                          "boxes": [box]})
    for line in lines:
        line["boxes"].sort(key=lambda b: b["left"])
        line["text"] = " ".join(b["text"] for b in line["boxes"])
    lines.sort(key=lambda line: line["top"])
    return lines


def _pane_boxes(words, rect):
    if not rect:
        return None, None, None
    try:
        win_left, win_top, win_right, win_bottom = (
            float(v) for v in rect)
    except (TypeError, ValueError):
        return None, None, None
    width = win_right - win_left
    height = win_bottom - win_top
    if width <= 0 or height <= 0:
        return None, None, None
    import math
    if not all(math.isfinite(v) for v in
               (win_left, win_top, win_right, win_bottom)):
        return None, None, None
    word_list = list(words or [])[:5000] \
        if isinstance(words, (list, tuple)) else []
    boxes = [b for b in (_word_box(w) for w in word_list)
             if b is not None]
    pane_left = win_left + _PANE_LEFT_FRACTION * width
    chrome_bottom = win_top + max(_CHROME_MIN_PX,
                                  _CHROME_FRACTION * height)
    pane = [b for b in boxes
            if (b["left"] + b["right"]) / 2.0 >= pane_left
            and b["top"] >= chrome_bottom
            and b["left"] < win_right
            and b["top"] < win_bottom]
    return pane, win_top, height


def extract_header_text(words, rect):
    """The open conversation header text, from OCR word boxes and
    the foreground window rect, or None when it cannot be
    isolated. WhatsApp Web and Telegram Web put the chat list in
    a left pane and the open conversation in the right pane with
    its header at the top of that pane, below the browser chrome.
    Only the topmost lines of the right pane count, so the chat
    list, the address bar (whose wa.me URL carries the intended
    number even when another chat is open) and messages further
    down the thread cannot satisfy the guard. The geometry is
    proportional and fail-closed: a layout it cannot read yields
    None and the send refuses; the exact fractions still need
    proving on the owner's real browser and window sizes.
    """
    pane, win_top, height = _pane_boxes(words, rect)
    if not pane:
        return None
    band_bottom = win_top + _HEADER_BAND_FRACTION * height
    lines = [line for line in _word_lines(pane)
             if line["top"] <= band_bottom
             and not any(marker in _norm(line["text"])
                         for marker in _CHROME_LINE_MARKERS)]
    if not lines:
        return None
    first = lines[0]
    limit = first["top"] + max(36.0, 2.4 * first["height"])
    header_lines = [line["text"] for line in lines
                    if line["top"] <= limit]
    joined = "\n".join(header_lines).strip()
    return joined or None


def extract_pane_text(words, rect):
    """All readable text in the open conversation pane (right
    pane, below the browser chrome), in reading order, or None
    when the pane cannot be isolated. The pre-filled message and
    the thread read-back are checked here, not on the whole
    screen, so a chat-list preview cannot satisfy them."""
    pane, _win_top, _height = _pane_boxes(words, rect)
    if not pane:
        return None
    joined = " ".join(line["text"] for line in _word_lines(pane))
    return joined.strip() or None


def extract_box_text(words, rect):
    pane, win_top, height = _pane_boxes(words, rect)
    if not pane:
        return None
    band_top = win_top + 0.82 * height
    lines = [line["text"] for line in _word_lines(pane)
             if line["top"] >= band_top]
    return " ".join(lines).strip()


def _normalise_probe(probe):
    if probe is None:
        return None
    if isinstance(probe, dict):
        text = probe.get("text")
        if text is None or not str(text).strip():
            return None
        def _field(key):
            value = probe.get(key)
            return value if isinstance(value, str) else None
        if not isinstance(text, str):
            return None
        return {"text": text,
                "header_text": _field("header_text"),
                "pane_text": _field("pane_text"),
                "box_text": _field("box_text")}
    if not str(probe).strip():
        return None
    return {"text": str(probe), "header_text": None,
            "pane_text": None, "box_text": None}



_GROUP_MEMBER_WORDS = (
    "members?|participants?|subscribers?|admins?|administrators?|"
    "participantes|teilnehmer|mitglieder|partecipanti|membri|"
    "deelnemers|leden|abonn\u00e9s|abonnenten|suscriptores|"
    "miembros|iscritti|assinantes|administradores|"
    "administratoren|amministratori|beheerders|"
    "\u092a\u094d\u0930\u0924\u093f\u092d\u093e\u0917\u0940|"
    "\u0938\u0926\u0938\u094d\u092f")
_GROUP_MEMBER_COUNT = re.compile(
    r"\b\d[\d.,]*\s*[km]?\s+(?:" + _GROUP_MEMBER_WORDS + r")\b")
_DM_STATUS_MARKERS = (
    "online", "en l\u00ednea", "en ligne", "last seen",
    "\u00faltima vez", "\u00falt. vez", "derni\u00e8re connexion",
    "typing", "escribiendo", "\u00e9crit", "click here",
    "tap here", "view contact", "encryption", "recording audio")


def _header_is_group(header_text, recipient_name=None) -> bool:
    """True when the header shape is a group conversation: a
    participant list under (or as) the title, or a member count.
    A direct chat header carries a status line instead."""
    lines = [line.strip() for line in
             str(header_text or "").splitlines() if line.strip()]
    if not lines:
        return False
    if _norm(lines[0]) != _norm(recipient_name or ""):
        if lines[0].count(",") >= 1:
            return True
        if re.search(r"\s(?:&|\+|/)\s", lines[0]):
            return True
    subtitle_lines = list(lines[1:])
    name_norm = _norm(recipient_name or "")
    title_norm = _norm(lines[0])
    if name_norm and title_norm.startswith(name_norm + " "):
        subtitle_lines.insert(0, title_norm[len(name_norm) + 1:])
    for line in subtitle_lines:
        lowered = _norm(line)
        if _GROUP_MEMBER_COUNT.search(lowered):
            return True
        if re.search(
                r"\b(?:" + _GROUP_MEMBER_WORDS + r")"
                r"\s*[:\-]\s*\d", lowered):
            return True
        if re.fullmatch(
                r"\d[\d.,]*\s*(?:online|people|en l\u00ednea|"
                r"en ligne)", lowered):
            return True
        if re.fullmatch(
                r"(?:online|en l\u00ednea|en ligne)\s*[:\-]\s*\d+",
                lowered):
            return True
        if re.search(
                r"\b(?:group info|broadcast|community|announcement"
                r"|channel|created by|created group|created this"
                r" group|info del grupo|informaci\u00f3n del grupo"
                r"|gruppeninfo|infos du groupe"
                r"|informa\u00e7\u00f5es do grupo|info gruppo"
                r"|groepsinfo)\b", lowered):
            return True
        if re.search(r"\b(?:is|are) typing\b", lowered):
            return True
        if any(lowered.startswith(marker)
               for marker in _DM_STATUS_MARKERS):
            continue
        if lowered in ("business account", "was online recently",
                       "last seen recently", "bot"):
            continue
        if re.fullmatch(r"@[\w.]{2,}", lowered):
            continue
        if re.fullmatch(r"\+?[\d\s\-().]+", lowered):
            continue
        tokens = [t.strip() for t in line.split(",") if t.strip()]
        if len(tokens) >= 2:
            return True
        words = lowered.split()
        if len(words) == 1 and words[0] in (
                "admin", "admins", "owner", "you", "moderator",
                "moderators"):
            return True
        if (len(words) >= 2
                and not any(ch.isdigit() for ch in lowered)
                and all(word.replace("'", "").replace("-", "")
                        .isalpha() for word in words)):
            return True
        name_words = re.findall(r"[^\W\d_]+", lowered,
                                flags=re.UNICODE)
        if (len(words) >= 2 and name_words
                and (any(ch.isdigit() for ch in lowered)
                     or "(" in lowered or "~" in lowered)):
            return True
        if (re.search(r"\band\b", lowered)
                and len(words) <= 5
                and not any(ch.isdigit() for ch in lowered)):
            return True
    return False


def _header_title_conflicts(header_text, recipient_name) -> bool:
    lines = [line.strip() for line in
             str(header_text or "").splitlines() if line.strip()]
    if not lines or not recipient_name:
        return False
    title = _norm(lines[0])
    name = _norm(recipient_name)
    if not name or title == name:
        return False
    return (title.startswith(name + " and ")
            or title.endswith(" and " + name)
            or title.startswith(name + "'s ")
            or title.startswith(name + "\u2019s "))


def _header_proves(header_text, recipient_name, number_digits,
                   exclude_text="") -> bool:
    if _header_is_group(header_text, recipient_name):
        return False
    if _header_title_conflicts(header_text, recipient_name):
        return False
    if _header_number_conflicts(header_text, number_digits):
        return False
    return _header_matches(header_text, recipient_name,
                           number_digits, exclude_text=exclude_text)


def _header_number_conflicts(header_text, number_digits) -> bool:
    """True when the header shows a full phone number that is not
    the resolved recipient number."""
    if not number_digits:
        return False
    resolved = re.sub(r"\D", "", str(number_digits))
    for match in re.finditer(r"\+?\d[\d\s\-().]{8,}\d",
                             str(header_text or "")):
        digits = re.sub(r"\D", "", match.group(0))
        if len(digits) < 10:
            continue
        if digits.startswith("00"):
            digits = digits[2:]
        if digits == resolved:
            continue
        if (len(digits) == 11 and digits.startswith("0")
                and digits[1:] == resolved[-10:]):
            continue
        if len(digits) > 10 and len(resolved) > 10:
            return True
        if digits[-10:] != resolved[-10:]:
            return True
    return False


def guard_check(probe, recipient_name, number_digits, text):
    """The conversation guard (pure): does the screen probe prove
    the OPEN conversation is the right person's AND the
    pre-filled text is the approved text?

    ``probe`` is {"text", "header_text", "pane_text"} from
    ``read_screen_probe``. A plain string (whole-screen text with
    no header isolation) can never pass: the name appearing
    somewhere on screen, including the chat-list row, does not
    prove which conversation Enter would send to. Returns
    (ok, reason) with reason one of could_not_read_screen,
    header_unverifiable, header_mismatch, box_mismatch, match.
    """
    normalised = _normalise_probe(probe)
    if normalised is None:
        return False, "could_not_read_screen"
    header_text = normalised.get("header_text")
    if header_text is None or not str(header_text).strip():
        return False, "header_unverifiable"
    if _header_is_group(header_text, recipient_name):
        return False, "group_conversation"
    if _header_title_conflicts(header_text, recipient_name):
        return False, "group_conversation"
    if _header_number_conflicts(header_text, number_digits):
        return False, "header_mismatch"
    if not _header_matches(header_text, recipient_name,
                           number_digits, exclude_text=text):
        return False, "header_mismatch"
    box_corpus = normalised.get("box_text")
    if box_corpus is None:
        box_corpus = normalised.get("pane_text") or normalised["text"]
        if _norm(text) not in _norm(box_corpus):
            return False, "box_mismatch"
        return True, "match"
    box_norm = _norm(box_corpus)
    text_norm = _norm(text)
    if text_norm not in box_norm:
        return False, "box_mismatch"
    remainder = box_norm.replace(text_norm, " ", 1)
    chrome = {"type", "a", "message", "write", "msg"}
    extra = [token.strip(".,:;!?")
             for token in remainder.split()]
    if any(token and token not in chrome for token in extra):
        return False, "box_mismatch"
    return True, "match"


def thread_contains(probe, text) -> bool:
    """True when the approved text appears in the open
    conversation pane read-back (normalised). A structured probe
    is checked in its pane text; a plain string keeps the old
    whole-text behaviour for this helper only (verify adds the
    header requirement on top). Empty read-back is False."""
    normalised = _normalise_probe(probe)
    if normalised is None:
        return False
    corpus = normalised.get("pane_text") or normalised["text"]
    corpus_norm = _norm(corpus)
    box_norm = _norm(normalised.get("box_text") or "")
    text_norm = _norm(text)
    if box_norm and text_norm in box_norm:
        at = corpus_norm.rfind(box_norm)
        if at >= 0:
            corpus_norm = (corpus_norm[:at]
                           + corpus_norm[at + len(box_norm):])
        elif text_norm in corpus_norm:
            corpus_norm = corpus_norm.replace(text_norm, " ", 1)
    if not text_norm:
        return False
    start = 0
    while True:
        at = corpus_norm.find(text_norm, start)
        if at < 0:
            return False
        before = corpus_norm[at - 1] if at else ""
        end = at + len(text_norm)
        after = corpus_norm[end] if end < len(corpus_norm) else ""
        if not before.isalnum() and not after.isalnum():
            return True
        start = at + 1


# ---------------------------------------------------------------------------
# Pending-draft state (A1-store: atomic tmp+replace, re-read verified)
# ---------------------------------------------------------------------------

def _load_state() -> dict:
    """The pending draft, or {} when there is none / the file is
    missing or corrupt (a corrupt file reads as empty — the draft
    is re-prepared, never trusted on a guess)."""
    try:
        path = Path(state_path())
        if path.is_symlink() or not path.is_file():
            return {}
        if path.stat().st_size > 65536:
            return {}
        raw = path.read_text(encoding="utf-8")
    except Exception:  # noqa: BLE001 — missing/corrupt reads as empty
        return {}
    def _no_dupes(pairs):
        out = {}
        for key, value in pairs:
            if key in out:
                raise ValueError("duplicate key")
            out[key] = value
        return out
    try:
        data = json.loads(raw, object_pairs_hook=_no_dupes)
    except Exception:  # noqa: BLE001 — corrupt JSON reads as empty
        return {}
    if not isinstance(data, dict):
        return {}
    return data


def _save_state(state: dict) -> tuple[bool, str]:
    """Atomic save + re-read verify. Returns (ok, error). The file
    holds NO message text — only the draft_id, recipient, number,
    text hash, mode and flags."""
    try:
        path = Path(state_path())
        path.parent.mkdir(parents=True, exist_ok=True)
        import tempfile
        fd, tmp_name = tempfile.mkstemp(
            dir=str(path.parent), prefix=path.name + ".",
            suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(json.dumps(state, sort_keys=True))
            os.replace(tmp_name, path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
        back = json.loads(path.read_text(encoding="utf-8"))
        if back != state:
            return False, "state re-read mismatch"
        return True, ""
    except Exception as exc:  # noqa: BLE001 — a failed save is reported
        return False, str(exc)


def _clear_state() -> None:
    try:
        Path(state_path()).unlink(missing_ok=True)
    except Exception:  # noqa: BLE001 — clearing is best-effort
        pass


def _draft_expired(state: dict) -> bool:
    raw = state.get("created_ts")
    if isinstance(raw, bool):
        return True
    try:
        created = float(raw or 0)
    except (TypeError, ValueError, OverflowError):
        return True
    if created != created or created in (float("inf"),
                                          float("-inf")):
        return True
    now = time.time()
    if created > now + 300:
        return True
    return (now - created) > _DRAFT_TTL_SECONDS


def _has_forbidden_chars(text) -> bool:
    for ch in str(text or ""):
        code = ord(ch)
        if code < 32 or code == 127 or 0x202A <= code <= 0x202E \
                or 0x2066 <= code <= 0x2069 or code in (0x200B, 0xFEFF) \
                or 0xD800 <= code <= 0xDFFF:
            return True
    return False


def _state_shape_ok(state: dict) -> bool:
    if not isinstance(state.get("draft_id"), str):
        return False
    if not state["draft_id"].strip():
        return False
    if not isinstance(state.get("recipient"), str):
        return False
    if not state["recipient"].strip():
        return False
    if len(state["recipient"]) > _MAX_NAME_CHARS:
        return False
    if len(state["draft_id"]) > 128:
        return False
    if _has_forbidden_chars(state["recipient"]):
        return False
    if _has_forbidden_chars(state["draft_id"]):
        return False
    number = state.get("number")
    if not isinstance(number, str):
        return False
    if not re.fullmatch(r"\d{7,15}", number):
        return False
    platform = state.get("platform")
    if platform is not None and platform not in _PLATFORMS:
        return False
    sha = state.get("text_sha256")
    if not isinstance(sha, str):
        return False
    if not re.fullmatch(r"[0-9a-f]{64}", sha):
        return False
    mode = state.get("send_mode")
    if mode is not None and mode not in ("voice", "tap", "vyuk"):
        return False
    if state.get("state") not in ("prepared", "opened", "sent"):
        return False
    return True


# ---------------------------------------------------------------------------
# Contacts — the contact-card store is the contacts source
# ---------------------------------------------------------------------------

def _load_contact_cards():
    """[(person, detail)] from the contact-card store
    (core/skills_admin_schedules._load_contacts — the same store
    contact_card reads and writes). Raises on failure; the caller
    turns that into an honest refusal."""
    from .skills_admin_schedules import _load_contacts

    entries, _broken = _load_contacts()
    return [(str(e.get("person") or ""), str(e.get("detail") or ""))
            for e in entries]


def _phone_from_detail(detail: str) -> str | None:
    """The phone number in one contact detail, or None. The
    labelled forms ('phone:', 'mobile:', 'whatsapp:' ...,
    space before the colon tolerated) and a bare
    number-shaped detail count; anything else is not a phone
    number."""
    from .skills_admin_helpers import phone_from_detail

    return phone_from_detail(detail)


def resolve_recipient(recipient, contacts_loader=None):
    """Resolve the recipient to (display_name, number_digits).

    A number-shaped recipient is used directly (the name is the
    number itself). A name is matched case-insensitively and
    EXACTLY against contact-card persons: zero matches, several
    distinct persons, or several distinct numbers for one person
    all refuse — never guess, never pick the first, never fall
    back to a group. Returns (name, number) or (None, reason).
    """
    given = str(recipient or "").strip()
    if _has_forbidden_chars(given):
        return None, "that recipient contains characters that cannot be shown safely"
    if not given:
        return None, "a recipient is needed — a name or a phone number"
    if len(given) > _MAX_NAME_CHARS:
        return None, "that recipient is too long to use"
    if looks_like_number(given):
        number = normalize_number(given)
        if number is None:
            return None, ("that number does not look like a phone "
                          "number (7–15 digits, optional leading +)")
        return given, number
    try:
        cards = contacts_loader() if contacts_loader is not None \
            else _load_contact_cards()
    except Exception as exc:  # noqa: BLE001 — contacts unreadable
        return None, "could not read the contact cards: %s" % exc
    from .skills_admin_helpers import person_key, same_phone

    if not isinstance(cards, (list, tuple)):
        return None, "the contact cards could not be read"
    clean_cards = []
    for entry in cards:
        if not isinstance(entry, (list, tuple)) or len(entry) != 2:
            continue
        person, detail = entry
        if not isinstance(person, str) or not isinstance(detail, str):
            continue
        clean_cards.append((person, detail))
    cards = clean_cards
    persons: dict[str, str] = {}
    for person, _detail in cards:
        key = person_key(person)
        if key:
            persons.setdefault(key, person.strip())
    if person_key(given) not in persons:
        return None, ("no contact called '%s' — save their number "
                      "first with contact_card" % given)
    name = persons[person_key(given)]
    if _has_forbidden_chars(name):
        return None, "that contact name contains characters that cannot be shown safely"
    numbers = []
    for person, detail in cards:
        if person_key(person) != person_key(given):
            continue
        number = _phone_from_detail(detail)
        if number is None:
            continue
        for index, known in enumerate(numbers):
            if same_phone(number, known):
                if len(number) > len(known):
                    numbers[index] = number
                break
        else:
            numbers.append(number)
    if not numbers:
        return None, ("'%s' has no phone number on file — save one "
                      "first with contact_card ('phone: …')" % name)
    if len(numbers) > 1:
        return None, ("'%s' has more than one phone number on file "
                      "— say which one to use" % name)
    return name, numbers[0]


# ---------------------------------------------------------------------------
# Screen read-back (seam) — the guard's eyes
# ---------------------------------------------------------------------------

def _default_screen_probe():
    """The structured screen probe: whole-screen OCR text plus
    the isolated open-conversation header and pane text. The OCR
    word boxes carry true screen coordinates and the foreground
    window rect anchors the geometry, so the header comes from
    the top of the conversation pane only. When either the boxes
    or the rect are unavailable the header stays None and the
    guard refuses: whole-screen text alone cannot prove which
    conversation is open. Best-effort and never raising; None
    means no eyes here.
    """
    parts = []
    words = None
    rect = None
    try:
        from .desktop.uia_discover import desktop_snapshot
        snap = desktop_snapshot()
        if isinstance(snap, dict):
            for key in ("fg", "focus"):
                value = snap.get(key)
                if value:
                    parts.append(str(value))
    except Exception:
        pass
    try:
        from .desktop import vision_capture as _vc
        image = _vc._grab_image()
        meta = {"screen_width": getattr(image, "width", 0),
                "screen_height": getattr(image, "height", 0)}
        words = _vc._ocr_words_for_image(image, meta)
        if words:
            texts = []
            for word in words:
                if isinstance(word, dict):
                    text = word.get("text") or word.get("word") or ""
                else:
                    text = str(word or "")
                if text.strip():
                    texts.append(text.strip())
            if texts:
                parts.append(" ".join(texts))
        try:
            rect = _vc.foreground_window_rect()
        except Exception:
            rect = None
    except Exception:
        words = None
    joined = " ".join(part for part in parts if part.strip())
    if not joined:
        return None
    return {"text": joined,
            "header_text": extract_header_text(words, rect),
            "pane_text": extract_pane_text(words, rect),
            "box_text": extract_box_text(words, rect)}


def read_screen_probe(reader=None):
    """The screen probe, via the injected reader (tests) or the
    real acquisition (production). A reader may return a probe
    dict or a plain string; a plain string normalises to a probe
    with no header, which the guard refuses. Never raises; None
    means no eyes here."""
    fn = reader if reader is not None else screen_reader
    try:
        if fn is not None:
            return _normalise_probe(fn())
        return _default_screen_probe()
    except Exception:
        return None


def read_screen_text(reader=None) -> str | None:
    """The whole-screen text part of the probe, for callers that
    only need text. Never raises; None means no eyes here."""
    probe = read_screen_probe(reader=reader)
    return probe["text"] if probe else None


# ---------------------------------------------------------------------------
# Voice Access state (Windows only) + pending-send coordination
# ---------------------------------------------------------------------------

def _default_registry_read(key: str, value: str):
    """One registry value (Windows only): int/str, or None when
    the key/value is absent or unreadable. Returns the sentinel
    \"not-windows\" off Windows so the caller can say so honestly."""
    if os.name != "nt":
        return "not-windows"
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as handle:
            data, _kind = winreg.QueryValueEx(handle, value)
            return data
    except Exception:  # noqa: BLE001 — absent/unreadable is None
        return None


def voice_access_status(reader=None) -> dict:
    """Whether Windows Voice Access is on: {"state": "on" | "off" |
    "unknown", "reason": ..., "guidance": ...}.

    The on/off signal is HKCU\\...\\AccessibilityTemp\\voiceaccess
    (3 = ON, 1 = OFF) — forum-sourced via ProcMon, NOT
    Microsoft-documented, so anything else (absent key, another
    value, a non-Windows host) answers "unknown" with the reason,
    never a guessed on/off. The guidance always names the one-time
    setup: Settings → Accessibility → Speech → Voice Access —
    except on a non-Windows host, where there is no Voice Access
    to set up: the guidance there names VYUK's own Enter press
    (the send action presses Enter through the platform backend)
    instead of Windows setup steps.
    """
    guidance = ("Turn Voice Access on once: Settings → Accessibility "
                "→ Speech → Voice Access. It downloads an on-device "
                "speech model on first run; its commands are English "
                "— say \"press Enter\" in English.")
    mac_guidance = ("On this Mac, say 'send it' and VYUK will press "
                    "Enter for you instead — or tap send yourself.")
    read = reader if reader is not None else registry_reader
    try:
        value = read(_VA_TEMP_KEY, _VA_TEMP_VALUE) \
            if read is not None else _default_registry_read(
                _VA_TEMP_KEY, _VA_TEMP_VALUE)
    except Exception as exc:  # noqa: BLE001 — the check never raises
        return {"state": "unknown",
                "reason": "could not read the Voice Access state: %s"
                          % exc,
                "guidance": guidance}
    if value == "not-windows":
        return {"state": "unknown",
                "reason": "not Windows — Voice Access is a Windows "
                          "11 feature, so its state cannot be "
                          "checked here",
                "guidance": mac_guidance}
    if type(value) is int and value == _VA_ON:
        return {"state": "on",
                "reason": "Voice Access is on",
                "guidance": ""}
    if type(value) is int and value == _VA_OFF:
        return {"state": "off",
                "reason": "Voice Access is off",
                "guidance": guidance}
    return {"state": "unknown",
            "reason": ("no Voice Access state was found in the "
                       "registry — it may never have been turned on"),
            "guidance": guidance}


def is_send_pending(state: dict | None = None) -> bool:
    """True when a WhatsApp send is open and waiting for the
    owner's 'press Enter' — the state in which VYUK must ignore
    that phrase (it belongs to Voice Access)."""
    current = state if state is not None else _load_state()
    if not current or current.get("state") != "opened":
        return False
    return not _draft_expired(current)


def should_ignore_utterance(text, state: dict | None = None) -> bool:
    """True when this utterance is a press-Enter phrase AND a send
    is pending — the voice loop calls this before dispatching a
    turn, and when it answers True the turn is consumed (the
    phrase is recorded as the send confirmation) rather than
    treated as a VYUK command."""
    if not is_press_enter_phrase(text):
        return False
    return is_send_pending(state)


def note_press_enter_heard() -> bool:
    """Record that the owner said 'press Enter' while a send was
    pending — the send confirmation verify() needs. Returns True
    when a pending send was marked, False otherwise."""
    with _STATE_LOCK:
        state = _load_state()
        if not is_send_pending(state):
            return False
        if not _state_shape_ok(state):
            return False
        state["press_enter_heard"] = True
        state["press_enter_ts"] = time.time()
        ok, _err = _save_state(state)
        return ok


# ---------------------------------------------------------------------------
# Receipts — the shared hash chain, receipts only, never the text
# ---------------------------------------------------------------------------

def _record_receipt(recipient, number, outcome, reason, draft_id,
                    disclosure=None, platform=None):
    """Append one receipt: who, when, platform, the outcome.
    NEVER the message text. Returns (recorded, error).
    Phase 19 item 4 (D4): the receipt records whether the AI
    disclosure was included (``disclosure`` is "included",
    "missing", or None for receipts predating the rule)."""
    try:
        from . import record_family as _rf
        event_id = _rf.append_event(_RECEIPT_KIND, {
            "recipient": recipient,
            "number": number,
            "platform": platform or _PLATFORM,
            "outcome": outcome,
            "reason": reason,
            "draft_id": draft_id,
            "disclosure": disclosure,
            "ts": time.time(),
        })
        return bool(event_id), "" if event_id else "receipt not recorded"
    except Exception as exc:  # noqa: BLE001 — the receipt never breaks a call
        return False, str(exc)


def _attempt_unresolved(draft_id) -> bool:
    if not draft_id:
        return False
    for receipt in _receipts(limit=50):
        if not isinstance(receipt, dict):
            continue
        data = receipt.get("data") or {}
        if not isinstance(data, dict):
            continue
        if str(data.get("draft_id") or "") != str(draft_id):
            continue
        return data.get("outcome") == "send_attempted"
    return False


def _receipts(limit: int = _RECEIPT_LIMIT) -> list:
    try:
        from . import record_family as _rf
        return _rf.read_events(_RECEIPT_KIND, limit=limit)
    except Exception:  # noqa: BLE001 — reads degrade to []
        return []


# ---------------------------------------------------------------------------
# The tool
# ---------------------------------------------------------------------------

_TOOL_DESCRIPTION = (
    "WhatsApp send via the official wa.me Click to Chat link "
    "(SOCIAL Phase 1, approved design; Phase 14 (14b) promotes "
    "the fallback to the primary path by owner order): prepare "
    "resolves the recipient from contact cards (never guesses - "
    "a missing number or an ambiguous name refuses) and drafts "
    "the exact text for approval; open opens "
    "wa.me/<number>?text=... and verifies the OPEN conversation "
    "header (the top of the conversation pane, not the chat "
    "list) and the pre-filled text before arming, refusing "
    "plainly and sending nothing when the header cannot be "
    "verified; send re-runs that guard and presses Enter "
    "through the desktop input ladder, recording a "
    "send_attempted receipt; verify reads the thread back and "
    "reports done only when the message is seen in the thread "
    "AND the send was confirmed (VYUK's own press, the owner's "
    "spoken 'press Enter' via Windows Voice Access, or a tap on "
    "the one-tap path). The owner may still send by voice "
    "instead - the choice is per send. read (Wave 4a, W-50) "
    "opens a named person's thread, verifies its header, and "
    "returns the recent incoming messages as read, newest at "
    "the end. Telegram (Wave 4a, W-51, D-51) sends the same way "
    "over the official t.me link. Confirm-gated; receipts only "
    "(who, when, platform, done/unverified/failed - never the "
    "message text). No calls, no groups, no automatic replies, "
    "no Messenger/Instagram yet (D-51: Telegram next, the "
    "others deferred)."
)


def _ok(data: dict) -> dict:
    out = {"ok": True}
    out.update(data)
    return out


def _fail(reason: str, **extra) -> dict:
    out = {"ok": False, "reason": reason}
    out.update(extra)
    return out


def social_send(action, recipient="", text="", platform="whatsapp",
                draft_id="", _reader=None, _opener=None,
                _va_reader=None, _contacts_loader=None,
                _presser=None):
    """The tool. Confirm-gated (the confirm gate asks the human
    before this runs for any action — prepare included: the exact
    text and the exact recipient are approved before anything is
    opened). Returns a dict; never raises.

    The underscore parameters are test seams only (they let the
    prover and the suite inject a screen reader, a URL opener, a
    Voice Access reader, a contact loader and an Enter presser);
    production calls pass none of them.
    """
    try:
        with _STATE_LOCK:
            return _social_send_impl(
                action, recipient, text, platform, draft_id,
                _reader=_reader, _opener=_opener,
                _va_reader=_va_reader,
                _contacts_loader=_contacts_loader, _presser=_presser)
    except Exception as exc:  # noqa: BLE001 — module raises become an error JSON
        return _fail("internal_error: %s" % exc)


def _social_send_impl(action, recipient, text, platform, draft_id,
                      _reader=None, _opener=None, _va_reader=None,
                      _contacts_loader=None, _presser=None):
    for _value, _label in ((action, "action"),
                           (recipient, "recipient"),
                           (text, "text"),
                           (platform, "platform"),
                           (draft_id, "draft_id")):
        if _value is not None and not isinstance(_value, str):
            return _fail("the %s must be text" % _label)
    action = str(action or "").strip().lower()
    if action not in _ACTIONS:
        return _fail("unknown action — actions are: "
                     + ", ".join(_ACTIONS))
    platform = str(platform or "").strip().lower() or _PLATFORM
    if platform not in _PLATFORMS:
        return _fail("only %s are available — Messenger and "
                     "Instagram are not built (owner decision D-51: "
                     "Telegram next, the others deferred)"
                     % " and ".join(_PLATFORMS))

    if action in ("prepare", "send"):
        # W-32 (15.5 separation, D4): a second person sends
        # only what their manifest allows, and a consequential
        # action after a restart re-asks for their PIN first —
        # check_action_allowed enforces both. The owner is
        # always allowed here; with no second profile the check
        # is a no-op. The refusal lands before anything is
        # opened or sent, so a limited action never reaches the
        # confirm dialog.
        from . import profiles as _profiles
        from .config import DATA_DIR as _DATA_DIR

        _check = _profiles.check_action_allowed(_DATA_DIR, "send")
        if not _check["allowed"]:
            return _fail(_check["reason"])

    if action == "status":
        return _action_status(platform=platform,
                              _va_reader=_va_reader)

    if action == "events":
        receipts = []
        for receipt in _receipts():
            if not isinstance(receipt, dict):
                continue
            data = receipt.get("data")
            if isinstance(data, dict):
                data = {_clean_echo(key): _clean_receipt_value(value)
                        for key, value in list(data.items())[:20]}
                receipt = dict(receipt, data=data)
            receipts.append(receipt)
        return _ok({"action": "events",
                    "platform": platform,
                    "receipts": receipts,
                    "receipt_note": "receipts store who, when and "
                                    "the outcome — never the message "
                                    "text"})

    if action == "read":
        return _action_read(
            recipient, platform,
            _reader=_reader, _opener=_opener,
            _contacts_loader=_contacts_loader)

    if action == "prepare":
        return _action_prepare(
            recipient, text, platform,
            _contacts_loader=_contacts_loader)

    if action == "open":
        return _action_open(
            draft_id, text,
            _reader=_reader, _opener=_opener, _va_reader=_va_reader)

    if action == "send":
        return _action_send(
            draft_id, text,
            _reader=_reader, _presser=_presser)

    if action == "verify":
        return _action_verify(
            draft_id, text,
            _reader=_reader)

    return _fail("unknown action")


def _disclosure_missing(text) -> bool:
    from .privacy_copy import message_with_disclosure
    return message_with_disclosure(str(text or "")) != str(text or "")


def _clean_thread_text(value) -> str:
    return "".join(
        ch for ch in str(value or "")
        if ch in "\n\t"
        or (ord(ch) >= 32 and ord(ch) != 127
            and not 0x202A <= ord(ch) <= 0x202E
            and not 0x2066 <= ord(ch) <= 0x2069
            and not 0xD800 <= ord(ch) <= 0xDFFF
            and ord(ch) not in (0x200B, 0x200C, 0x200D, 0xFEFF)))


def _clean_receipt_value(value, depth=0):
    if isinstance(value, str):
        return _clean_echo(value)
    if depth >= 3:
        return _clean_echo(value)
    if isinstance(value, dict):
        return {_clean_echo(key): _clean_receipt_value(item, depth + 1)
                for key, item in list(value.items())[:20]}
    if isinstance(value, (list, tuple)):
        return [_clean_receipt_value(item, depth + 1)
                for item in list(value)[:20]]
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, int):
        return value if abs(value) <= 10 ** 15 else None
    if isinstance(value, float):
        return value if value == value and abs(value) != float("inf") \
            else None
    return _clean_echo(value)


def _action_status(platform=None, _va_reader=None):
    state = _load_state()
    pending = None
    damaged = None
    if state and not _state_shape_ok(state):
        damaged = {"note": "a pending draft is on file but "
                           "damaged - it cannot be sent; prepare "
                           "a new draft"}
        state = {}
    if state and not _draft_expired(state):
        pending = {"draft_id": state.get("draft_id"),
                   "recipient": state.get("recipient"),
                   "number": state.get("number"),
                   "platform": state.get("platform") or _PLATFORM,
                   "state": state.get("state"),
                   "press_enter_heard": state.get(
                       "press_enter_heard") is True,
                   "send_mode": state.get("send_mode"),
                   "text_sha256": state.get("text_sha256"),
                   "send_attempt_unresolved": _attempt_unresolved(
                       state.get("draft_id")),
                   "note": "the message text is never stored — "
                           "only its SHA-256"}
    expired = None
    if state and _draft_expired(state):
        expired = {"recipient": state.get("recipient"),
                   "state": state.get("state"),
                   "note": "an expired pending draft is still on "
                           "file; it cannot be sent - prepare a "
                           "new draft"}
    va = voice_access_status(reader=_va_reader)
    return _ok({"action": "status",
                "platform": (pending or {}).get("platform")
                or platform or _PLATFORM,
                "pending": pending,
                "damaged_pending": damaged,
                "expired_pending": expired,
                "voice_access": va,
                "recent_receipts": len(_receipts(limit=5))})


def _action_prepare(recipient, text, platform=_PLATFORM,
                    _contacts_loader=None,
                    re_confirm_duplicate=False):
    given_text = str(text or "")
    if not given_text.strip():
        return _fail("a message is needed — say the exact text to "
                     "send")
    if _has_forbidden_chars(given_text.replace("\n", "").replace("\t", "")):
        return _fail("that message contains control or direction-override characters, so it cannot be shown exactly as it would read - nothing was prepared")
    if len(given_text) > _MAX_TEXT_CHARS:
        return _fail("that message is too long — %d characters "
                     "maximum" % _MAX_TEXT_CHARS)
    # Phase 19 item 4 (D4): the disclosure is composed at prepare
    # time, so the confirm dialog shows the EXACT text (disclosure
    # included) and the draft hash covers it — the disclosure cannot
    # be stripped between approval and send without the hash failing.
    from .privacy_copy import message_with_disclosure
    given_text = message_with_disclosure(given_text)
    if len(given_text) > _MAX_TEXT_CHARS:
        return _fail("that message with its disclosure line is too long — %d characters maximum" % _MAX_TEXT_CHARS)
    name, number_or_reason = resolve_recipient(
        recipient, contacts_loader=_contacts_loader)
    if name is None:
        return _fail(number_or_reason)
    number = number_or_reason
    # Phase 19 item 5: the rate-limit / duplicate / harassment check
    # runs BEFORE the confirm dialog — a limited action never reaches
    # the dialog, so the owner is not asked 50 times. A duplicate 2nd
    # send returns needs_reconfirm; the caller re-prepares with
    # re_confirm_duplicate=True after the owner re-confirms it.
    from .abuse_guard import check_outbound
    existing = _load_state()
    if (existing.get("reconfirm_pending") is True
            and not _draft_expired(existing)
            and (existing.get("platform") or _PLATFORM) == platform
            and existing.get("recipient") == name
            and existing.get("number") == number
            and existing.get("text_sha256") == text_sha(given_text)):
        re_confirm_duplicate = True
    gate = check_outbound("message", name, given_text,
                          re_confirm_duplicate=re_confirm_duplicate)
    if not gate["allowed"]:
        return _fail(gate["reason"])
    draft_id = "ss-" + secrets.token_hex(6)
    state = {"draft_id": draft_id,
             "recipient": name,
             "number": number,
             "platform": platform,
             "text_sha256": text_sha(given_text),
             "state": "prepared",
             "reconfirm_pending": bool(gate.get("needs_reconfirm")),
             "press_enter_heard": False,
             "send_mode": None,
             "created_ts": time.time()}
    replaced = None
    if existing.get("state") in ("prepared", "opened", "sent"):
        replaced = {"recipient": existing.get("recipient"),
                    "state": existing.get("state")}
        if existing.get("state") in ("opened", "sent"):
            _record_receipt(existing.get("recipient"),
                            existing.get("number"), "unverified",
                            "abandoned_by_new_draft",
                            existing.get("draft_id"),
                            platform=existing.get("platform"))
    ok, err = _save_state(state)
    if not ok:
        return _fail("could not save the draft: %s" % err)
    return _ok({"action": "prepare",
                "replaced_pending": replaced,
                "platform": platform,
                "draft_id": draft_id,
                "recipient": name,
                "number": number,
                "link": build_send_link(number, given_text, platform),
                "text": given_text,
                "needs_reconfirm": bool(gate.get("needs_reconfirm")),
                "reconfirm_note": gate.get("reconfirm_note", ""),
                "confirm": ("this needs a re-confirm before it "
                            "can open: " + gate.get(
                                "reconfirm_note", "")
                            + " Ask the owner, then prepare the "
                            "same message again to re-confirm."
                            if gate.get("needs_reconfirm") else
                            "approve this exact message to this "
                            "exact recipient before anything is "
                            "opened — the voice instruction alone is "
                            "not approval"),
                "note": "the draft expires after 30 minutes"})


def _action_open(draft_id, text, _reader=None, _opener=None,
                 _va_reader=None):
    state = _load_state()
    if not state or state.get("state") != "prepared":
        return _fail("no prepared draft — call prepare first")
    if not _state_shape_ok(state):
        _clear_state()
        return _fail("the pending draft is damaged - prepare a "
                     "new draft; nothing was sent")
    if str(draft_id or "").strip() != str(state.get("draft_id") or ""):
        return _fail("that draft_id does not match the prepared "
                     "draft — call prepare again")
    if _draft_expired(state):
        _clear_state()
        return _fail("that draft has expired — call prepare again")
    if state.get("reconfirm_pending") is not False \
            and state.get("reconfirm_pending") is not None:
        return _fail("that message needs a re-confirm first — ask "
                     "the owner about the repetition, then prepare "
                     "the same message again")
    given_text = str(text or "")
    if not given_text.strip():
        return _fail("the exact message text is needed to open — "
                     "it must match the approved draft")
    if text_sha(given_text) != state.get("text_sha256"):
        return _fail("that text does not match the approved draft "
                     "— open the exact approved text, or prepare "
                     "a new draft")
    if _disclosure_missing(given_text):
        return _fail("that draft does not carry the AI disclosure "
                     "line, so it will not be opened - prepare a "
                     "new draft")
    number = state.get("number")
    name = state.get("recipient")
    platform = state.get("platform") or _PLATFORM
    platform_display = ("Telegram" if platform == "telegram"
                        else "WhatsApp")
    link = build_send_link(number, given_text, platform)
    opener = _opener if _opener is not None else url_opener
    try:
        opened = opener(link) if opener is not None \
            else webbrowser.open(link)
    except Exception as exc:  # noqa: BLE001 — the opener never raises
        opened = False
        open_error = _clean_echo(exc)
    else:
        open_error = ""
    if opened is not True:
        _record_receipt(name, number, "failed",
                        "link_open_failed", state.get("draft_id"),
                        platform=platform)
        _clear_state()
        return _fail("could not open the %s chat — "
                     % platform_display
                     + (open_error or "the browser reported the "
                                      "link did not open"),
                     platform=platform,
                     draft_id=state.get("draft_id"))
    # The guard: read the conversation back and prove it is the
    # right one BEFORE anyone sends anything.
    screen = read_screen_probe(reader=_reader)
    guard_ok, guard_reason = guard_check(
        screen, name, number, given_text)
    if not guard_ok:
        _record_receipt(name, number, "failed",
                        "guard_" + guard_reason, state.get("draft_id"),
                        platform=platform)
        _clear_state()
        return _fail("the conversation could not be verified — "
                     "don't send. " + {
                         "could_not_read_screen": "the screen could "
                             "not be read back, so the open chat "
                             "was not proven to be the right one",
                         "header_mismatch": "the open conversation "
                             "header does not show the recipient's "
                             "name or number, so Enter could send "
                             "to the wrong conversation",
                         "header_unverifiable": "the open "
                             "conversation header could not be read "
                             "on its own, so the conversation was "
                             "not proven to be the right one",
                         "group_conversation": "the open "
                             "conversation is a group chat, not "
                             "the recipient's own chat, so Enter "
                             "would send to the whole group",
                         "box_mismatch": "the pre-filled message "
                             "does not match the approved text",
                     }.get(guard_reason, guard_reason),
                     platform=platform,
                     draft_id=state.get("draft_id"),
                     guard=guard_reason)
    va = voice_access_status(reader=_va_reader)
    mode = "voice" if va.get("state") == "on" else "tap"
    state["state"] = "opened"
    state["send_mode"] = mode
    state["press_enter_heard"] = False
    ok, err = _save_state(state)
    if not ok:
        _record_receipt(name, number, "failed",
                        "state_save_failed", state.get("draft_id"),
                        platform=platform)
        _clear_state()
        return _fail("the conversation was verified but the send "
                     "could not be armed: %s" % err)
    if mode == "voice":
        instruction = ("Ready — say 'press Enter' to send. "
                       "Windows Voice Access will press Enter and "
                       "%s will send the message." % platform_display)
    else:
        instruction = ("Ready — the conversation is verified. "
                       "Voice Access is %s (%s), so tap send "
                       "yourself in %s. %s"
                       % (va.get("state"), va.get("reason"),
                          platform_display,
                          va.get("guidance") or ""))
    return _ok({"action": "open",
                "platform": platform,
                "draft_id": state.get("draft_id"),
                "recipient": name,
                "number": number,
                "guard": "verified",
                "voice_access": va,
                "send_mode": mode,
                "instruction": instruction})


def _action_send(draft_id, text, _reader=None, _presser=None):
    """Phase 14 (14b): VYUK's own Enter press. The guard runs
    again on the open conversation before anything is pressed; a
    second send to the same recipient within a minute needs a
    draft prepared after the earlier send's receipt (D-A47); the
    `send_attempted` receipt is recorded BEFORE the press
    (D-A45 — the undo audit entry lands later, at verify-done,
    per D-A38). A press that reports anything but "Pressed
    hotkey:" is a failed send: receipt + cleared draft, never a
    claim. On a successful press the state becomes "sent" — the
    same draft can never be pressed twice."""
    state = _load_state()
    platform = (state or {}).get("platform") or _PLATFORM
    if not state or state.get("state") != "opened":
        if state and state.get("state") == "sent":
            return _fail("that message was already sent by VYUK's "
                         "press — verify the thread back instead of "
                         "pressing again")
        return _fail("no open send — call prepare, then open, first")
    if not _state_shape_ok(state):
        _clear_state()
        return _fail("the pending draft is damaged - prepare a "
                     "new draft; nothing was sent")
    if str(draft_id or "").strip() != str(state.get("draft_id") or ""):
        return _fail("that draft_id does not match the open send")
    if state.get("reconfirm_pending") is not False \
            and state.get("reconfirm_pending") is not None:
        return _fail("that message needs a re-confirm first — "
                     "prepare the same message again after asking "
                     "the owner")
    if _draft_expired(state):
        _record_receipt(state.get("recipient"), state.get("number"),
                        "unverified", "draft_expired",
                        state.get("draft_id"), platform=platform)
        _clear_state()
        return _fail("that send has expired — prepare a new draft")
    given_text = str(text or "")
    if not given_text.strip():
        return _fail("the exact message text is needed to send")
    if text_sha(given_text) != state.get("text_sha256"):
        return _fail("that text does not match the approved draft")
    if _disclosure_missing(given_text):
        return _fail("that draft does not carry the AI disclosure "
                     "line, so nothing was pressed - prepare a "
                     "new draft")
    name = state.get("recipient")
    number = state.get("number")
    # D-A47 — the minute throttle: a `done` receipt for the same
    # number within the window refuses a draft prepared BEFORE
    # that receipt (a replayed chain, no fresh confirm). A draft
    # prepared after the receipt is a fresh message with a fresh
    # confirm and passes. Only `done` throttles: a failed press
    # leaves `send_attempted` but must not block a retry.
    now = time.time()
    try:
        created = float(state.get("created_ts") or 0)
    except (TypeError, ValueError, OverflowError):
        created = 0
    for receipt in _receipts(limit=50):
        if not isinstance(receipt, dict):
            continue
        data = receipt.get("data") or {}
        if not isinstance(data, dict):
            continue
        try:
            receipt_ts = float(data.get("ts") or 0)
        except (TypeError, ValueError, OverflowError):
            continue
        if (data.get("number") == number
                and data.get("outcome") in (
                    "done",
                    "send_confirmed_but_disclosure_missing")
                and receipt_ts
                and (now - receipt_ts) < _THROTTLE_SECONDS
                and created <= receipt_ts):
            return _fail(
                "a message to %s was just sent — a second send "
                "within a minute needs a fresh prepare and a fresh "
                "confirm" % name)
    # The guard, again, on the open conversation: the header and
    # the pre-filled text must STILL match before anything is
    # pressed. A guard failure clears the draft — the chain
    # restarts from prepare, nothing is typed anywhere.
    screen = read_screen_probe(reader=_reader)
    guard_ok, guard_reason = guard_check(
        screen, name, number, given_text)
    if not guard_ok:
        _record_receipt(name, number, "failed",
                        "guard_" + guard_reason, state.get("draft_id"),
                        platform=platform)
        _clear_state()
        return _fail("the conversation could not be verified — "
                     "don't send. " + {
                         "could_not_read_screen": "the screen could "
                             "not be read back, so the open chat "
                             "was not proven to be the right one",
                         "header_mismatch": "the open conversation "
                             "header does not show the recipient's "
                             "name or number, so Enter could send "
                             "to the wrong conversation",
                         "header_unverifiable": "the open "
                             "conversation header could not be read "
                             "on its own, so the conversation was "
                             "not proven to be the right one",
                         "group_conversation": "the open "
                             "conversation is a group chat, not "
                             "the recipient's own chat, so Enter "
                             "would send to the whole group",
                         "box_mismatch": "the pre-filled message "
                             "does not match the approved text",
                     }.get(guard_reason, guard_reason),
                     platform=platform,
                     draft_id=state.get("draft_id"),
                     guard=guard_reason)
    recorded, receipt_err = _record_receipt(
        name, number, "send_attempted", "vyuk_press",
        state.get("draft_id"), platform=platform)
    if not recorded:
        return _fail(
            "the send attempt could not be recorded (%s), so "
            "nothing was pressed - fix the disk and send again"
            % (receipt_err or "receipt not recorded"),
            platform=platform, draft_id=state.get("draft_id"))
    presser = _presser if _presser is not None else key_presser
    try:
        pressed = presser() if presser is not None \
            else _default_presser()
    except Exception as exc:  # noqa: BLE001 — the presser never raises
        pressed = "Hotkey control unavailable: %s" % exc
    if not str(pressed or "").startswith("Pressed hotkey:"):
        _record_receipt(name, number, "failed",
                        "press_failed", state.get("draft_id"),
                        platform=platform)
        _clear_state()
        return _fail("VYUK could not press Enter — the message was "
                     "not sent (%s). Prepare a new draft to try "
                     "again." % (_clean_echo(pressed)
                                 or "no press result"),
                     platform=platform,
                     draft_id=state.get("draft_id"))
    from .abuse_guard import record_outbound
    record_outbound("message", name, given_text)
    state["abuse_recorded"] = True
    state["state"] = "sent"
    state["vyuk_pressed"] = True
    state["vyuk_press_ts"] = time.time()
    state["send_mode"] = "vyuk"
    ok, err = _save_state(state)
    if not ok:
        _record_receipt(name, number, "failed",
                        "state_save_failed", state.get("draft_id"),
                        platform=platform)
        _clear_state()
        return _fail("Enter was pressed but the send could not be "
                     "armed for verification: %s — verify the "
                     "thread by hand" % err)
    return _ok({"action": "send",
                "platform": platform,
                "draft_id": state.get("draft_id"),
                "recipient": name,
                "number": number,
                "outcome": "pressed",
                "instruction": ("Enter pressed — the message should "
                                "be sending. Verify the thread back "
                                "to confirm it landed.")})


def _action_verify(draft_id, text, _reader=None):
    state = _load_state()
    platform = (state or {}).get("platform") or _PLATFORM
    if not state or state.get("state") not in ("opened", "sent"):
        return _fail("no send is open — call prepare, then open, "
                     "first")
    if not _state_shape_ok(state):
        _clear_state()
        return _fail("the pending draft is damaged - prepare a "
                     "new draft; nothing was sent")
    if str(draft_id or "").strip() != str(state.get("draft_id") or ""):
        return _fail("that draft_id does not match the open send")
    if _draft_expired(state):
        _record_receipt(state.get("recipient"), state.get("number"),
                        "unverified", "draft_expired",
                        state.get("draft_id"), platform=platform)
        _clear_state()
        return _fail("that send has expired — prepare a new draft")
    given_text = str(text or "")
    if not given_text.strip():
        return _fail("the exact message text is needed to verify")
    if text_sha(given_text) != state.get("text_sha256"):
        return _fail("that text does not match the approved draft")
    name = state.get("recipient")
    number = state.get("number")
    mode = state.get("send_mode") or "voice"
    heard = state.get("press_enter_heard") is True
    # Phase 14 (14b): VYUK's own press confirms the send exactly
    # like the owner's spoken "press Enter" — the thread read-back
    # still has to prove it landed.
    pressed = state.get("vyuk_pressed") is True or _attempt_unresolved(
        state.get("draft_id"))
    confirmed = heard or pressed
    screen = read_screen_probe(reader=_reader)
    if screen is None:
        if confirmed:
            # The send was confirmed (owner's "press Enter" or
            # VYUK's own press) but the thread cannot be read
            # back — the send is not observed, so it is
            # unverified, never "sent" on a guess.
            _record_receipt(name, number, "unverified",
                            "could_not_read_thread",
                            state.get("draft_id"), platform=platform)
            _clear_state()
            return _fail("the message could not be seen in the "
                         "thread — the screen could not be read "
                         "back. Outcome: unverified",
                         outcome="unverified",
                         platform=platform,
                         draft_id=state.get("draft_id"))
        return _ok({"action": "verify",
                    "platform": platform,
                    "draft_id": state.get("draft_id"),
                    "outcome": "pending",
                    "reason": "the thread could not be read yet "
                              "and no send has been confirmed — "
                              "say 'press Enter' to send, then "
                              "verify again"})
    box_norm = _norm(screen.get("box_text") or "")
    text_norm = _norm(given_text)
    box_holds = bool(box_norm) and (
        box_norm == text_norm
        or (text_norm in box_norm and all(
            token.strip(".,:;!?") in (
                "type", "a", "message", "write", "msg", "")
            for token in box_norm.replace(
                text_norm, " ", 1).split())))
    in_thread = not box_holds and thread_contains(
        screen, given_text) and \
        _header_proves(screen.get("header_text"), name, number,
                       exclude_text=given_text)
    # Phase 19 item 4 (D4): the verify step checks the sent text
    # still contains the disclosure — a send whose disclosure was
    # stripped by the app or the platform is reported as
    # send_confirmed_but_disclosure_missing, never as a clean success.
    from .privacy_copy import text_carries_disclosure
    disclosure_ok = text_carries_disclosure(given_text)
    if mode == "tap":
        # The one-tap path: the owner tapped send; the thread is
        # the only proof, and it is the proof — VYUK types nothing,
        # so a message in the thread can only be the owner's send.
        if in_thread:
            _record_receipt(
                name, number,
                "done" if disclosure_ok
                else "send_confirmed_but_disclosure_missing",
                "observed_in_thread", state.get("draft_id"),
                disclosure="included" if disclosure_ok else "missing",
                platform=platform)
            if state.get("abuse_recorded") is not True:
                from .abuse_guard import record_outbound
                record_outbound("message", name, given_text)
            _clear_state()
            return _ok({"action": "verify",
                        "platform": platform,
                        "draft_id": state.get("draft_id"),
                        "outcome": "done" if disclosure_ok else
                        "send_confirmed_but_disclosure_missing",
                        "disclosure": "included" if disclosure_ok
                        else "missing",
                        "delivery_note": "seen in the thread; "
                        "delivered and read are not proven",
                        "recipient": name})
        if box_holds:
            return _ok({"action": "verify",
                        "platform": platform,
                        "draft_id": state.get("draft_id"),
                        "outcome": "pending",
                        "reason": "the compose box still holds "
                                  "the exact text, so it has not "
                                  "been sent yet - tap send, then "
                                  "verify again"})
        _record_receipt(name, number, "unverified",
                        "message_not_in_thread", state.get("draft_id"),
                        platform=platform)
        _clear_state()
        return _fail("the message was not seen in the thread — "
                     "the send did not land, or it has not "
                     "been tapped yet. Outcome: unverified",
                     outcome="unverified",
                     platform=platform,
                     draft_id=state.get("draft_id"))
    # The Voice Access / VYUK-press path: done needs BOTH the send
    # confirmation (the owner's spoken "press Enter" or VYUK's own
    # press) AND the message seen in the thread — and the disclosure
    # (Phase 19 item 4): a send whose text lacks the AI disclosure
    # records send_confirmed_but_disclosure_missing, never a clean
    # success.
    if confirmed and in_thread:
        _record_receipt(
            name, number,
            "done" if disclosure_ok
            else "send_confirmed_but_disclosure_missing",
            "observed_in_thread", state.get("draft_id"),
            disclosure="included" if disclosure_ok else "missing",
            platform=platform)
        if state.get("abuse_recorded") is not True:
            from .abuse_guard import record_outbound
            record_outbound("message", name, given_text)
        _clear_state()
        return _ok({"action": "verify",
                    "platform": platform,
                    "draft_id": state.get("draft_id"),
                    "outcome": "done" if disclosure_ok else
                    "send_confirmed_but_disclosure_missing",
                    "disclosure": "included" if disclosure_ok
                    else "missing",
                    "delivery_note": "seen in the thread; "
                    "delivered and read are not proven",
                    "recipient": name})
    if confirmed and not in_thread:
        _record_receipt(name, number, "unverified",
                        "send_confirmed_but_not_observed",
                        state.get("draft_id"), platform=platform)
        _clear_state()
        who = ("VYUK pressed Enter" if pressed
               else "you said 'press Enter'")
        return _fail("%s, but the message was not seen in the "
                     "thread — %s Outcome: unverified"
                     % (who,
                        "the compose box still holds the exact "
                        "text, so it has not been sent yet."
                        if box_holds else
                        "the send did not land."),
                     outcome="unverified",
                     platform=platform,
                     draft_id=state.get("draft_id"))
    if not confirmed and in_thread:
        _record_receipt(name, number, "unverified",
                        "message_seen_but_no_send_confirmation",
                        state.get("draft_id"), platform=platform)
        _clear_state()
        return _fail("the message is in the thread, but no send "
                     "was confirmed — it may be an earlier message. "
                     "Outcome: unverified",
                     outcome="unverified",
                     platform=platform,
                     draft_id=state.get("draft_id"))
    pending_reason = (
        "nothing sent yet — send it (VYUK presses Enter), then "
        "verify again") if mode == "vyuk" else (
        "nothing sent yet — say 'press Enter' "
        "to send, then verify again")
    return _ok({"action": "verify",
                "platform": platform,
                "draft_id": state.get("draft_id"),
                "outcome": "pending",
                "reason": pending_reason})


# Wave 4a (W-50): the read/inbox action.
#
# "What did Mum send me on WhatsApp?" — the thread is opened
# (bare chat link, no text, so nothing is pre-filled or sent),
# the screen is read back, and the header is proven to be the
# right person's before anything is returned. The answer is the
# read-back itself — the recent messages as read, newest at the
# end, capped — never a summary from memory, and never an
# invented message when the read-back shows nothing readable.
# The field check on real Windows proves how clean the read is
# (UI chrome may ride along in the read-back; the note says so).
# Reading is not sending: no confirm of its own, no draft state,
# no receipt (a read leaves the machine nowhere).
# ---------------------------------------------------------------------------

_READ_MAX_CHARS = 3000


def _action_read(recipient, platform, _reader=None, _opener=None,
                 _contacts_loader=None):
    """Read the recent incoming messages from one person's thread
    on the platform. Returns {"action": "read", "platform",
    "recipient", "thread_text", "truncated", "note"} — the thread
    read-back verbatim, newest at the end. A thread that cannot
    be opened, read back, or proven to be the right person's
    refuses plainly; the answer never claims messages it did not
    read."""
    name, number_or_reason = resolve_recipient(
        recipient, contacts_loader=_contacts_loader)
    if name is None:
        return _fail(number_or_reason)
    number = number_or_reason
    platform_display = ("Telegram" if platform == "telegram"
                        else "WhatsApp")
    link = build_chat_link(number, platform)
    opener = _opener if _opener is not None else url_opener
    try:
        opened = opener(link) if opener is not None \
            else webbrowser.open(link)
    except Exception as exc:  # noqa: BLE001 — the opener never raises
        opened = False
        open_error = _clean_echo(exc)
    else:
        open_error = ""
    if opened is not True:
        return _fail("could not open the %s chat for %s — "
                     % (platform_display, name)
                     + (open_error or "the browser reported the "
                                      "link did not open"))
    screen = read_screen_probe(reader=_reader)
    if screen is None:
        return _fail("the thread could not be read - the screen "
                     "could not be read back, so nothing is claimed "
                     "about %s's messages" % name)
    if (_header_is_group(screen.get("header_text"), name)
            or _header_title_conflicts(
                screen.get("header_text"), name)):
        return _fail("the open conversation is a group chat, not "
                     "%s's own chat, so nothing is read aloud "
                     "as theirs" % name)
    if _header_number_conflicts(screen.get("header_text"), number):
        return _fail("the open conversation header shows a "
                     "different number than %s's, so nothing is "
                     "read aloud as theirs" % name)
    if not _header_matches(screen.get("header_text"), name, number):
        return _fail("the open conversation header does not show "
                     "%s - the thread was not proven to be theirs, "
                     "so nothing is read aloud" % name)
    if not str(screen.get("pane_text") or "").strip():
        return _fail("the conversation pane could not be read on "
                     "its own, so nothing is read aloud as %s's "
                     "messages" % name)
    text = _clean_thread_text(screen.get("pane_text")).strip()
    box_text = _clean_thread_text(screen.get("box_text")).strip()
    if box_text:
        kept_lines = text.splitlines()
        if kept_lines and _norm(kept_lines[-1]) == _norm(
                box_text):
            kept_lines.pop()
            text = "\n".join(kept_lines).strip()
        elif text and _norm(text).endswith(_norm(box_text)):
            cut = len(text) - len(box_text)
            if cut > 0 and text[cut - 1] in " \n":
                text = text[:cut].strip()
    header_norms = {_norm(line) for line in str(
        screen.get("header_text") or "").splitlines() if line.strip()}
    kept = [line for line in text.splitlines()
            if _norm(line) not in header_norms]
    if kept:
        text = "\n".join(kept).strip()
    for header_line in str(
            screen.get("header_text") or "").splitlines():
        tokens = _norm(header_line).split()
        words = text.split(None, len(tokens)) if tokens else []
        if (len(words) > len(tokens)
                and _norm(" ".join(words[:len(tokens)]))
                == _norm(header_line)):
            text = words[-1].strip()
    truncated = len(text) > _READ_MAX_CHARS
    if truncated:
        text = text[-_READ_MAX_CHARS:]
        cut = text.find(" ")
        if 0 < cut < 80:
            text = text[cut + 1:]
    return _ok({"action": "read",
                "platform": platform,
                "recipient": name,
                "number": number,
                "thread_text": text,
                "truncated": truncated,
                "messages_readable": bool(text),
                "note": ("only the part of the thread visible on "
                         "screen was read back, newest messages "
                         "at the end; older messages above the "
                         "screen were not read"
                         + ("; the read-back was truncated to "
                            "the newest part" if truncated else "")
                         + "; it can include the owner's own "
                         "messages and screen words, and read or "
                         "delivery state is not proven - speak "
                         "the recent messages from it, and say so "
                         "plainly if no messages are readable in "
                         "it rather than inventing any")})


# ---------------------------------------------------------------------------
# Funnel registration (Triage Wire pattern)
# ---------------------------------------------------------------------------

def register_all(registry):
    """Register social_send with the funnel. The parameter is
    deliberately named `text` — the funnel's audit log hashes any
    argument under that name (audit.redact_args), so receipts stay
    receipts-only at the funnel level too (F-07)."""
    registry.register(
        name="social_send",
        description=_TOOL_DESCRIPTION,
        parameters={
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": list(_ACTIONS),
                    "description": ("prepare: resolve the recipient "
                                    "and draft the exact text. open: "
                                    "open the chat link and verify "
                                    "the conversation. send: re-run "
                                    "the guard and press Enter "
                                    "(VYUK's own press). verify: read "
                                    "the thread back after the send. "
                                    "read: open a named person's "
                                    "thread and return the recent "
                                    "incoming messages as read. "
                                    "status / events: reads."),
                },
                "recipient": {
                    "type": "string",
                    "description": ("The recipient: a contact name "
                                    "or a phone number. A missing "
                                    "number or an ambiguous name "
                                    "refuses — the tool never "
                                    "guesses."),
                },
                "text": {
                    "type": "string",
                    "description": ("The exact message text. The "
                                    "text is never stored and never "
                                    "appears in the receipts ledger "
                                    "— only its SHA-256 is kept, so "
                                    "open/verify can prove it "
                                    "matches the approved draft."),
                },
                "platform": {
                    "type": "string",
                    "enum": list(_PLATFORMS),
                    "description": ("WhatsApp or Telegram — the "
                                    "wa.me link for WhatsApp, the "
                                    "t.me link for Telegram. "
                                    "Messenger and Instagram are not "
                                    "built."),
                },
                "draft_id": {
                    "type": "string",
                    "description": ("The draft_id returned by "
                                    "prepare — needed for open, send "
                                    "and verify."),
                },
            },
            "required": ["action"],
        },
        handler=social_send,
    )
