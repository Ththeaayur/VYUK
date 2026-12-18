"""Phone Link calling — Build Phase 8 (build plan §3).

Goal: the user says "call <name/number> on my phone" and VYUK
places the call through Microsoft Phone Link, using the user's
own paired phone and SIM. Typed-chat entry first; the voice
path comes only after the typed path is proven on Windows.

THE HARD TRUTH, STATED UP FRONT: Phone Link has NO public API.
There is no endpoint, no SDK call, and no documented protocol
a third-party app can use to dial, read call state, or check
pairing. The only honest route is GUI automation of the Phone
Link app itself — launch it, open Calls, search the contact,
tap Call — using VYUK's existing desktop control (UIA
``uia_click_control`` / ``uia_type_text`` / ``uia_read_tree``).
Nothing here invents an API, and nothing claims a direct
integration exists. If the GUI automation proves too fragile
on real Windows, that is recorded as the blocker, not papered
over: every step that cannot be read back says so in plain
words instead of claiming success.

What this module does NOT do (explicitly out of scope):
- WhatsApp calling (blocked by ruling SO-3.1/D-06).
- Any change to the SIP voice agent (``core/voice_agent.py``
  untouched) or to the phone companion (``core/companion.py``
  untouched — the companion is the opposite direction: the
  phone's browser controls the PC, LAN-only, QR + PIN; it
  does not make calls through the phone).
- Any bypass of the confirm gate. A call is an effectful,
  outward action: ``place_phone_link_call`` asks for a yes
  EVERY time (default: ``core.confirm_gate.request_confirmation``;
  the GUI passes its own confirm dialog's verdict in). No
  always-allow, no replayed yes, no proceed-anyway.
- No call without the phone actually being paired. Pairing
  is a precondition; a failed check refuses and names the fix.

Preconditions — what can and cannot be checked locally:
- App present: checkable — the ``ms-phone:`` protocol handler
  is registered when Phone Link is installed (``aka.ms/PhoneLink``
  redirects to ``ms-phone://``). Missing → refuse, fix named.
- Phone paired: NOT checkable without opening the app — no
  public store exposes it. The driver reports "unknown" and
  the in-app read-back is the real gate: if Phone Link opens
  on its "Link your phone" setup screen, the call refuses
  with the pairing fix. A fake driver can return a hard fail;
  the real driver never pretends to know.
- Bluetooth on: best-effort only — the Bluetooth service
  (``bthserv``) running is the readable signal; the radio can
  still be off with the service up, so this check can pass
  while calls still fail in-app. The in-app failure line then
  names Bluetooth first.
- Calls permission: NOT checkable from outside the app. Same
  shape as pairing: unknown until the app is open; if the
  Calls tab shows a permission prompt, the call refuses with
  the permission fix.

Call-start verification: a click is never proof. After
tapping Call, the driver reads the Phone Link window's UIA
tree and looks for call-state markers ("End call", "Calling",
"In call", "Dialing"). Found → verified. Not found, or the
tree unreadable → the answer is the honest line: "I tapped
Call, but I can't confirm the call started — check your
phone." The call is still logged (outcome "unverified") so
the Calls page shows what actually happened.

Logging: entries go through the existing ``VoiceAgentStore``
(the Calls page's read-only log) with the same record shape
as the SIP entries where they apply — direction "out",
number, started, outcome, transcript. Differences, stated
honestly: ``agent_id`` is None (there is no voice agent
involved — the transcript's first step says "Phone Link").
Phase 14 (14c) adds the update seam the store was missing:
``update_call_end`` stamps ``ended`` on the start record (once
only, append-only history), so ``end_call`` and the next status
read can close the record instead of inventing a second one.

Privacy / $0: $0 (local GUI automation, no API, no proxy,
no cloud). No call audio leaves the machine — VYUK never
touches the audio path; the call is the phone's own call.
No numbers are stored beyond the existing Contacts store
(``core/skills_admin_schedules``); this module only reads it.

Drivers are injectable so the whole flow is testable
headless: a driver implements ``app_present`` /
``phone_paired`` / ``bluetooth_on`` / ``calls_permission_on``
/ ``launch`` / ``open_calls`` / ``search_and_call`` /
``read_call_state`` / ``end_call``. The default driver is
Windows-only and lazy-imports every Windows seam, so
importing this module stays cheap and never drags in Qt,
pywinauto, or winreg on Linux.
"""

from __future__ import annotations

import re
import sys
import time
import uuid

__all__ = [
    "matches_phone_link_call",
    "matches_end_phone_link_call",
    "phone_number_from_detail",
    "resolve_phone_link_target",
    "check_phone_link_preconditions",
    "place_phone_link_call",
    "end_phone_link_call",
    "read_phone_link_status",
    "log_phone_link_call",
    "PhoneLinkDriver",
    "WindowsPhoneLinkDriver",
    # Phase 16 (16e): PC and phone as one.
    "find_my_phone",
    "ring_my_phone",
    "read_phone_notifications",
]

# ---------------------------------------------------------------------------
# Typed-chat matching.
#
# Narrow on purpose: only an explicit "call X on my phone /
# via Phone Link" phrasing matches. Anything else falls through
# to the normal turn path unchanged, so normal chat can never be
# hijacked into placing a call. Returns the target (name or
# number) or None.
# ---------------------------------------------------------------------------

_CALL_RE = re.compile(
    r"^\s*call\s+(?P<target>.+?)\s+"
    r"(?:on\s+my\s+phone|on\s+phone\s+link|via\s+phone\s+link|"
    r"using\s+phone\s+link|through\s+phone\s+link|with\s+phone\s+link)"
    r"\s*[.!?]?\s*$",
    re.IGNORECASE,
)
_CALL_PREFIX_RE = re.compile(
    r"^\s*(?:phone\s+link\s+)?call\s+(?P<target>.+?)\s*$",
    re.IGNORECASE,
)
_END_RE = re.compile(
    r"^\s*(?:end\s+(?:the\s+)?(?:phone\s+link\s+)?call|hang\s+up"
    r"(?:\s+the\s+(?:phone\s+link\s+)?call)?)\s*[.!?]?\s*$",
    re.IGNORECASE,
)

# Wave 4a (W-06): the status question — the same narrow shape as
# _END_RE, so a status turn can never hijack normal chat. Only an
# explicit "am I on a call" / "who am I talking to" phrasing
# matches; anything else falls through to the normal turn path
# unchanged.
_STATUS_RE = re.compile(
    r"^\s*(?:(?:am\s+i|are\s+we)(?:\s+currently)?\s+"
    r"(?:on\s+(?:a\s+|the\s+)?call|in\s+(?:a\s+)?call|on\s+the\s+phone)"
    r"|(?:is\s+there|is\s+a|is\s+any)\s+(?:a\s+)?(?:call\s+)?"
    r"in\s+progress"
    r"|who\s+am\s+i\s+(?:talking\s+to|on\s+the\s+phone\s+with|"
    r"on\s+a\s+call\s+with))\s*[.!?]?\s*$",
    re.IGNORECASE,
)


def matches_phone_link_call(text: str, *, voice: bool = False):
    """Target of a "call X on my phone" turn, or None.

    Accepts "call Priya on my phone", "call +91 … via Phone
    Link", "phone link call Mum". A bare "call Priya" does NOT
    match in typed chat — without "on my phone" / "Phone Link"
    the turn is not a Phone Link call (it could be the SIP
    voice agent), so it falls through to the normal path
    unchanged. In a live VOICE turn (``voice=True``, the
    C-14c-2 chain) a bare "call Mum" DOES match: the voice
    matcher runs only inside a voice turn, where "call mum"
    is the Phone Link chain by definition.
    """
    if not isinstance(text, str):
        return None
    match = _CALL_RE.match(text)
    if match is not None:
        target = match.group("target").strip()
        return target or None
    match = _CALL_PREFIX_RE.match(text)
    if match is not None:
        target = match.group("target").strip()
        # The "phone link call X" form only matches when it
        # actually says Phone Link; a bare "call X" must not —
        # unless this is a voice turn, where bare "call X" is
        # the Phone Link chain (see above).
        if text.strip().lower().startswith("phone link") or voice:
            return target or None
        return None
    return None


def try_live_phone_link_turn(text: str):
    """The live voice-turn matcher (Phase 14 §14c, C-14c-2).

    Returns ``(consumed, message)``. Voice-only: it requires
    an active voice turn (``voice_origin.voice_turn_active``),
    so typed "call mum" stays ambiguous with the SIP voice
    agent and falls through to the model. Inside a voice turn:

    * an end-call turn ("hang up" / "end the call") ends the
      call directly and is consumed;
    * a status turn ("am I on a call?", "who am I talking to")
      executes the funnel tool ``phone_link_status`` — so the
      status answer literally reaches the tool — and is
      consumed with the tool's message (Wave 4a, W-06);
    * a call turn ("call mum", bare or "on my phone") executes
      the funnel tool ``phone_link_call`` — so the call
      literally reaches the tool, with the funnel confirm
      gate — and is consumed with the tool's message.

    Anything else returns ``(False, None)`` and the caller
    sends the turn normally. Never raises: a failure here
    falls through to the normal turn, never breaks it.
    """
    try:
        from .voice_origin import voice_turn_active
        if not voice_turn_active():
            return False, None
    except Exception:  # noqa: BLE001 — no voice context, no match
        return False, None
    try:
        if matches_end_phone_link_call(text):
            result = end_phone_link_call(
                driver=_PHONE_LINK_INJECT.get("driver"),
                store=_PHONE_LINK_INJECT.get("store"))
            return True, str(result.get("message") or "")
        if matches_phone_link_status(text):
            from .funnel.tools_registry import tools as _tools
            result = _tools.execute("phone_link_status", {})
            message = result.get("result") or result.get("message") or ""
            return True, str(message)
        target = matches_phone_link_call(text, voice=True)
        if target is None:
            return False, None
        from .funnel.tools_registry import tools as _tools
        result = _tools.execute("phone_link_call",
                                {"target": target})
        message = result.get("result") or result.get("message") or ""
        return True, str(message)
    except Exception:  # noqa: BLE001 — fall through to the turn
        return False, None


