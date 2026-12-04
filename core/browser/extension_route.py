"""Extension-route production wiring (commercial Phase 3,
extension-first, revised plan §5).

Own code — nothing adopted.

This is the module the Batch 1 code kept pointing at: the
production caller that (a) registers the native-messaging host
at install / on every start, (b) starts the localhost channel
so the rendezvous file is written, and (c) registers the
extension route probe so ``click_anywhere`` sees the route live.
Nothing here reinvents the protocol: the channel, the host and
the v1 message kinds (``hello`` / ``goal-status`` / ``observation``
/ ``act`` / ``act-result``) are the Batch 1 ones, unchanged.

Act transport: ``click_anywhere`` is synchronous, the channel
is a long-poll queue, so an act is a queued command with a
``command_id`` and a waited-for ``act-result`` (see
``BrowserHostChannel.wait_for_act_result``). The extension
answers over the same path the observation already uses
(native message -> host -> ``POST /act-result``). A command
nobody answers fails honestly on a timeout — it never reads
as done.

Every step is best-effort and never blocks startup: a failed
host registration (non-Windows, missing keys) logs and moves
on, the channel failing to bind reports and moves on, and the
route simply stays unavailable until its host lands.
"""

import secrets
import shutil
import sys
import threading
import time
from pathlib import Path

_ACT_TIMEOUT_S = 30.0
_PROBE_REGISTERED = False
_CHANNEL = None
_CHANNEL_LOCK = threading.Lock()

# Store listing URLs. Edge/AMO use slugs, so those URLs are
# final once the listing exists; the Chrome Web Store URL needs
# the store-assigned extension id, which is only known after
# first publish — until then it is the store search page, and
# browser_extension/store/README.md records the fill-in step.
STORE_URLS = {
    "edge": ("https://microsoftedge.microsoft.com/addons/detail/"
             "vyuk-browser-bridge"),
    "firefox": ("https://addons.mozilla.org/firefox/addon/"
                "vyuk-browser-bridge/"),
    "chrome": ("https://chromewebstore.google.com/detail/"
               "vyuk-browser-bridge"),
}

