"""Extension just-in-time guidance (installer Phase 4, slice C).

When a browser command runs without the extension, the failure
must name the fix and offer the guided one-tap connect — not a
dead end. This module is the guidance half of that: it classifies
what the extension probe can actually tell apart, and builds the
user-facing words for each state. The wiring half is the pause
reason in ``core/click_anywhere_tool.py`` (``resolve_route`` /
``resolve_default_route``), which appends this guidance when the
extension route is the dead one.

What the code can and cannot tell apart (verified from
``core/browser/extension_route.py:extension_probe`` — the probe
returns only ``(available, reason)``, and no code anywhere in the
tree reads the browser's extension state: zero hits for
``extensions.settings`` / a browser Preferences read in ``core/``
or ``gui/``):

* DISTINGUISHABLE — the VYUK side of the link. The channel is
  not running, the rendezvous file is missing/unreadable, or the
  host process recorded in it is dead. All three are VYUK-side
  failures with a VYUK-side fix (tap Connect, restart VYUK).
* DISTINGUISHABLE — no handshake. The channel is up and the
  host is alive, but the add-on has never handshaken. That is
  ONE state in code.
* NOT DISTINGUISHABLE — inside "no handshake": missing vs
  disabled vs installed in a different browser profile. A
  missing add-on, a switched-off add-on and an add-on living in
  another profile all present identically: silence. The
  handshake is the only signal and a silent add-on sends
  nothing, so this module says exactly that instead of guessing
  which of the three it is. A store listing kills only the
  *sideload* disable reason (a user can still switch the add-on
  off by hand, and policy can block it), and no listing is
  published yet (``browser_extension/extension_ids.json``:
  chrome/edge null; ``browser_extension/store/README.md``:
  "Prepared, not submitted") — so the guidance never claims the
  store page is a working install today. The store readiness is
  read live from the shipped ids, so the sentence updates itself
  the day a listing publishes instead of going stale.

The normal case (owner correction, 2026-12-07): the add-on is
NOT something the user installs beforehand. It ships inside the
installer (``browser_extension/`` files + Chrome/Edge
native-messaging registry keys) and onboarding connects it, so
by the time a browser command runs the browser is already
VYUK's. The real hole is narrower — Chrome can DISABLE a
sideloaded (non-store) add-on, and only then can VYUK merely
open URLs. So the guidance is built around that: the one-tap
connect re-registers the link and re-checks (the guided action
that exists in code: ``gui/browser_connect_widget.py``
``_connect_extension_flow`` — host + channel + probe, then the
store page, then "Check again"), and the manual fallback is for
the disabled case only — switch the add-on back on in the
browser's extensions page, then Check again. No new install
mechanism is invented here: there is no load-unpacked path in
code, and the store page the tap opens is a search page for
Chrome until the listing publishes.

The way back is the pause itself: the goal waits paused
(``_paused``, status "paused", ``what_to_do`` is the
"say 'resume'" line) — the guidance always ends by naming
'resume', so the error is never a dead end.

Shape (mirrors ``core/permission_jit_ask.py``): stdlib-only,
never raises, no GUI import — the funnel/tool layer can consult
it without import cycles, and the GUI handler is the existing
"Connect my browser" button, not a new dialog.
"""

# States ``classify_from_probe`` returns.
STATE_LIVE = "live"
STATE_LINK_DOWN = "link_down"      # VYUK-side: channel / rendezvous
STATE_HOST_GONE = "host_gone"      # VYUK-side: recorded host pid dead
STATE_NOT_CONNECTED = "not_connected"  # channel up, no handshake
STATE_UNKNOWN = "unknown"          # probe failed / no probe / anything else

STATES = frozenset((STATE_LIVE, STATE_LINK_DOWN, STATE_HOST_GONE,
                    STATE_NOT_CONNECTED, STATE_UNKNOWN))

#: The browser's own extensions page, per browser — the manual
#: step for the disabled-add-on case. Firefox is about:addons;
#: Chrome/Edge are chrome:// / edge://extensions.
EXTENSIONS_PAGE = {
    "chrome": "chrome://extensions",
    "edge": "edge://extensions",
    "firefox": "about:addons",
}

#: The one-tap action that exists in code (the
#: BrowserConnectWidget "Connect my browser" button).
CONNECT_ACTION = "Connect my browser"

#: The way back to what the user was doing (the pause's own
#: "say 'resume'" line, restated in the guidance so the reason
#: reads whole on its own).
_RESUME_LINE = ("Once it's connected again, say 'resume' — the "
                "goal waits paused, nothing was done.")


def extensions_page(browser="chrome") -> str:
    """The browser's extensions page for ``browser``."""
    return EXTENSIONS_PAGE.get(str(browser or "chrome").lower(),
                               "chrome://extensions")


def store_install_ready(browser="chrome"):
    """True when the store listing for ``browser`` is published
    enough that the store page the connect tap opens can install
    the add-on: a store-assigned id is configured in
    ``browser_extension/extension_ids.json`` (Chrome/Edge). The
    Firefox gecko id is known before submission, so it never
    proves an AMO listing exists. An unreadable config reads
    as not ready, never as ready. Never raises."""
    browser = str(browser or "chrome").lower()
    if browser not in ("chrome", "edge"):
        return False
    try:
        from .extension_ids import load_store_ids
        ids = load_store_ids()
    except Exception:  # noqa: BLE001 — unreadable: not ready
        return False
    if not isinstance(ids, dict):
        return False
    return bool(ids.get(browser))