def matches_end_phone_link_call(text: str) -> bool:
    """True for a typed "end the call" / "hang up" turn."""
    if not isinstance(text, str):
        return False
    return _END_RE.match(text) is not None


def matches_phone_link_status(text: str) -> bool:
    """True for a "am I on a call?" / "who am I talking to"
    turn (Wave 4a, W-06). Narrow on purpose — the same shape
    as the end-call matcher, so normal chat can never be
    hijacked into a status read."""
    if not isinstance(text, str):
        return False
    return _STATUS_RE.match(text) is not None


# ---------------------------------------------------------------------------
# Contact resolution — the existing Contacts store, exact match only.
#
# Reuses the same store ``contact_card`` reads and writes
# (``core/skills_admin_schedules._load_contacts``) and the same
# number rules as ``core/social_send`` (7–15 digits, optional
# leading +). A name is matched case-insensitively and EXACTLY:
# zero matches, several distinct persons, or several distinct
# numbers for one person all refuse — never guess, never pick
# the first. Ambiguity refuses WITH the candidate list.
# ---------------------------------------------------------------------------

def _normalize_number(raw):
    """Digits-only number (no '+'), or None when not a number."""
    from .skills_admin_helpers import phone_digits

    return phone_digits(raw)


def _looks_like_number(raw) -> bool:
    text = str(raw or "").strip()
    if not text:
        return False
    return _normalize_number(text) is not None


def _phone_from_detail(detail: str):
    """The phone number in one contact detail, or None."""
    from .skills_admin_helpers import phone_from_detail

    return phone_from_detail(detail)


def phone_number_from_detail(detail: str):
    """Public seam for the GUI: digits-only number in a contact
    detail (labelled 'phone: …' or bare), or None. The Contacts
    drawer uses it to decide whether a detail gets a Call button."""
    return _phone_from_detail(detail)


def _default_contacts_loader():
    """[(person, detail)] from the contact-card store."""
    from .skills_admin_schedules import _load_contacts

    entries, _broken = _load_contacts()
    return [(str(e.get("person") or ""), str(e.get("detail") or ""))
            for e in entries]


def _name_for_number(number, contacts_loader=None):
    """The contact name for a digits-only number, or None
    (Wave 4a, W-06 — the status answer names who the owner is
    talking to). The same subscriber in a different format
    (country code vs trunk zero) matches; a number shared by
    two different people refuses with None — never guess,
    never pick the first. Spelling variants of one name are
    one person."""
    from .skills_admin_helpers import person_key, same_phone

    digits = _normalize_number(number)
    if digits is None:
        return None
    try:
        cards = (contacts_loader() if contacts_loader is not None
                 else _default_contacts_loader())
    except Exception:  # noqa: BLE001 — contacts unreadable = no name
        return None
    names = {}
    for person, detail in cards:
        if same_phone(_phone_from_detail(detail), digits):
            name = str(person or "").strip()
            if name:
                names.setdefault(person_key(name), name)
    if len(names) == 1:
        return next(iter(names.values()))
    return None


def resolve_phone_link_target(target, contacts_loader=None):
    """Resolve a name/number to (name, digits) or (None, reason).

    Returns ``(name, number, None)`` on success, or
    ``(None, None, reason)`` on refusal — the reason is a plain
    sentence the user can act on. An ambiguous name refuses
    with the candidate numbers listed, never a guess.
    """
    given = str(target or "").strip()
    if not given:
        return None, None, "a name or a phone number is needed"
    if _looks_like_number(given):
        return given, _normalize_number(given), None
    try:
        cards = (contacts_loader() if contacts_loader is not None
                 else _default_contacts_loader())
    except Exception as exc:  # noqa: BLE001 — contacts unreadable
        return None, None, "could not read the contact cards: %s" % exc
    from .skills_admin_helpers import person_key, same_phone

    persons: dict[str, str] = {}
    for person, _detail in cards:
        key = person_key(person)
        if key:
            persons.setdefault(key, person.strip())
    if person_key(given) not in persons:
        return None, None, (
            "no contact called '%s' — save their number first "
            "with contact_card" % given)
    name = persons[person_key(given)]
    numbers: dict[str, str] = {}
    for person, detail in cards:
        if person_key(person) != person_key(given):
            continue
        number = _phone_from_detail(detail)
        if number is None:
            continue
        for known in list(numbers):
            if same_phone(number, known):
                if len(number) > len(known):
                    numbers[number] = numbers.pop(known)
                break
        else:
            numbers.setdefault(number, str(detail).strip())
    if not numbers:
        return None, None, (
            "'%s' has no phone number on file — save one first "
            "with contact_card ('phone: …')" % name)
    if len(numbers) > 1:
        candidates = ", ".join(
            "%s (%s)" % (num, numbers[num])
            for num in sorted(numbers))
        return None, None, (
            "'%s' has more than one phone number on file: %s — "
            "say which one to use, I won't guess" % (name, candidates))
    return name, next(iter(numbers)), None


# ---------------------------------------------------------------------------
# Preconditions. Each check returns {"check", "status", "fix",
# "detail"} with status "ok" | "fail" | "unknown". "fail" refuses
# the call and names the fix. "unknown" means the state cannot be
# read from outside the Phone Link app (pairing, calls
# permission) — the in-app read-back is the real gate for those,
# and an unknown check never blocks the attempt on its own.
# ---------------------------------------------------------------------------

_FIX_APP = ("install Phone Link from the Microsoft Store — "
            "search 'Phone Link' in the Store. It comes "
            "preinstalled on Windows 10 and Windows 11; if it "
            "is missing, install or update it there.")
_FIX_PAIRED = ("pair your phone first: open Phone Link, choose "
               "Android or iPhone, sign in with the same "
               "Microsoft account on your PC and on your phone, "
               "then scan the QR code in the Link to Windows app "
               "on your phone (aka.ms/yourpc).")
_FIX_BLUETOOTH = ("turn Bluetooth on: Settings → Bluetooth & "
                  "devices → Bluetooth on, and make sure your "
                  "phone is in range of the PC.")
_FIX_CALLS_PERMISSION = ("allow calls in Phone Link: open Phone "
                         "Link → Settings → Calls and turn calling "
                         "on; on your phone, allow the Link to "
                         "Windows app the phone/call permission.")
# Phase 21 §2: the fix for the fifth (messages) check — the
# in-app read-back is the real gate, as for calls; an unknown
# check never blocks the attempt on its own.
_FIX_MESSAGES_PERMISSION = ("allow messages in Phone Link: open "
                            "Phone Link → Settings → Messages and "
                            "turn messaging on; on your phone, allow "
                            "the Link to Windows app the SMS / "
                            "notifications permission.")


# D-CATCH-2 (Mac catch-up M2): Phone Link is a Windows-only app —
# Microsoft makes no macOS version, and it exposes no public API,
# so there is no Mac Phone Link to build against. On darwin the
# app_present check can never pass, and the Windows fix (install
# from the Microsoft Store) is impossible there, so the check
# carries a Mac sentence instead: call from the phone itself.
_FIX_APP_MAC = ("Phone Link is a Windows-only app — Microsoft "
                "doesn't make it for Mac, so VYUK on this Mac can't "
                "place calls through your phone. Call from the phone "
                "itself instead.")
_DETAIL_APP_MAC = ("Phone Link is a Windows app — this system is "
                   "macOS, and Microsoft doesn't make Phone Link "
                   "for Mac")


def check_phone_link_preconditions(driver=None, include_messages=False):
    """All four precondition checks, in order, as dicts.

    Never raises: a check that itself errors reports "unknown"
    with the error as its detail, so a broken probe can never
    pass a call it did not verify.

    Phase 21 §2: ``include_messages=True`` adds the fifth check
    (messages permission) for the 2FA read — same shape, same
    fix discipline. The call flow passes nothing, so its four
    checks are unchanged.
    """
    driver = driver if driver is not None else WindowsPhoneLinkDriver()
    specs = (
        ("app_present", "Phone Link app installed",
         lambda: driver.app_present(), _FIX_APP),
        ("phone_paired", "Phone paired via Link to Windows",
         lambda: driver.phone_paired(), _FIX_PAIRED),
        ("bluetooth_on", "Bluetooth on",
         lambda: driver.bluetooth_on(), _FIX_BLUETOOTH),
        ("calls_permission", "Calls permission on",
         lambda: driver.calls_permission_on(), _FIX_CALLS_PERMISSION),
    )
    if include_messages:
        specs = specs + (
            ("messages_permission", "Messages permission on",
             lambda: driver.messages_permission_on(),
             _FIX_MESSAGES_PERMISSION),
        )
    checks = []
    for key, label, probe, fix in specs:
        try:
            value, detail = probe()
        except Exception as exc:  # noqa: BLE001 — probe failed
            checks.append({"check": key, "label": label,
                           "status": "unknown", "fix": fix,
                           "detail": "check failed (%s)" % exc})
            continue
        if value is True:
            status = "ok"
        elif value is False:
            status = "fail"
        else:
            status = "unknown"
        checks.append({"check": key, "label": label, "status": status,
                       "fix": fix, "detail": str(detail or "")})
    if sys.platform == "darwin":
        # D-CATCH-2: on macOS the app can never be present and the
        # Windows fix is impossible — say so plainly, in the one
        # check every Phone Link caller reads first.
        for check in checks:
            if check["check"] == "app_present":
                check["fix"] = _FIX_APP_MAC
                check["detail"] = _DETAIL_APP_MAC
    return checks


# ---------------------------------------------------------------------------
# Drivers. The interface a call runs against; the default is the
# real Windows GUI-automation driver, every other driver is a
# fake for tests or a future, better seam.
# ---------------------------------------------------------------------------