# Where each browser lives on Windows (checked in order).
# ``shutil.which`` covers the PATH case; the Program Files
# paths cover the usual install (Chrome/Edge ship no PATH entry).
_BROWSER_PATHS = {
    "chrome": (r"C:\Program Files\Google\Chrome\Application\chrome.exe",
               r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
    "edge": (r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
             r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
    "firefox": (r"C:\Program Files\Mozilla Firefox\firefox.exe",
                r"C:\Program Files (x86)\Mozilla Firefox\firefox.exe"),
}
_BROWSER_EXE = {"chrome": "chrome", "edge": "msedge", "firefox": "firefox"}


def _darwin_browser_paths():
    """Where each browser lives on macOS (Mac Phase 5): the .app
    bundle's executable (Chrome/Edge/Firefox ship no PATH entry),
    system-wide ``/Applications`` and per-user ``~/Applications``.
    Built at call time — ``Path.home()`` is fresh, so tests can
    point HOME at a fake Applications dir."""
    home = Path.home()
    return {
        "chrome": ("/Applications/Google Chrome.app/Contents/MacOS/"
                   "Google Chrome",
                   str(home / "Applications" / "Google Chrome.app"
                       / "Contents" / "MacOS" / "Google Chrome")),
        "edge": ("/Applications/Microsoft Edge.app/Contents/MacOS/"
                 "Microsoft Edge",
                 str(home / "Applications" / "Microsoft Edge.app"
                     / "Contents" / "MacOS" / "Microsoft Edge")),
        "firefox": ("/Applications/Firefox.app/Contents/MacOS/firefox",
                    str(home / "Applications" / "Firefox.app"
                        / "Contents" / "MacOS" / "firefox")),
    }


def _browser_paths():
    """The fixed install locations for this platform: the Windows
    paths on win32, the .app paths on darwin, none elsewhere
    (PATH only — the Windows paths can never exist there)."""
    if sys.platform == "darwin":
        return _darwin_browser_paths()
    if sys.platform == "win32":
        return _BROWSER_PATHS
    return {}


def reset_for_tests():
    """Drop the channel singleton + probe flag (tests only).
    The channel itself is stopped by the test that started it."""
    global _CHANNEL, _PROBE_REGISTERED
    _CHANNEL = None
    _PROBE_REGISTERED = False


def get_channel():
    """The started channel, or None when it has not started."""
    return _CHANNEL


def ensure_channel():
    """Start the localhost channel (idempotent). Returns
    ``(channel, ok, message)``. The rendezvous file is written
    by the channel's ``start()`` — that file is what the native
    host reads to find VYUK."""
    global _CHANNEL
    with _CHANNEL_LOCK:
        if _CHANNEL is not None and _CHANNEL.server is not None:
            return _CHANNEL, True, (
                f"already listening on 127.0.0.1:{_CHANNEL.port}")
        from .browser_host_channel import BrowserHostChannel
        channel = BrowserHostChannel()
        ok, message = channel.start()
        if ok:
            _CHANNEL = channel
        return channel, ok, message


def extension_probe():
    """The route probe registered with ``click_anywhere``.
    Returns ``(available, reason)``. The route is live only
    when the channel is up AND the extension has handshaken
    (a queued command with no extension listening would sit
    in /events until it timed out — an honest "not connected
    yet" beats a silent wait)."""
    channel = _CHANNEL
    if channel is None or channel.server is None:
        return False, (
            "the extension route is unavailable — the browser "
            "host channel is not running (start VYUK and connect "
            "the browser add-on)")
    try:
        from .browser_host_channel import rendezvous_path
        if not rendezvous_path().exists():
            return False, (
                "the extension route is unavailable — no browser "
                "rendezvous file yet (start VYUK and connect the "
                "browser add-on)")
    except Exception:  # noqa: BLE001 — rendezvous unreadable: dead
        return False, (
            "the extension route is unavailable — the browser "
            "rendezvous file cannot be read")
    if channel.last_handshake_at is None:
        return False, (
            "the browser add-on has not connected yet — add the "
            "VYUK add-on in your browser and tap 'Connect to VYUK'")
    return True, ""


def register_extension_route():
    """Register the extension probe with ``click_anywhere``
    (idempotent). Returns True when the probe is registered.
    The dual-import trap (``core`` vs ``voice_assistant.core``)
    is why the import is lazy and tries both names: the probe
    must land on the module the running app actually calls."""
    global _PROBE_REGISTERED
    if _PROBE_REGISTERED:
        return True
    module = None
    for name in ("voice_assistant.core.click_anywhere_tool",
                 "core.click_anywhere_tool"):
        try:
            import importlib
            module = importlib.import_module(name)
            break
        except Exception:  # noqa: BLE001 — try the other name
            continue
    if module is None:
        return False
    module.register_route_probe("extension", extension_probe)
    _PROBE_REGISTERED = True
    return True


def ensure_browser_extension():
    """The startup/install wiring, in order: register the
    native host (best-effort, Windows-only — on Linux it
    reports Windows-only and the channel still starts, so the
    route can be exercised without a browser), start the
    channel, register the probe. Returns a status dict; nothing
    here raises."""
    from .install_register import register_browser_host
    try:
        host_ok, host_message = register_browser_host()
    except Exception as exc:  # noqa: BLE001 — best-effort
        host_ok, host_message = False, f"browser host registration failed: {exc}"
    _channel, channel_ok, channel_message = ensure_channel()
    probe_ok = register_extension_route()
    return {
        "host_registered": bool(host_ok),
        "host_message": str(host_message),
        "channel_started": bool(channel_ok),
        "channel_message": str(channel_message),
        "probe_registered": bool(probe_ok),
        "ready": bool(channel_ok and probe_ok),
    }


def send_act_command(command, timeout=_ACT_TIMEOUT_S):
    """Queue one act command for the extension and wait for its
    ``act-result``. ``command`` is the act dict (``action``,
    ``target`` / element descriptor, ``tabId`` when known);
    the ``command_id`` is minted here when absent. Returns the
    extension's result dict (``{"ok": True, "status": ...,
    "report": ...}`` or ``{"ok": False, "error": ...}``) — a
    timeout is an honest ``{"ok": False, "error": ...}``, never
    a success. The channel must be up; a missing channel is a
    failure, not a silent queue."""
    channel, ok, message = ensure_channel()
    if not ok:
        return {"ok": False,
                "error": f"browser host channel is not running ({message})"}
    cmd = dict(command or {})
    cmd.setdefault("v", 1)
    cmd["kind"] = "act"
    command_id = str(cmd.get("command_id") or secrets.token_hex(8))
    cmd["command_id"] = command_id
    channel.queue_act_command(cmd)
    result = channel.wait_for_act_result(command_id, timeout=timeout)
    if result is None:
        return {"ok": False,
                "error": (f"the browser add-on did not answer in "
                          f"{timeout:g}s — it may be off, or the tab "
                          f"closed; nothing was done")}
    if not isinstance(result, dict):
        return {"ok": False,
                "error": f"the browser add-on answered oddly ({result!r})"}
    return result


def detect_browser():
    """The installed browser to offer first (Chrome -> Edge ->
    Firefox), or None when none is found. Detection only — it
    never installs a browser."""
    paths = _browser_paths()
    for name in ("chrome", "edge", "firefox"):
        if shutil.which(_BROWSER_EXE[name]):
            return name
        for path in paths.get(name, ()):
            if Path(path).exists():
                return name
    return None


def store_url(browser="chrome"):
    """The store page for the VYUK add-on in ``browser``.
    Chrome's URL needs the store-assigned id (see STORE_URLS);
    Edge/AMO use slugs."""
    return STORE_URLS.get(str(browser or "chrome").lower(),
                          STORE_URLS["chrome"])


def request_site_grant(host_or_url):
    """Record the user's yes for a site AND tell the extension
    to ask the browser for that origin (the browser-side grant
    is what ``chrome.permissions`` enforces; the stored grant
    is what VYUK's scope layer enforces). Returns the stored
    grants dict. Raises :class:`ValueError` for an unusable or
    denylisted host."""
    from .site_grants import grant_site
    grants = grant_site(host_or_url)
    try:
        from .site_grants import host_of
        host = host_of(host_or_url)
        send_act_command(
            {"action": "request-permission",
             "target": host,
             "command_id": secrets.token_hex(8)},
            timeout=10.0)
    except Exception:  # noqa: BLE001 — the stored grant stands
        pass  # even when the extension cannot be reached yet
    return grants