def classify_from_probe(available, reason) -> str:
    """Classify an ``extension_probe`` result into a state.

    ``available`` True is live, whatever the reason says. A
    False result is classified from the probe's own reason
    sentences (``core/browser/extension_route.py``): the channel
    / rendezvous sentences are VYUK-side (``link_down``), the
    dead-pid sentence is ``host_gone``, "has not connected yet"
    is ``not_connected`` — the one state that covers missing,
    disabled and wrong-profile alike. Anything else (a failed
    probe, no probe registered, an unreadable reason) is
    ``unknown``: the check itself did not answer, so no state is
    claimed. Never raises."""
    if available:
        return STATE_LIVE
    text = str(reason or "")
    if "browser host process is gone" in text:
        return STATE_HOST_GONE
    if ("host channel is not running" in text
            or "no browser rendezvous file yet" in text
            or "rendezvous file cannot be read" in text):
        return STATE_LINK_DOWN
    if "has not connected yet" in text:
        return STATE_NOT_CONNECTED
    return STATE_UNKNOWN


def classify(probe=None):
    """Run the extension probe and classify it.

    Returns ``(state, available, reason)``. ``probe`` defaults
    to ``extension_route.extension_probe`` (lazy import, so this
    module stays stdlib-only at import time). A missing route or
    a probe that raises reads as ``unknown`` — never a crash,
    never a guessed state."""
    fn = probe
    if fn is None:
        try:
            from . import extension_route as _route
            fn = _route.extension_probe
        except Exception:  # noqa: BLE001 — no route: unknown
            return STATE_UNKNOWN, False, ""
    try:
        available, reason = fn()
    except Exception:  # noqa: BLE001 — probe failed: unknown
        return STATE_UNKNOWN, False, ""
    try:
        available = bool(available)
    except Exception:  # noqa: BLE001 — unreadable: unavailable
        available = False
    return classify_from_probe(available, reason), available, \
        str(reason or "")


def guidance_for(state, *, browser="chrome", store_ready=None) -> str:
    """The user-facing guidance for ``state`` ("" when live).

    Every non-live state names the fix, offers the guided
    one-tap connect (the existing "Connect my browser" button),
    and ends with the way back ('resume'). Only the
    ``not_connected`` state names the manual step — switching
    the add-on back on in the browser's extensions page — because
    only there is a disabled add-on a possible cause; and only
    there is the missing/disabled/wrong-profile indistinguish-
    ability stated, because only there does it apply. The store
    sentence is honest either way: when ``store_ready`` is False
    (the shipped ids today) it says the listing is not published
    yet, so the store page the tap opens cannot install the
    add-on yet; when True it says to add it from that page.
    ``store_ready=None`` reads the shipped ids live. Never
    raises."""
    state = str(state or "")
    if state == STATE_LIVE:
        return ""
    browser = str(browser or "chrome").lower()
    if store_ready is None:
        store_ready = store_install_ready(browser)
    if state == STATE_LINK_DOWN:
        return (
            "VYUK's browser link isn't running — that's on my "
            "side, not the add-on. Tap 'Connect my browser' — "
            "one tap, it starts the link again and checks whether "
            "the add-on answers. If that doesn't bring it back, "
            "restart VYUK and try again. " + _RESUME_LINE)
    if state == STATE_HOST_GONE:
        return (
            "VYUK's browser link was running and has gone away. "
            "Restart VYUK, then tap 'Connect my browser' to check "
            "the add-on again. " + _RESUME_LINE)
    if state == STATE_NOT_CONNECTED:
        if store_ready:
            store_line = (
                "Tap 'Connect my browser' — one tap, it sets the "
                "browser link up again and opens the store page; "
                "add the VYUK add-on there, then tap 'Check again'.")
        else:
            store_line = (
                "Tap 'Connect my browser' - one tap, it sets the "
                "browser link up again and checks whether the "
                "add-on answers. The add-on's store listing isn't "
                "published yet, so there is no store page to "
                "open; the tap walks you through adding the copy "
                "VYUK ships, or connecting Chrome directly.")
        return (
            "The browser add-on isn't answering. I can't tell "
            "from here whether it's missing, switched off in your "
            "browser, or added in a different browser profile — "
            "all three look the same to me, so I won't guess. "
            + store_line + " If your browser switched the add-on "
            "off, switch it back on in your browser's extensions "
            "page — in " + ("Chrome" if browser == "chrome" else
                            "Edge" if browser == "edge" else
                            "Firefox") + " that's "
            + extensions_page(browser) + " — then tap 'Check "
            "again'. " + _RESUME_LINE)
    # STATE_UNKNOWN (and anything unrecognised): the check itself
    # did not answer, so no cause is named at all — only the tap
    # that re-runs the check, and the way back.
    return (
        "I can't tell why the browser add-on isn't answering — "
        "the check itself didn't answer. Tap 'Connect my "
        "browser' — one tap, it sets the link up again and "
        "checks. " + _RESUME_LINE)


def extension_guidance(*, browser="chrome", probe=None) -> str:
    """Classify the live probe and return its guidance ("" when
    the extension is live). The one call the pause path makes.
    Never raises."""
    try:
        state, _available, _reason = classify(probe=probe)
    except Exception:  # noqa: BLE001 — classify never raises; belt
        state = STATE_UNKNOWN
    try:
        return guidance_for(state, browser=browser)
    except Exception:  # noqa: BLE001 — guidance never raises; belt
        return guidance_for(STATE_UNKNOWN, browser=browser)