class PhoneLinkDriver:
    """Interface for the Phone Link app. Methods never raise for
    a "no" — they return (False, reason) / "unknown" state, so
    the caller can turn every outcome into a plain sentence."""

    def app_present(self):
        """(True/False/None, detail). None = cannot be read."""
        return None, "app presence cannot be read by this driver"

    def phone_paired(self):
        """(True/False/None, phone name or detail)."""
        return None, "pairing cannot be read without opening the app"

    def bluetooth_on(self):
        """(True/False/None, detail)."""
        return None, "Bluetooth state cannot be read by this driver"

    def calls_permission_on(self):
        """(True/False/None, detail)."""
        return None, ("calls permission cannot be read without "
                      "opening the app")

    def messages_permission_on(self):
        """(True/False/None, detail). Phase 21 §2: the fifth
        precondition check for the 2FA read — same shape as the
        calls check. The in-app read-back (the Notifications tab
        showing messages, or a permission prompt) is the real
        gate; an unknown check never blocks the attempt."""
        return None, ("messages permission cannot be read without "
                      "opening the app")

    def launch(self):
        """(True, detail) when the app was launched, else (False, reason)."""
        return False, "this driver cannot launch Phone Link"

    def open_calls(self):
        """(True, detail) when the Calls tab is open, else (False, reason)."""
        return False, "this driver cannot open the Calls tab"

    def search_and_call(self, number, name):
        tree = self._wait_tree(
            _SETUP_MARKERS + _PERMISSION_MARKERS + ("search",))
        if any(m in tree for m in _SETUP_MARKERS):
            return False, ("Phone Link is showing its pair-your-phone "
                           "screen — no phone is paired")
        if any(m in tree for m in _PERMISSION_MARKERS):
            return False, ("Phone Link is asking for calls permission "
                           "— allow it in the app first")
        typed_detail = ""
        def type_probe():
            nonlocal typed_detail
            try:
                from .desktop.uia_type import uia_type_text
                for field in _SEARCH_NAMES:
                    typed = uia_type_text(
                        field, number,
                        window_title=PHONE_LINK_WINDOW_TITLE)
                    typed_detail = str(typed or "")
                    if "0 match" not in typed_detail.lower() \
                            and "no match" not in typed_detail.lower():
                        return typed_detail
            except Exception as exc:
                typed_detail = "could not type the number (%s)" % exc
            return None
        typed, _attempts = _poll_until(
            type_probe, timeout=self._poll_timeout,
            interval=self._poll_interval,
            sleep=self._sleep, clock=self._clock)
        if typed is None:
            return False, (
                "timed out waiting for a search box in Phone "
                "Link's Calls tab - the app's layout may have "
                "changed (%s)" % typed_detail)
        self._wait_tree(("call",), timeout=3.0)
        ok, detail = self._click_any(_CALL_BUTTON_NAMES)
        if not ok:
            return False, detail
        return True, "Call tapped for %s" % (name or number)

    def read_call_state(self):
        """{"state", "detail"} — state in {"in_call", "dialing",
        "ringing", "idle", "setup", "permission", "unknown"}.
        "setup" = the app shows its pair-your-phone screen;
        "permission" = the app shows a calls-permission prompt."""
        return {"state": "unknown",
                "detail": "call state cannot be read by this driver"}

    def end_call(self):
        """(True, detail) when End call was tapped, else (False, reason)."""
        return False, "this driver cannot end a call"

    def open_notifications(self):
        """(True, detail) when the Notifications tab is open, else
        (False, reason)."""
        return False, "this driver cannot open the Notifications tab"

    def read_notifications(self):
        """{"state", "items", "detail"} — state in {"ok", "setup",
        "unknown"}; items are {app, sender, body, time} dicts
        parsed from the Notifications tab's UIA tree (best-effort:
        the parse rules live in _parse_notification_tree, and the
        field check on real Windows confirms or corrects them).
        "setup" = the app shows its pair-your-phone screen."""
        return {"state": "unknown", "items": [],
                "detail": "notifications cannot be read by this driver"}


# UIA control names inside Phone Link. These are the names the
# field check on real Windows must confirm (or correct here):
# Phone Link's UI is Microsoft's, not VYUK's, and its control
# names can change with an app update. They live in one place
# so a field correction is a one-line change, not a hunt.
PHONE_LINK_WINDOW_TITLE = "Phone Link"
_CALLS_NAV_NAME = "Calls"
_SEARCH_NAME = "Search"
_CALL_BUTTON_NAME = "Call"
_END_CALL_NAME = "End call"

# Markers read back from the Phone Link UIA tree after tapping
# Call. "setup"/"permission" markers are checked FIRST — a
# pairing screen or a permission prompt is a refusal, never a
# call, even if the word "Call" also appears on screen.
_SETUP_MARKERS = ("link your phone", "set up your phone",
                  "pair your phone", "add a device")
_PERMISSION_MARKERS = ("allow phone link to make calls",
                      "calls permission", "turn on calling",
                      "allow calls")
_IN_CALL_MARKERS = ("end call", "in call", "calling",
                    "dialing", "ringing", "on call")


def _tree_text(state_detail: str) -> str:
    return str(state_detail or "").lower()


# Phase 16 (16e) — the Notifications tab. These names are the
# ones the field check on real Windows must confirm (or correct
# here): Phone Link's UI is Microsoft's, not VYUK's, and its
# control names can change with an app update. They live in one
# place so a field correction is a one-line change, not a hunt.
_NOTIFICATIONS_NAV_NAME = "Notifications"
_CALLS_NAV_NAMES = ("Calls", "Call")
_SEARCH_NAMES = ("Search", "Search contacts", "Find a contact",
                 "Type a name or number")
_CALL_BUTTON_NAMES = ("Call", "Voice call", "Dial")
_END_CALL_NAMES = ("End call", "Hang up", "End")
_NOTIFICATIONS_NAV_NAMES = ("Notifications", "Notification")


def _poll_until(probe, timeout=10.0, interval=0.4,
                sleep=None, clock=None):
    sleep = sleep or time.sleep
    clock = clock or time.monotonic
    deadline = clock() + max(0.0, float(timeout))
    attempts = 0
    while True:
        attempts += 1
        result = probe()
        if result:
            return result, attempts
        if clock() >= deadline:
            return None, attempts
        sleep(min(float(interval), max(0.0, deadline - clock())))
# Lines that are app chrome, never a notification, dropped by
# the parser before grouping. Names only — the app names
# "messages", "calls" and "photos" are deliberately NOT here:
# Messages IS a phone app, and its notifications must survive.
# A nav item with one of those names is dropped by its control
# type instead (TabItem/Button, never ListItem or Text).
_NOTIFICATION_CHROME = (
    "phone link", "notifications", "settings", "search", "back",
    "notification settings", "clear all", "do not disturb",
    "notifications off",
    "link your phone", "set up your phone", "pair your phone",
    "add a device",
)
# Control types that open a notification card (a card's fields
# are the deeper lines that follow it until the next card).
_NOTIFICATION_CARD_TYPES = ("ListItem", "Group", "DataItem")
_TIME_RE = re.compile(r"^\d{1,2}:\d{2}(\s?[ap]m)?$|^now$|"
                      r"^\d+\s?(min|mins|minute|minutes|hr|hrs|hour|hours)\s?ago$",
                      re.IGNORECASE)


def _parse_notification_tree(tree: str) -> list[dict]:
    """Parse the Notifications tab's UIA tree text into
    [{app, sender, body, time}] — best-effort.

    The tree is indented lines, "• Name [ControlType]" (see
    uia_engine.read_tree). A card is a ListItem/Group/DataItem
    line; its fields are the deeper lines that follow it. When
    no card-type line exists (a layout the card pass does not
    recognise), consecutive lines at the same depth form one
    item instead. Fields map in order: app, sender, then body;
    a field that looks like a time ("10:24", "5 min ago",
    "now") is pulled out as the time wherever it sits. Chrome
    lines (nav, window title, setup markers) are dropped
    first. Duplicates collapse. Never raises — an unparseable
    tree is an empty list, and the caller says so."""
    try:
        lines: list[tuple[int, str, str]] = []
        for raw in str(tree or "").splitlines():
            stripped = raw.strip()
            if not stripped.startswith("• "):
                continue
            depth = (len(raw) - len(raw.lstrip(" "))) // 2
            label = stripped[2:].strip()
            if label.endswith("]") and "[" in label:
                name, _, ctype = label.rpartition("[")
                name = name.strip()
                ctype = ctype[:-1].strip()
            else:
                name, ctype = label, ""
            if not name or name.lower() in _NOTIFICATION_CHROME:
                continue
            # A nav item (TabItem, Button, …) is chrome even when
            # its name is an app name — "Messages" the tab is not
            # "Messages" the app. Only card lines (ListItem /
            # Group / DataItem) and their Text fields survive.
            if ctype not in _NOTIFICATION_CARD_TYPES \
                    and ctype != "Text":
                continue
            lines.append((depth, name, ctype))
        if not lines:
            return []

        def _fields_to_item(fields: list[str]) -> dict | None:
            fields = [f for f in fields if f]
            if not fields:
                return None
            time_value = ""
            rest: list[str] = []
            for field in fields:
                if not time_value and _TIME_RE.match(field.strip()):
                    time_value = field.strip()
                else:
                    rest.append(field)
            return {"app": rest[0] if rest else "",
                    "sender": rest[1] if len(rest) > 1 else "",
                    "body": " ".join(rest[2:]) if len(rest) > 2 else "",
                    "time": time_value}

        items: list[dict] = []
        # Card pass: a card-type line opens an item; deeper lines
        # are its fields until a line at or above its depth.
        i = 0
        while i < len(lines):
            depth, _name, ctype = lines[i]
            if ctype in _NOTIFICATION_CARD_TYPES:
                fields: list[str] = []
                j = i + 1
                while j < len(lines) and lines[j][0] > depth:
                    fields.append(lines[j][1])
                    j += 1
                item = _fields_to_item(fields)
                if item is not None:
                    items.append(item)
                i = j
            else:
                i += 1
        if items:
            return _dedupe_notifications(items)
        # Line-run pass: no card lines — fields arrive in order
        # (app, sender, body, time); a time field closes an
        # item, as does a fourth field. A flat list with no times
        # groups in fours — the honest fallback for a layout the
        # card pass does not recognise.
        fields: list[str] = []
        for _depth, name, _ctype in lines:
            fields.append(name)
            if _TIME_RE.match(name.strip()) or len(fields) >= 4:
                item = _fields_to_item(fields)
                if item is not None:
                    items.append(item)
                fields = []
        if fields:
            item = _fields_to_item(fields)
            if item is not None:
                items.append(item)
        return _dedupe_notifications(items)
    except Exception:  # noqa: BLE001 — an unparseable tree is empty
        return []


