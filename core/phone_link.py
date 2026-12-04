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
involved — the transcript's first step says "Phone Link"),
and there is NO update seam on the store, so ``end_call``
cannot stamp ``ended`` on the start record; the Calls page
shows the start time and the outcome, and the end is a
separate honest line, not a rewritten record.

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


def matches_phone_link_call(text: str):
    """Target of a typed "call X on my phone" turn, or None.

    Accepts "call Priya on my phone", "call +91 … via Phone
    Link", "phone link call Mum". A bare "call Priya" does NOT
    match — without "on my phone" / "Phone Link" the turn is
    not a Phone Link call (it could be the SIP voice agent),
    so it falls through to the normal path unchanged.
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
        # actually says Phone Link; a bare "call X" must not.
        if text.strip().lower().startswith("phone link"):
            return target or None
        return None
    return None


def matches_end_phone_link_call(text: str) -> bool:
    """True for a typed "end the call" / "hang up" turn."""
    if not isinstance(text, str):
        return False
    return _END_RE.match(text) is not None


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
    if raw is None:
        return None
    text = re.sub(r"[\s\-().]", "", str(raw).strip())
    if text.startswith("+"):
        text = text[1:]
    if not text.isdigit():
        return None
    if not 7 <= len(text) <= 15:
        return None
    return text


def _looks_like_number(raw) -> bool:
    text = str(raw or "").strip()
    if not text:
        return False
    return _normalize_number(text) is not None


def _phone_from_detail(detail: str):
    """The phone number in one contact detail, or None."""
    text = str(detail or "").strip()
    if not text:
        return None
    if text.lower().startswith("phone:"):
        text = text[len("phone:"):].strip()
    return _normalize_number(text)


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
    persons: dict[str, str] = {}
    for person, _detail in cards:
        key = person.strip().casefold()
        if key:
            persons.setdefault(key, person.strip())
    if given.casefold() not in persons:
        return None, None, (
            "no contact called '%s' — save their number first "
            "with contact_card" % given)
    name = persons[given.casefold()]
    numbers: dict[str, str] = {}
    for person, detail in cards:
        if person.strip().casefold() != given.casefold():
            continue
        number = _phone_from_detail(detail)
        if number is not None:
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


def check_phone_link_preconditions(driver=None):
    """All four precondition checks, in order, as dicts.

    Never raises: a check that itself errors reports "unknown"
    with the error as its detail, so a broken probe can never
    pass a call it did not verify.
    """
    driver = driver if driver is not None else WindowsPhoneLinkDriver()
    checks = []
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

    def launch(self):
        """(True, detail) when the app was launched, else (False, reason)."""
        return False, "this driver cannot launch Phone Link"

    def open_calls(self):
        """(True, detail) when the Calls tab is open, else (False, reason)."""
        return False, "this driver cannot open the Calls tab"

    def search_and_call(self, number, name):
        """(True, detail) when Call was tapped for the number."""
        return False, "this driver cannot place a call"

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


class WindowsPhoneLinkDriver(PhoneLinkDriver):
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
        try:
            from .desktop.uia_discover import uia_read_tree
            return str(uia_read_tree(
                window_title=PHONE_LINK_WINDOW_TITLE) or "")
        except Exception:  # noqa: BLE001 — tree unreadable
            return ""

    def open_calls(self):
        ok, detail = self._uia_click(_CALLS_NAV_NAME)
        if not ok:
            return False, detail
        tree = _tree_text(self._read_tree())
        if any(m in tree for m in _SETUP_MARKERS):
            return False, ("Phone Link opened on its pair-your-phone "
                           "screen — no phone is paired")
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
        ok, detail = self._uia_click(_END_CALL_NAME)
        if not ok:
            return False, detail
        return True, "End call tapped"


# ---------------------------------------------------------------------------
# Call flow.
# ---------------------------------------------------------------------------

def _default_confirm():
    """The confirm gate, lazily — the caller's yes, every time."""
    from .confirm_gate import request_confirmation

    return request_confirmation(
        "phone_link_call",
        {"action": "Place a call through Microsoft Phone Link "
                  "on the user's paired phone"})


def _default_store():
    from .voice_agent import VoiceAgentStore

    return VoiceAgentStore()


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
        {"step": 1, "kind": "outcome", "detail": outcome},
    ]
    owned = store is None
    try:
        store = store if store is not None else _default_store()
        row = store.record_call("out", number, None, started, ended,
                                outcome, transcript)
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
                "message": ("I can't place that call — %s. To fix "
                            "it: %s" % (check["label"].lower(), check["fix"])),
                "name": name, "number": number, "call_record": None,
                "unknown_checks": []}
    unknown = [c["check"] for c in checks if c["status"] == "unknown"]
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
        return {"ok": True, "verified": True,
                "message": ("Calling %s (%s) on your phone via "
                            "Phone Link." % (name, number)),
                "name": name, "number": number, "call_record": row,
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


def read_phone_link_status(driver=None):
    """Current Phone Link state as a plain dict.

    {"app_present", "phone_paired", "bluetooth_on",
     "calls_permission", "call_state", "detail"} — each
    precondition as True/False/None (None = cannot be read from
    outside the app), plus the call state read back from the
    app window. Never raises.
    """
    driver = driver if driver is not None else WindowsPhoneLinkDriver()
    checks = {c["check"]: (True if c["status"] == "ok" else
                           False if c["status"] == "fail" else None)
              for c in check_phone_link_preconditions(driver)}
    try:
        state = driver.read_call_state()
    except Exception as exc:  # noqa: BLE001
        state = {"state": "unknown", "detail": "read failed (%s)" % exc}
    return {"app_present": checks.get("app_present"),
            "phone_paired": checks.get("phone_paired"),
            "bluetooth_on": checks.get("bluetooth_on"),
            "calls_permission": checks.get("calls_permission"),
            "call_state": state.get("state"),
            "detail": state.get("detail", "")}


def end_phone_link_call(driver=None):
    """End the current Phone Link call, verifying it ended.

    Returns {"ok", "verified", "message"}. "verified" is True
    only when a read-back afterwards shows no active call.
    Note the store gap, stated here and in the plan: the
    Calls-page record for the call keeps its start time and
    outcome — ``VoiceAgentStore`` has no update seam, so there
    is no honest way to stamp ``ended`` on it afterwards, and
    this function does not invent a second record.
    """
    driver = driver if driver is not None else WindowsPhoneLinkDriver()
    ok, detail = driver.end_call()
    if not ok:
        return {"ok": False, "verified": False,
                "message": "I couldn't end the call (%s)." % detail}
    try:
        state = driver.read_call_state()
    except Exception as exc:  # noqa: BLE001
        state = {"state": "unknown", "detail": "read failed (%s)" % exc}
    if str(state.get("state") or "") in ("idle",):
        return {"ok": True, "verified": True,
                "message": "Call ended — Phone Link shows no active call."}
    if str(state.get("state") or "") == "unknown":
        return {"ok": True, "verified": False,
                "message": ("I tapped End call, but I can't confirm "
                            "the call ended — check your phone.")}
    return {"ok": True, "verified": False,
            "message": ("I tapped End call, but Phone Link still "
                        "shows an active call — check your phone.")}