def _dedupe_notifications(items: list[dict]) -> list[dict]:
    seen: set[tuple[str, str, str, str]] = set()
    out: list[dict] = []
    for item in items:
        key = (item.get("app", ""), item.get("sender", ""),
               item.get("body", ""), item.get("time", ""))
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out[:20]


# Phase 21 §2 — sign-in code extraction (pure: no driver, no
# store, no log). A code is a standalone 4–8 digit run, or two
# 3-digit groups joined by a space or dash ("123-456"). Six digits
# is preferred — the common case — and a single unambiguous
# candidate is the code; several candidates mean the caller must
# ask which one (never guess). Excluded: 4-digit years
# (1900–2099), digit runs inside longer numbers (phone numbers,
# order numbers), decimals ("12.34" is an amount, not a code),
# and grouped pairs totalling anything but 6 digits ("555-1234"
# is a phone fragment, not a code).
_CODE_GROUP_RE = re.compile(r"(?<!\d)(\d{3})[ \-](\d{3})(?!\d)")
_CODE_RE = re.compile(r"(?<!\d)(\d{4,8})(?!\d)")


def extract_signin_code(text: str) -> dict:
    """{"code": str | None, "candidates": [str, ...]} from one
    message body. Never raises; an unreadable body has no code."""
    body = str(text or "")
    candidates: list[str] = []
    seen: set[str] = set()

    def _add(code: str):
        if code and code not in seen:
            seen.add(code)
            candidates.append(code)

    for match in _CODE_GROUP_RE.finditer(body):
        _add(match.group(1) + match.group(2))
    masked = _CODE_GROUP_RE.sub(" ", body)
    for match in _CODE_RE.finditer(masked):
        code = match.group(1)
        # A 4-digit year is not a code.
        if len(code) == 4 and 1900 <= int(code) <= 2099:
            continue
        # A run touching a decimal point is an amount, not a code.
        start, end = match.span()
        if (start > 0 and masked[start - 1] == ".") or (
                end < len(masked) and masked[end] == "."):
            continue
        # A run that is one half of a grouped number ("555-1234",
        # "5555 1234") is a phone fragment, not a code.
        before = masked[max(0, start - 5):start]
        after = masked[end:end + 5]
        if re.search(r"\d{3,4}[ \-]$", before) or \
                re.match(r"[ \-]\d{3,4}", after):
            continue
        _add(code)
    six = [c for c in candidates if len(c) == 6]
    if len(six) == 1:
        return {"code": six[0], "candidates": candidates}
    if len(six) > 1:
        return {"code": None, "candidates": six}
    if len(candidates) == 1:
        return {"code": candidates[0], "candidates": candidates}
    return {"code": None, "candidates": candidates}


class WindowsPhoneLinkDriver(PhoneLinkDriver):
    _poll_timeout = 12.0
    _poll_interval = 0.4
    _sleep = staticmethod(time.sleep)
    _clock = staticmethod(time.monotonic)

    """The real driver: GUI automation of the Phone Link app.

    Windows-only. Every Windows seam is imported lazily inside
    the method that needs it, so this class can be imported (and
    its refusals exercised) on Linux, where every method
    honestly reports that Phone Link is a Windows app.
    """

    def app_present(self):
        if sys.platform != "win32":
            return False, ("Phone Link is a Windows app — this "
                           "system is not Windows")
        try:
            import winreg
        except Exception as exc:  # noqa: BLE001
            return None, "could not read the registry (%s)" % exc
        try:
            key = winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, "ms-phone")
            winreg.CloseKey(key)
        except FileNotFoundError:
            return False, ("no ms-phone: protocol handler is "
                           "registered — Phone Link is not installed")
        except Exception as exc:  # noqa: BLE001
            return None, "could not read the registry (%s)" % exc
        return True, "ms-phone: protocol handler is registered"

    def phone_paired(self):
        # No public store exposes pairing. The app itself is the
        # only reader — read_call_state() reports "setup" when it
        # opens on the pair-your-phone screen.
        return None, ("pairing can only be read from the Phone "
                      "Link app itself, once it is open")

    def bluetooth_on(self):
        if sys.platform != "win32":
            return False, ("Bluetooth cannot be checked — this "
                           "system is not Windows")
        try:
            import subprocess
            out = subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 "(Get-Service bthserv).Status"],
                capture_output=True, text=True, timeout=15)
            status = str(out.stdout or "").strip().lower()
        except Exception as exc:  # noqa: BLE001
            return None, "could not check Bluetooth (%s)" % exc
        if status == "running":
            # Best-effort signal only: the service can be up
            # while the radio itself is off. The in-app failure
            # line names Bluetooth first if a call still fails.
            return True, "Bluetooth service (bthserv) is running"
        if status == "stopped":
            return False, "Bluetooth service (bthserv) is stopped"
        return None, ("Bluetooth service status unreadable "
                      "(%s)" % (status or "no output"))

    def calls_permission_on(self):
        return None, ("calls permission can only be read from "
                      "the Phone Link app itself, once it is open")

    def messages_permission_on(self):
        # Phase 21 §2: same honest shape as calls — no public
        # store exposes it; the Notifications-tab read is the
        # real gate (a permission prompt or an empty tab refuses
        # there, with the fix named).
        return None, ("messages permission can only be read from "
                      "the Phone Link app itself, once it is open")

    def launch(self):
        if sys.platform != "win32":
            return False, ("Phone Link is a Windows app — this "
                           "system is not Windows")
        try:
            import os
            # aka.ms/PhoneLink redirects to ms-phone:// ; the
            # protocol launch is the documented entry point.
            os.startfile("ms-phone:")  # noqa: S606 — fixed URI
        except Exception as exc:  # noqa: BLE001
            return False, "could not launch Phone Link (%s)" % exc
        return True, "Phone Link launched via ms-phone:"

    def _uia_click(self, name, control_type=""):
        """(True, result) when the UIA click landed, else (False, reason)."""
        # M1 (Mac catch-up): the winreg/ms-phone probes above are
        # sys.platform-guarded, but these UIA methods were not —
        # they degraded only via the routed backend + try/except.
        # Guard them explicitly so every Windows call site in this
        # driver names the Mac refusal up front. The Mac story
        # itself (companion vs refusal) is M2's decision.
        if sys.platform != "win32":
            return False, ("Phone Link is a Windows app — this "
                           "system is not Windows")
        try:
            from .desktop.uia_click import uia_click_control
            result = uia_click_control(
                name, window_title=PHONE_LINK_WINDOW_TITLE,
                control_type=control_type)
        except Exception as exc:  # noqa: BLE001 — UIA unavailable
            return False, "UIA click unavailable (%s)" % exc
        lowered = str(result or "").lower()
        if "0 match" in lowered or "no match" in lowered:
            return False, ("no usable '%s' control in Phone Link "
                           "(%s)" % (name, result))
        return True, str(result)

    def _read_tree(self):
        """The Phone Link UIA tree as text, or "" when unreadable."""
        # M1: same explicit darwin guard as _uia_click (see above).
        if sys.platform != "win32":
            return ""
        try:
            from .desktop.uia_discover import uia_read_tree
            return str(uia_read_tree(
                window_title=PHONE_LINK_WINDOW_TITLE) or "")
        except Exception:  # noqa: BLE001 — tree unreadable
            return ""

    def _click_any(self, names, timeout=None):
        if sys.platform != "win32":
            return False, ("Phone Link is a Windows app - this "
                           "system is not Windows")
        last = (False, "no control tried")
        def probe():
            nonlocal last
            for name in names:
                ok, detail = self._uia_click(name)
                last = (ok, detail)
                if ok:
                    return last
            return None
        result, _attempts = _poll_until(
            probe,
            timeout=self._poll_timeout if timeout is None else timeout,
            interval=self._poll_interval,
            sleep=self._sleep, clock=self._clock)
        if result is not None:
            return result
        return False, (
            "timed out waiting for a usable %s control in "
            "Phone Link (%s)" % (names[0], last[1]))

    def _wait_tree(self, markers, timeout=None):
        def probe():
            tree = _tree_text(self._read_tree())
            if tree and any(m in tree for m in markers):
                return tree
            return None
        result, _attempts = _poll_until(
            probe,
            timeout=self._poll_timeout if timeout is None else timeout,
            interval=self._poll_interval,
            sleep=self._sleep, clock=self._clock)
        return result or ""

    def open_calls(self):
        ok, detail = self._click_any(_CALLS_NAV_NAMES)
        if not ok:
            tree = self._wait_tree(_SETUP_MARKERS, timeout=2.0)
            if any(m in tree for m in _SETUP_MARKERS):
                return False, ("Phone Link opened on its "
                               "pair-your-phone screen - no "
                               "phone is paired")
            return False, detail
        tree = self._wait_tree(
            _SETUP_MARKERS + _PERMISSION_MARKERS
            + ("search", "call"))
        if any(m in tree for m in _SETUP_MARKERS):
            return False, ("Phone Link opened on its pair-your-phone "
                           "screen — no phone is paired")
        if not tree:
            return False, ("Calls was tapped, but Phone Link did "
                           "not settle into a readable Calls tab "
                           "in time - unverified")
        return True, "Calls tab opened"

    def search_and_call(self, number, name):
        tree = _tree_text(self._read_tree())
        if any(m in tree for m in _SETUP_MARKERS):
            return False, ("Phone Link is showing its pair-your-phone "
                           "screen — no phone is paired")
        if any(m in tree for m in _PERMISSION_MARKERS):
            return False, ("Phone Link is asking for calls permission "
                           "— allow it in the app first")
        try:
            from .desktop.uia_type import uia_type_text
            typed = uia_type_text(
                _SEARCH_NAME, number,
                window_title=PHONE_LINK_WINDOW_TITLE)
        except Exception as exc:  # noqa: BLE001
            return False, "could not type the number (%s)" % exc
        if "0 match" in str(typed or "").lower():
            return False, ("no search box in Phone Link's Calls tab "
                           "— the app's layout may have changed")
        ok, detail = self._uia_click(_CALL_BUTTON_NAME)
        if not ok:
            return False, detail
        return True, "Call tapped for %s" % (name or number)

    def read_call_state(self):
        tree = self._read_tree()
        if not tree:
            return {"state": "unknown",
                    "detail": "Phone Link's window could not be read"}
        lowered = _tree_text(tree)
        if any(m in lowered for m in _SETUP_MARKERS):
            return {"state": "setup",
                    "detail": ("Phone Link is showing its "
                               "pair-your-phone screen")}
        if any(m in lowered for m in _PERMISSION_MARKERS):
            return {"state": "permission",
                    "detail": ("Phone Link is showing a calls-"
                               "permission prompt")}
        if any(m in lowered for m in _IN_CALL_MARKERS):
            state = "dialing" if ("calling" in lowered
                                  or "dialing" in lowered
                                  or "ringing" in lowered) else "in_call"
            return {"state": state,
                    "detail": "Phone Link shows an active call"}
        return {"state": "idle",
                "detail": "Phone Link shows no active call"}

    def end_call(self):
        ok, detail = self._click_any(_END_CALL_NAMES)
        if not ok:
            return False, detail
        return True, "End call tapped"

    def open_notifications(self):
        if sys.platform != "win32":
            return False, ("Phone Link is a Windows app - this "
                           "system is not Windows, so phone "
                           "notifications cannot be read here")
        ok, detail = self._click_any(_NOTIFICATIONS_NAV_NAMES)
        if not ok:
            return False, detail
        tree = self._wait_tree(
            _SETUP_MARKERS + ("notification",))
        if any(m in tree for m in _SETUP_MARKERS):
            return False, ("Phone Link opened on its pair-your-phone "
                           "screen — no phone is paired")
        return True, "Notifications tab opened"

    def read_notifications(self):
        tree = self._read_tree()
        if not tree:
            return {"state": "unknown", "items": [],
                    "detail": "Phone Link's window could not be read"}
        lowered = _tree_text(tree)
        if any(m in lowered for m in _SETUP_MARKERS):
            return {"state": "setup", "items": [],
                    "detail": ("Phone Link is showing its "
                               "pair-your-phone screen")}
        items = _parse_notification_tree(tree)
        return {"state": "ok", "items": items,
                "detail": ("%d notification(s) read from the "
                           "Notifications tab" % len(items))}


# ---------------------------------------------------------------------------
# Call flow.
# ---------------------------------------------------------------------------

# Phase 19 item 4 (D3): the owner-spoken disclosure note. VYUK does
# not voice Phone Link calls, so the confirm dialog carries this note
# — the owner is the one who speaks, and is told before dialling to
# say they are calling with VYUK's help if they want the other person
# to know. The note is part of the confirm payload below, not an
# afterthought in the log.
PHONE_LINK_DISCLOSURE_NOTE = (
    "You will be speaking yourself — say you're calling with VYUK's "
    "help if you want them to know.")


def _default_confirm():
    """The confirm gate, lazily — the caller's yes, every time."""
    from .confirm_gate import request_confirmation

    return request_confirmation(
        "phone_link_call",
        {"action": "Place a call through Microsoft Phone Link "
                  "on the user's paired phone",
         # Phase 19 item 4 (D3): the confirm dialog carries the
         # owner-spoken disclosure note — VYUK does not voice this
         # call, so the owner is told before dialling.
         "disclosure": PHONE_LINK_DISCLOSURE_NOTE})


def _default_store():
    from .voice_agent import VoiceAgentStore

    return VoiceAgentStore()


def _format_duration(seconds):
    """Phase 14 (14c): "4 minutes 12 seconds" / "38 seconds" /
    "1 hour 3 minutes" — zero parts omitted, never a bare
    number the owner has to decode."""
    total = max(0, int(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    parts = []
    if hours:
        parts.append("%d hour%s" % (hours, "s" if hours != 1 else ""))
    if minutes:
        parts.append("%d minute%s" % (minutes, "s" if minutes != 1 else ""))
    if secs or not parts:
        parts.append("%d second%s" % (secs, "s" if secs != 1 else ""))
    return " ".join(parts)


def _latest_open_call(store):
    """Phase 14 (14c, D-A49): the handle end/status use — the
    latest un-ended Phone Link record, from the store (the
    session), never a global. None when the store has no such
    row, or no update seam (an old stand-in store)."""
    if store is None:
        return None
    finder = getattr(store, "latest_open_phone_link_call", None)
    if finder is None:
        return None
    try:
        return finder()
    except Exception:  # noqa: BLE001 — a failed lookup is no row
        return None


def _stamp_open_call(store, ended, note):
    """Stamp `ended` (+ a transcript note) on the latest open
    Phone Link record. Returns the stamped row, or None when
    there is no open record / the stamp was refused. Never
    raises — a failed stamp is reported by the caller, never a
    crash."""
    row = _latest_open_call(store)
    if row is None:
        return None
    updater = getattr(store, "update_call_end", None)
    if updater is None:
        return None
    try:
        return updater(row["id"], ended, note=note)
    except Exception:  # noqa: BLE001 — a failed stamp is None
        return None


def _note_call_placed(name, number):
    """Phase 14 (14c, D-A52): the "call placed" undo record, for
    a verified placement only (D-A38). Target facts only — name
    + number, never anything said on the call. Never raises and
    never blocks the call: with no undo store configured (the
    startup gap) the record is simply lost."""
    try:
        from . import undo_completion as _undo7
        _undo7.note_irreversible_change(
            "phone-link-%s" % uuid.uuid4().hex[:12],
            change_class="call placed",
            after={"to": number, "name": name or number})
    except Exception:  # noqa: BLE001 — the call stands; only the
        pass  # undo record is lost


def log_phone_link_call(number, name, started, outcome, store=None,
                       ended=None):
    """One Calls-page record for a Phone Link call, or None.

    Same record shape as the SIP entries (direction "out",
    number, started, ended, outcome, transcript); the
    transcript's first step says plainly that this was a Phone
    Link call on the user's paired phone, and ``agent_id`` is
    None — no voice agent was involved. Never raises: a logging
    failure returns None and the caller says so, instead of
    turning a placed call into a crash.
    """
    transcript = [
        {"step": 0, "kind": "phone-link",
         "detail": ("Call through Microsoft Phone Link on the "
                    "user's paired phone%s"
                    % (" to %s" % name if name else ""))},
        # Phase 19 item 4 (D3): VYUK does not voice Phone Link calls,
        # so the agent cannot speak a disclosure. The rule here is
        # that the confirm dialog told the owner, before dialling,
        # to say they are calling with VYUK's help if they want the
        # other person to know — recorded as owner-spoken, never as
        # a spoken agent disclosure.
        {"step": 1, "kind": "disclosure",
         "detail": ("owner-spoken — VYUK does not voice Phone Link "
                    "calls; the owner was told before dialling")},
        {"step": 2, "kind": "outcome", "detail": outcome},
    ]
    owned = store is None
    try:
        store = store if store is not None else _default_store()
        row = store.record_call("out", number, None, started, ended,
                                outcome, transcript,
                                disclosure="owner-spoken")
    except Exception:  # noqa: BLE001 — logging must not break the call
        return None
    finally:
        if owned and store is not None:
            try:
                store.close()
            except Exception:  # noqa: BLE001
                pass
    return row


def place_phone_link_call(target, driver=None, confirm=None,
                          contacts_loader=None, store=None):
    """Place a Phone Link call. Returns a result dict:

    {"ok", "verified", "message", "name", "number",
     "call_record" (the Calls-page row or None),
     "unknown_checks" (preconditions that could not be read)}.

    Order, always: resolve → preconditions → confirm → launch →
    Calls tab → tap Call → read back the call state → log.
    A refusal at any step stops the flow there: nothing later
    runs, and the message names the fix. ``confirm`` is a
    zero-argument callable returning True only on a clear yes;
    None means the confirm gate. No yes → no call, ever.
    """
    driver = driver if driver is not None else WindowsPhoneLinkDriver()
    name, number, reason = resolve_phone_link_target(
        target, contacts_loader=contacts_loader)
    if reason is not None:
        return {"ok": False, "verified": False,
                "message": "I can't place that call — %s." % reason,
                "name": None, "number": None, "call_record": None,
                "unknown_checks": []}
    checks = check_phone_link_preconditions(driver)
    failed = [c for c in checks if c["status"] == "fail"]
    if failed:
        check = failed[0]
        return {"ok": False, "verified": False,
                "message": ("I can't place that call - the check "
                            "'%s' did not pass. To fix it: %s"
                            % (check["label"], check["fix"])),
                "name": name, "number": number, "call_record": None,
                "unknown_checks": []}
    # Phase 14 (14c, D-A51): one call at a time — a second "call
    # mum" while a call is active refuses BEFORE the confirm
    # (no point confirming a call that will be refused), and the
    # refusal is also the exactly-once guard for a retried place.
    # Only a positive active state refuses; unknown/idle proceeds.
    try:
        _live = driver.read_call_state()
        _live_state = str((_live or {}).get("state") or "")
    except Exception:  # noqa: BLE001 — an unreadable state is not
        _live_state = "unknown"  # an active call
    if _live_state in ("in_call", "dialing", "ringing"):
        return {"ok": False, "verified": False,
                "message": ("You're already on a call — I won't dial "
                            "over it. End the current call first."),
                "name": name, "number": number, "call_record": None,
                "unknown_checks": []}
    unknown = [c["check"] for c in checks if c["status"] == "unknown"]
    # Phase 19 item 5: the rate-limit check runs BEFORE the confirm
    # dialog — a limited call never reaches the dialog.
    from .abuse_guard import check_outbound, record_outbound
    gate = check_outbound("call", name or number)
    if not gate["allowed"]:
        return {"ok": False, "verified": False,
                "message": gate["reason"],
                "name": name, "number": number, "call_record": None,
                "unknown_checks": unknown}
    ask = confirm if confirm is not None else _default_confirm
    try:
        confirmed = bool(ask())
    except Exception:  # noqa: BLE001 — a broken ask denies
        confirmed = False
    if not confirmed:
        return {"ok": False, "verified": False,
                "message": ("No call placed — you didn't confirm "
                            "calling %s." % (name or number)),
                "name": name, "number": number, "call_record": None,
                "unknown_checks": unknown}
    started = time.time()
    ok, detail = driver.launch()
    if not ok:
        return {"ok": False, "verified": False,
                "message": "I couldn't open Phone Link (%s)." % detail,
                "name": name, "number": number, "call_record": None,
                "unknown_checks": unknown}
    ok, detail = driver.open_calls()
    if not ok:
        if "pair" in detail.lower():
            return {"ok": False, "verified": False,
                    "message": ("I can't place that call — no phone "
                                "is paired. To fix it: %s" % _FIX_PAIRED),
                    "name": name, "number": number, "call_record": None,
                    "unknown_checks": unknown}
        return {"ok": False, "verified": False,
                "message": "I couldn't open Phone Link's Calls tab "
                           "(%s)." % detail,
                "name": name, "number": number, "call_record": None,
                "unknown_checks": unknown}
    ok, detail = driver.search_and_call(number, name)
    if not ok:
        if "pair" in detail.lower():
            return {"ok": False, "verified": False,
                    "message": ("I can't place that call — no phone "
                                "is paired. To fix it: %s" % _FIX_PAIRED),
                    "name": name, "number": number, "call_record": None,
                    "unknown_checks": unknown}
        if "permission" in detail.lower():
            return {"ok": False, "verified": False,
                    "message": ("I can't place that call — Phone Link "
                                "needs calls permission. To fix it: %s"
                                % _FIX_CALLS_PERMISSION),
                    "name": name, "number": number, "call_record": None,
                    "unknown_checks": unknown}
        return {"ok": False, "verified": False,
                "message": "I couldn't tap Call in Phone Link "
                           "(%s)." % detail,
                "name": name, "number": number, "call_record": None,
                "unknown_checks": unknown}
    state = driver.read_call_state()
    state_name = str(state.get("state") or "unknown")
    if state_name in ("in_call", "dialing", "ringing"):
        row = log_phone_link_call(number, name, started, "phone-link",
                                  store=store)
        record_outbound("call", name or number)
        # Phase 14 (14c, D-A52): the "call placed" undo record —
        # verified placement only, never the unverified tap below.
        _note_call_placed(name, number)
        return {"ok": True, "verified": True,
                "message": ("Calling %s (%s) on your phone via "
                            "Phone Link. %s" % (name, number,
                                               PHONE_LINK_DISCLOSURE_NOTE)),
                "name": name, "number": number, "call_record": row,
                "disclosure": "owner-spoken",
                "unknown_checks": unknown}
    if state_name == "setup":
        return {"ok": False, "verified": False,
                "message": ("I tapped Call, but Phone Link is showing "
                            "its pair-your-phone screen — no phone is "
                            "paired. To fix it: %s" % _FIX_PAIRED),
                "name": name, "number": number, "call_record": None,
                "unknown_checks": unknown}
    if state_name == "permission":
        return {"ok": False, "verified": False,
                "message": ("I tapped Call, but Phone Link is asking "
                            "for calls permission. To fix it: %s"
                            % _FIX_CALLS_PERMISSION),
                "name": name, "number": number, "call_record": None,
                "unknown_checks": unknown}
    # Idle, or the window unreadable: the tap happened, the
    # proof did not. Say exactly that — never claim "calling".
    row = log_phone_link_call(number, name, started, "unverified",
                              store=store)
    return {"ok": False, "verified": False,
            "message": ("I tapped Call for %s (%s), but I can't "
                        "confirm the call started — check your phone."
                        % (name, number)),
            "name": name, "number": number, "call_record": row,
            "unknown_checks": unknown}


def read_phone_link_status(driver=None, store=None):
    """Current Phone Link state as a plain dict.

    {"app_present", "phone_paired", "bluetooth_on",
     "calls_permission", "call_state", "detail"} — each
    precondition as True/False/None (None = cannot be read from
    outside the app), plus the call state read back from the
    app window. Never raises.

    Phase 14 (14c, D14-2/D-A8): the stamp-on-next-read — when
    the call state reads idle and the store still holds an
    un-ended Phone Link record, the record is stamped `ended`
    with the time it was OBSERVED ended (never a pretended
    precision), and the transcript gains a step saying so. No
    polling loop anywhere: the stamp happens only here, when
    the owner next asks. A failed stamp never changes this
    return.
    """
    driver = driver if driver is not None else WindowsPhoneLinkDriver()
    checks = {c["check"]: (True if c["status"] == "ok" else
                           False if c["status"] == "fail" else None)
              for c in check_phone_link_preconditions(driver)}
    try:
        state = driver.read_call_state()
    except Exception as exc:  # noqa: BLE001
        state = {"state": "unknown", "detail": "read failed (%s)" % exc}
    status = {"app_present": checks.get("app_present"),
              "phone_paired": checks.get("phone_paired"),
              "bluetooth_on": checks.get("bluetooth_on"),
              "calls_permission": checks.get("calls_permission"),
              "call_state": state.get("state"),
              "detail": state.get("detail", "")}
    if str(state.get("state") or "") == "idle":
        try:
            owned = store is None
            store = store if store is not None else _default_store()
            _stamp_open_call(
                store, time.time(),
                "Call ended on the phone itself — observed idle on "
                "status read (the stamp is the observed time, not "
                "the exact hang-up time).")
        except Exception:  # noqa: BLE001 — the stamp never breaks
            pass  # a status read
        finally:
            if owned and store is not None:
                try:
                    store.close()
                except Exception:  # noqa: BLE001
                    pass
    return status


# Wave 4a (W-06): the voice answer for "Am I on a call?".
#
# The name and the duration come from the open Calls record
# (the call VYUK placed — ``_latest_open_call``), never from
# the driver's state alone: the driver reports only in_call /
# dialing / ringing / idle, no who. A call the owner placed on
# the phone itself has no record, so the answer says there IS
# a call and honestly that who is unknown. A status read that
# finds idle stamps the open record ended — that is
# ``read_phone_link_status``'s D14-2 stamp, not this
# function's: this function only speaks what the read found.
# ---------------------------------------------------------------------------

def phone_link_status_message(driver=None, store=None,
                              contacts_loader=None) -> str:
    """The spoken call-status answer: "Yes, with Mum, 12
    minutes" / "No call in progress." Never raises — a failed
    read says so plainly instead of guessing a state."""
    driver = driver if driver is not None else WindowsPhoneLinkDriver()
    owned = store is None
    try:
        store = store if store is not None else _default_store()
        status = read_phone_link_status(driver=driver, store=store)
        state = str(status.get("call_state") or "unknown")
        if status.get("app_present") is False:
            if sys.platform == "darwin":
                # D-CATCH-2: no Microsoft Store install exists on
                # macOS — name the reason, not a fix that can't run.
                return ("Phone Link is a Windows-only app — "
                        "Microsoft doesn't make it for Mac, so "
                        "there's no Phone Link call state to read "
                        "on this Mac.")
            return ("Phone Link isn't installed on this PC. To fix "
                    "it: %s" % _FIX_APP)
        if state == "setup" or status.get("phone_paired") is False:
            return ("Phone Link is showing its pair-your-phone "
                    "screen — no phone is paired. To fix it: %s"
                    % _FIX_PAIRED)
        if (state == "permission"
                or status.get("calls_permission") is False):
            return ("Phone Link is asking for calls permission. "
                    "To fix it: %s" % _FIX_CALLS_PERMISSION)
        if state in ("in_call", "dialing", "ringing"):
            row = _latest_open_call(store)
            who = None
            duration = None
            if row is not None:
                number = row.get("number")
                who = (_name_for_number(number, contacts_loader)
                       if number else None) or number
                try:
                    started = float(row.get("started") or 0)
                except (TypeError, ValueError):
                    started = 0
                if started:
                    duration = max(0.0, time.time() - started)
            if state == "dialing":
                return ("Dialling%s — still ringing."
                        % (" " + who if who else ""))
            if state == "ringing":
                return ("Ringing%s."
                        % (" " + who if who else ""))
            if who is not None and duration is not None:
                return ("Yes, with %s, %s."
                        % (who, _format_duration(duration)))
            if who is not None:
                return "Yes, with %s." % who
            return ("Yes, you're on a call. I don't know who with "
                    "— the call wasn't placed through VYUK, so "
                    "there's no record of it.")
        if state == "idle":
            return "No call in progress."
        return ("I couldn't read the call state — check Phone "
                "Link. (%s)" % (status.get("detail") or "unknown"))
    except Exception as exc:  # noqa: BLE001 — a failed read is a sentence
        return ("I couldn't read the call state (%s) — check "
                "Phone Link." % exc)
    finally:
        if owned and store is not None:
            try:
                store.close()
            except Exception:  # noqa: BLE001
                pass


def end_phone_link_call(driver=None, store=None):
    """End the current Phone Link call, verifying it ended.

    Returns {"ok", "verified", "message", "call_record",
    "duration_seconds"}. "verified" is True only when a
    read-back afterwards shows no active call. Phase 14 (14c):
    the Calls-page record for the call is stamped `ended` (the
    store's update seam) — no second record is invented — and
    the message names the duration from the stamped record.
    A call ended on the phone itself is stamped by the next
    status read instead (D14-2), not here.
    """
    driver = driver if driver is not None else WindowsPhoneLinkDriver()
    # Phase 14 (14c, D-A51): no active call, nothing to end —
    # refuse before tapping. Only a positive idle refuses; an
    # unreadable state still taps End and lets the read-back
    # decide.
    try:
        _before = driver.read_call_state()
        _before_state = str((_before or {}).get("state") or "")
    except Exception:  # noqa: BLE001 — an unreadable state is not
        _before_state = "unknown"  # a refusal
    if _before_state == "idle":
        return {"ok": False, "verified": False,
                "message": ("No active call to end — Phone Link "
                            "shows no call in progress."),
                "call_record": None, "duration_seconds": None}
    ok, detail = driver.end_call()
    if not ok:
        return {"ok": False, "verified": False,
                "message": "I couldn't end the call (%s)." % detail,
                "call_record": None, "duration_seconds": None}
    try:
        state = driver.read_call_state()
    except Exception as exc:  # noqa: BLE001
        state = {"state": "unknown", "detail": "read failed (%s)" % exc}
    if str(state.get("state") or "") in ("idle",):
        ended = time.time()
        stamped = None
        try:
            owned = store is None
            store = store if store is not None else _default_store()
            stamped = _stamp_open_call(
                store, ended,
                "Call ended through VYUK — End tapped in Phone "
                "Link, verified idle afterwards.")
        except Exception:  # noqa: BLE001 — the stamp never turns
            stamped = None  # an ended call into a failure
        finally:
            if owned and store is not None:
                try:
                    store.close()
                except Exception:  # noqa: BLE001
                    pass
        if stamped is not None:
            duration = max(0.0, float(stamped.get("ended") or ended)
                           - float(stamped.get("started") or ended))
            return {"ok": True, "verified": True,
                    "message": ("Call ended — %s."
                                % _format_duration(duration)),
                    "call_record": stamped,
                    "duration_seconds": duration}
        return {"ok": True, "verified": True,
                "message": ("Call ended — Phone Link shows no active "
                            "call. (The Calls record could not be "
                            "stamped.)"),
                "call_record": None, "duration_seconds": None}
    if str(state.get("state") or "") == "unknown":
        return {"ok": True, "verified": False,
                "message": ("I tapped End call, but I can't confirm "
                            "the call ended — check your phone."),
                "call_record": None, "duration_seconds": None}
    return {"ok": True, "verified": False,
            "message": ("I tapped End call, but Phone Link still "
                        "shows an active call — check your phone."),
            "call_record": None, "duration_seconds": None}


# ---------------------------------------------------------------------------
# Funnel tool (Wave 3 load-bearing fix-up, 2026-12-05).
# ---------------------------------------------------------------------------

#: Test/field seam: injectable providers for the funnel tool
#: handler. Production leaves this empty (real driver, real
#: contacts store, real call store). Tests set "driver",
#: "store", "contacts_loader".
_PHONE_LINK_INJECT: dict = {}


def phone_link_call_tool(target: str) -> str:
    """Funnel handler for ``phone_link_call``: place the call
    through the existing seam, with the funnel's confirm gate
    already asked — so the seam is called with
    ``confirm=lambda: True``, the typed GUI path's established
    pattern (``gui/window_session_typed._on_phone_link_completed``).
    The message is the answer, success or refusal: a refusal
    names the fix, never a bare failure.
    """
    result = place_phone_link_call(
        target, confirm=lambda: True,
        driver=_PHONE_LINK_INJECT.get("driver"),
        contacts_loader=_PHONE_LINK_INJECT.get("contacts_loader"),
        store=_PHONE_LINK_INJECT.get("store"))
    return str(result.get("message") or "")


def phone_link_status_tool() -> str:
    """Funnel handler for ``phone_link_status`` (Wave 4a, W-06):
    "Am I on a call?" — the status read, spoken. A read, never
    a placement: no confirm gate, and the answer names who and
    how long only when the open Calls record proves both."""
    return phone_link_status_message(
        driver=_PHONE_LINK_INJECT.get("driver"),
        store=_PHONE_LINK_INJECT.get("store"),
        contacts_loader=_PHONE_LINK_INJECT.get("contacts_loader"))


# Phase 16 (16e) — PC and phone as one.
#
# Three sub-features, each with its honest ceiling (plan §5c):
# find_my_phone (last LAN sighting + Bluetooth range + ring — NO
# GPS/live location, VYUK has none and will not invent one),
# ring_my_phone (a call to the owner's own number through Phone
# Link, confirm every time), phone_notifications (the
# Notifications tab read by UIA, bodies withheld until "read
# it"). Phase 8's field-check status (R-16-DEP-4): the GUI
# call path is UNVERIFIED on real Windows (gate entry
# 14c-call-person is still KNOWN-GAP) — these designs inherit
# that blocker. Every function below refuses honestly when the
# driver cannot prove the state, and never claims a ring, a
# sighting, or a location it did not verify.
# ---------------------------------------------------------------------------

_FIND_MY_GOOGLE_URL = "https://www.google.com/android/find"
_FIND_MY_APPLE_URL = "https://www.icloud.com/find"
_NOTIFICATIONS_SEEN_NAME = "phone_notifications_seen.json"
_NOTIFICATIONS_SEEN_CAP = 50
_MY_NUMBER_CATEGORY = "general"
_MY_NUMBER_KEY = "my phone number"


def _notifications_seen_path(data_dir=None):
    from pathlib import Path as _Path

    from .config import DATA_DIR as _DD

    return _Path(str(data_dir or _DD)) / _NOTIFICATIONS_SEEN_NAME


def _notification_id(item: dict) -> str:
    import hashlib

    raw = "|".join((str(item.get("app") or ""),
                    str(item.get("sender") or ""),
                    str(item.get("body") or ""),
                    str(item.get("time") or "")))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _load_seen_ids(data_dir=None) -> set:
    import json

    try:
        with open(_notifications_seen_path(data_dir), "rb") as handle:
            blob = handle.read(65537)
        if len(blob) > 65536:
            return set()
        raw = json.loads(blob.decode("utf-8"))
        if isinstance(raw, list):
            kept = [x for x in raw[:5000] if isinstance(x, str)
                    and len(x) == 16
                    and all(c in "0123456789abcdef" for c in x)]
            return set(kept[-_NOTIFICATIONS_SEEN_CAP:])
    except Exception:
        pass
    return set()


def _save_seen_ids(seen: set, data_dir=None) -> None:
    import json

    try:
        path = _notifications_seen_path(data_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            try:
                with open(path, "rb") as handle:
                    blob = handle.read(65537)
                usable = len(blob) <= 65536 and isinstance(
                    json.loads(blob.decode("utf-8")), list)
            except Exception:
                usable = False
            if not usable:
                import datetime as _dt
                import os as _os
                stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
                target = path.with_name(f"{path.name}.corrupt-{stamp}")
                n = 2
                while target.exists():
                    target = path.with_name(
                        f"{path.name}.corrupt-{stamp}-{n}")
                    n += 1
                _os.replace(path, target)
        kept = sorted(seen)[-_NOTIFICATIONS_SEEN_CAP:]
        from . import store_base

        store_base.atomic_write(path, json.dumps(kept, indent=2))
    except Exception:  # noqa: BLE001 — seen state is best-effort
        pass


def read_phone_notifications(driver=None, *, data_dir=None):
    """Read the phone's notifications through Phone Link.

    Returns {"ok", "items", "new", "detail"} — items are
    {app, sender, body, time} in tab order, "new" the ones not
    seen before. The seen state holds ids (hashes) only — bodies
    are never written anywhere: not the timeline, not the
    ledger, not the seen file. Never raises: a closed or
    unpaired Phone Link refuses with the fix named, never an
    empty list pretending there is nothing new."""
    try:
        driver = driver if driver is not None else WindowsPhoneLinkDriver()
        ok, detail = driver.open_notifications()
        if not ok:
            return {"ok": False, "items": [], "new": [],
                    "detail": str(detail or "").strip() or
                    "Phone Link notifications could not be opened"}
        result = driver.read_notifications()
        if not isinstance(result, dict) or \
                str(result.get("state") or "") != "ok":
            detail = ""
            if isinstance(result, dict):
                detail = str(result.get("detail") or "").strip()
            return {"ok": False, "items": [], "new": [],
                    "detail": detail or
                    "Phone Link notifications could not be read"}
        items = list(result.get("items") or [])
        seen = _load_seen_ids(data_dir)
        new = [it for it in items if _notification_id(it) not in seen]
        _save_seen_ids(seen | {_notification_id(it) for it in items},
                       data_dir)
        return {"ok": True, "items": items, "new": new,
                "detail": str(result.get("detail") or "")}
    except Exception as exc:
        return {"ok": False, "items": [], "new": [],
                "detail": "Phone Link notifications could not be "
                          "read (%s)" % (str(exc).strip() or
                                         type(exc).__name__)}


def _ago_text(seconds: float) -> str:
    seconds = max(0.0, float(seconds or 0))
    if seconds < 60:
        return "just now"
    minutes = int(seconds // 60)
    if minutes < 60:
        return "%d minute%s ago" % (minutes, "" if minutes == 1 else "s")
    hours = minutes // 60
    if hours < 24:
        return "%d hour%s ago" % (hours, "" if hours == 1 else "s")
    days = hours // 24
    return "%d day%s ago" % (days, "" if days == 1 else "s")


def find_my_phone(driver=None, companion_session=None, *, now=None):
    """Where's my phone — three answers, in order of confidence
    (plan §5c D1). (a) Last LAN sighting: the companion's token
    last_seen. (b) Bluetooth range: Phone Link paired + Bluetooth
    on (best-effort, named as such). (c) Ring it / Find My
    handoff, in the message. Never a room, never a map pin, never
    GPS — VYUK has no location source. Returns {"ok", "message",
    "last_seen_s", "bluetooth", "find_my_url", "phone_kind"}.
    Never raises."""
    now = now if now is not None else time.time()
    last_seen_s = None
    try:
        if companion_session is None:
            from .companion import get_session as _get_session

            companion_session = _get_session()
        if companion_session is not None \
                and companion_session.is_running():
            last_seen_s = companion_session.last_seen()
    except Exception:  # noqa: BLE001 — no companion sighting
        last_seen_s = None
    paired = None
    bluetooth = None
    phone_name = ""
    try:
        driver = driver if driver is not None else WindowsPhoneLinkDriver()
        checks = {c["check"]: c["status"]
                  for c in check_phone_link_preconditions(driver)}
        paired = checks.get("phone_paired") == "ok"
        bluetooth = checks.get("bluetooth_on") == "ok"
        # The phone's kind comes from the paired phone's NAME —
        # only when a phone IS paired; an unpaired phone's detail
        # is a reason, not a name, and must never pick the
        # service (an unpaired phone defaults to Google).
        _ok, detail = driver.phone_paired()
        phone_name = str(detail or "") if paired else ""
    except Exception:  # noqa: BLE001 — unreadable: unknown
        pass
    clauses: list[str] = []
    if last_seen_s is not None:
        clauses.append("your phone was connected to the laptop %s"
                       % _ago_text(now - float(last_seen_s)))
    nearby = paired and bluetooth
    if nearby:
        clauses.append("your phone is paired and in Bluetooth range "
                       "— it's nearby")
    if clauses:
        return {"ok": True,
                "message": ("I can see your phone: %s. That's a "
                            "sighting, not a location — I don't track "
                            "where it is, only when I last saw it."
                            % "; ".join(clauses)),
                "last_seen_s": last_seen_s,
                "bluetooth": bool(bluetooth),
                "find_my_url": None,
                "phone_kind": None}
    # Nothing can see it nearby. A paired phone still names its
    # kind (its NAME is known from Phone Link), so the handoff
    # picks the right service; an unpaired phone's kind is
    # unknown and defaults to Google.
    kind = "apple" if "iphone" in phone_name.lower() else "google"
    url = _FIND_MY_APPLE_URL if kind == "apple" else _FIND_MY_GOOGLE_URL
    service = "Apple Find My" if kind == "apple" \
        else "Google Find My Device"
    prefix = ""
    if paired:
        prefix = ("Your phone was paired with Phone Link, but I "
                  "can't confirm Bluetooth is on, so I can't say "
                  "it's nearby. ")
    return {"ok": False,
            "message": ("%sI can't see your phone from here — it's "
                        "not on the laptop's Wi-Fi and not in "
                        "Bluetooth range. %s is the page that can "
                        "locate it — say 'open it' and I'll open it "
                        "in your browser; you'll need to sign in "
                        "there, and I never ask for those "
                        "credentials."
                        % (prefix, service)),
            "last_seen_s": None,
            "bluetooth": False,
            "find_my_url": url,
            "phone_kind": kind}


def ring_my_phone(number: str = "", driver=None, confirm=None,
                  contacts_loader=None, store=None):
    """Ring the owner's own phone: a Phone Link call to the
    owner's number (plan §5c D2, ruling R-16-7).

    The number is asked once and remembered as a fact
    ("general" / "my phone number"); a number given here is
    remembered too. With no number known, the result asks for
    it (needs_number) instead of guessing. ``confirm`` is the
    caller's yes: None means place_phone_link_call's own
    confirm gate; the funnel tool passes ``lambda: True``
    because the funnel's T2 gate already got the yes — one
    confirm per ring, never two, never an always-allow.
    Verification is the same tree read-back as any Phone Link
    call. Returns place_phone_link_call's dict plus
    "needs_number". Never raises."""
    number = (number or "").strip()
    if number:
        if not _looks_like_number(number):
            return {"ok": False, "verified": False,
                    "needs_number": True,
                    "message": ("That doesn't look like a phone "
                                "number — what's your number, digits "
                                "only?"),
                    "name": None, "number": None,
                    "call_record": None, "unknown_checks": []}
        try:
            from .memory.memory import memory_store as _store

            _store.save_fact(_MY_NUMBER_CATEGORY, _MY_NUMBER_KEY,
                             number, source="user")
        except Exception:  # noqa: BLE001 — the call matters more
            pass  # than the memory
    else:
        try:
            from .memory.memory import memory_store as _store

            fact = _store.get_fact(_MY_NUMBER_CATEGORY, _MY_NUMBER_KEY)
            number = str((fact or {}).get("value") or "").strip()
        except Exception:  # noqa: BLE001 — no fact: ask
            number = ""
        if not number:
            return {"ok": False, "verified": False,
                    "needs_number": True,
                    "message": ("I don't know your number yet — "
                                "what's your number? I'll remember it "
                                "so I can ring your phone."),
                    "name": None, "number": None,
                    "call_record": None, "unknown_checks": []}
    result = place_phone_link_call(
        number, driver=driver, confirm=confirm,
        contacts_loader=contacts_loader, store=store)
    result["needs_number"] = False
    return result


# --- Funnel handlers (16e) -------------------------------------------

def _tool_find_my_phone() -> str:
    """Funnel handler for find_my_phone (Phase 16, 16e):
    "Where's my phone?" — read-only."""
    return find_my_phone()["message"]


def _tool_ring_my_phone(number: str = "") -> str:
    """Funnel handler for ring_my_phone (Phase 16, 16e): "Ring my
    phone." The funnel's T2 gate already got the yes, so the
    library call receives it (confirm=lambda: True) — one
    confirm per ring, never two."""
    result = ring_my_phone(number, confirm=lambda: True)
    return result["message"]


def _tool_phone_notifications(action: str = "", index: str = "") -> str:
    """Funnel handler for phone_notifications (Phase 16, 16e):
    "What are my notifications?" / "read it". List shows sender
    + app only — bodies are withheld until an explicit read
    (R-16-4). Read shows one body in full. Read-only; bodies
    are never stored."""
    act = (action or "list").strip().lower()
    if act not in ("list", "read"):
        return ("Say 'list' to hear your notifications, or 'read it' "
                "to hear one in full.")
    result = read_phone_notifications()
    if not result.get("ok"):
        return ("I couldn't read your notifications (%s)."
                % result.get("detail", ""))
    items = result.get("items") or []
    if not items:
        return "No notifications on your phone right now."
    if act == "list":
        lines = []
        for i, item in enumerate(items[:5]):
            who = str(item.get("sender") or item.get("app") or "unknown")
            app = str(item.get("app") or "")
            lines.append("%d. %s%s" % (
                i + 1, who,
                (" (%s)" % app) if app and app != who else ""))
        tail = ""
        if len(items) > 5:
            tail = " (%d more.)" % (len(items) - 5)
        return ("You have %d notification(s):\n%s%s\nSay 'read it' "
                "and I'll read one in full — I never speak the body "
                "until you ask."
                % (len(items), "\n".join(lines), tail))
    try:
        idx = int(str(index or "0").strip() or "0")
    except ValueError:
        idx = 0
    if idx < 0 or idx >= len(items):
        return ("There are %d notification(s) — say which one, 1 to "
                "%d." % (len(items), len(items)))
    item = items[idx]
    app = str(item.get("app") or "")
    sender = str(item.get("sender") or "")
    body = str(item.get("body") or "")
    when = str(item.get("time") or "")
    head = "%s from %s" % (app or "Notification",
                           sender or "unknown sender")
    if when:
        head += " (%s)" % when
    if body:
        return "%s: %s" % (head, body)
    return "%s (no body text)." % head


def register_all(registry) -> None:
    """Register the Phone Link voice tools on a ToolRegistry-like
    object: phone_link_call (Wave 3 load-bearing fix-up — call a
    person, confirm-gated every time) + phone_link_status (Wave
    4a, W-06 — "am I on a call?", a read the deterministic voice
    matcher routes through the funnel, same shape as the call
    turn) + the Phase 16 (16e) PC+phone tools find_my_phone
    (read), ring_my_phone (T2) and phone_notifications (read).
    The end-call read stays behind the deterministic voice
    matcher (``try_live_phone_link_turn``) and the GUI —
    registering it would leave it uncovered by the voice-wiring
    inventory.
    """
    registry.register(
        name="phone_link_call",
        description=("Call a person on your phone through Microsoft "
                     "Phone Link — say \"call mum\" or \"call Priya on "
                     "my phone\". The call is confirm-gated every "
                     "time; the contact must have a phone number "
                     "saved first. The owner speaks themselves on "
                     "the call. Never spends money beyond the call "
                     "itself."),
        parameters={
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "description": ("The person to call (contact "
                                    "name) or a phone number."),
                },
            },
            "required": ["target"],
        },
        handler=phone_link_call_tool,
    )
    registry.register(
        name="phone_link_status",
        description=("Am I on a call? Reads the current Phone Link "
                     "call state and answers it: \"Yes, with Mum, "
                     "12 minutes\" when a call VYUK placed is "
                     "active, \"No call in progress\" when idle. "
                     "The who and the duration come from the open "
                     "Calls record — a call placed on the phone "
                     "itself is reported as active with no name. "
                     "Read-only. Use when the user asks whether "
                     "they are on a call, or who they are talking "
                     "to."),
        parameters={
            "type": "object",
            "properties": {},
            "required": [],
        },
        handler=phone_link_status_tool,
    )
    registry.register(
        name="find_my_phone",
        description=(
            "Where's my phone? Answers from what VYUK can actually "
            "see: the last time the companion saw the phone on the "
            "laptop's Wi-Fi, and whether Phone Link reports it "
            "paired and in Bluetooth range. Never a room, never a "
            "map pin, never GPS — VYUK has no location source. "
            "When nothing can see it, the answer names Google Find "
            "My Device (or Apple Find My for an iPhone) as the page "
            "that can locate it. Read-only."),
        parameters={
            "type": "object",
            "properties": {},
            "required": [],
        },
        handler=_tool_find_my_phone,
    )
    registry.register(
        name="ring_my_phone",
        description=(
            "Ring my phone: call the owner's own number through "
            "Microsoft Phone Link, so the phone rings. The number "
            "is asked once and remembered; give it as 'number' the "
            "first time. Asks first, every time — no always-allow. "
            "Verified by reading Phone Link's call state back. Use "
            "when the user asks to ring or call their own phone."),
        parameters={
            "type": "object",
            "properties": {
                "number": {
                    "type": "string",
                    "description": (
                        "The owner's own phone number, only the "
                        "first time (it is remembered after that)")},
            },
            "required": [],
        },
        handler=_tool_ring_my_phone,
    )
    registry.register(
        name="phone_notifications",
        description=(
            "Phone notifications on the PC: list shows sender + app "
            "only (bodies withheld), read shows one notification in "
            "full. Read the phone's Notifications tab through "
            "Phone Link — the app must be open and the phone "
            "paired, or the answer says so. Use when the user asks "
            "what their notifications are, or says 'read it'."),
        parameters={
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "description": (
                        "One of: 'list' (sender + app only), 'read' "
                        "(one notification in full)")},
                "index": {
                    "type": "string",
                    "description": (
                        "Which notification to read, 0-based "
                        "(default 0, the first shown)")},
            },
            "required": ["action"],
        },
        handler=_tool_phone_notifications,
    )
