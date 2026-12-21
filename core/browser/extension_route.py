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

import atexit
import os
import secrets
import shutil
import sys
import threading
import time
from pathlib import Path

_ACT_TIMEOUT_S = 30.0
_OBSERVE_TIMEOUT_S = 30.0
_PROBE_REGISTERED = False
_CHANNEL = None
_CHANNEL_LOCK = threading.RLock()
_PROBE_LOCK = threading.Lock()
# The pinned tab (Tier 5 C-M4): the tab the last observation was
# taken on. Every act command carries it (as target.tabId, which
# background.js dispatchAct reads) so an act cannot land on a
# different tab the user switched to between observe and act.
# None until the first observation pins one; the extension then
# falls back to the active tab, exactly as before.
_PINNED_TAB_ID = None
_PINNED_TAB_ORIGIN = None
_PINNED_TAB_LOCK = threading.Lock()
_SESSION_END_REGISTERED = False


def _pid_alive(pid) -> bool:
    """True when the process ``pid`` is still running. Used by
    the probe: a rendezvous file whose VYUK pid is dead means
    the route is dead even if a handshake was once seen."""
    if not isinstance(pid, int) or isinstance(pid, bool):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(0x0400, False, pid)  # QUERY_LIMITED
            if not handle:
                handle = kernel32.OpenProcess(0x1000, False, pid)  # QUERY
            if not handle:
                return False
            try:
                status = ctypes.c_ulong(0)
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(status)):
                    return False
                return status.value == 259  # STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        except Exception:  # noqa: BLE001 — unreadable: treat as dead
            return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # exists, just not ours
    except OSError:
        return False
    return True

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
    global _CHANNEL, _PROBE_REGISTERED, _PINNED_TAB_ID
    global _PINNED_TAB_ORIGIN
    with _CHANNEL_LOCK:
        _CHANNEL = None
        _PINNED_TAB_ID = None
        _PINNED_TAB_ORIGIN = None
    with _PROBE_LOCK:
        _PROBE_REGISTERED = False


def get_pinned_tab_id():
    """The tab id the last observation pinned, or None."""
    with _PINNED_TAB_LOCK:
        return _PINNED_TAB_ID


def set_pinned_tab_id(tab_id, origin=None):
    global _PINNED_TAB_ID, _PINNED_TAB_ORIGIN
    valid = isinstance(tab_id, int) and not isinstance(tab_id, bool) \
        and tab_id > 0
    with _PINNED_TAB_LOCK:
        _PINNED_TAB_ID = tab_id if valid else None
        _PINNED_TAB_ORIGIN = origin if (
            valid and isinstance(origin, str) and origin) else None


def get_pinned_tab_origin():
    with _PINNED_TAB_LOCK:
        return _PINNED_TAB_ORIGIN


def _clean_echo(value, cap=300):
    text = value if isinstance(value, str) else ""
    text = "".join(
        ch for ch in text
        if ch.isprintable() and ch not in "\u200b\u200c\u200d\ufeff"
        "\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")
    text = " ".join(text.split())
    return text[:cap]


def _denied_origins():
    from .denylist import load_denylist
    return list(load_denylist())


def _origin_of_url(url):
    if not isinstance(url, str) or not url:
        return None
    try:
        from urllib.parse import urlparse
        parsed = urlparse(url)
        scheme = parsed.scheme.lower()
        host = parsed.hostname
        port = parsed.port
    except ValueError:
        return None
    if scheme not in ("http", "https") or not host:
        return None
    from urllib.parse import unquote
    host = unquote(host).lower().rstrip(".")
    if any(ch in host for ch in "/?#@\\ \t\r\n\x00"):
        return None
    try:
        host = ".".join(
            label.encode("idna").decode("ascii")
            for label in host.split("."))
    except (UnicodeError, ValueError):
        return None
    if ":" in host:
        host = "[%s]" % host
    default_port = 443 if scheme == "https" else 80
    if port is not None and port != default_port:
        return "%s://%s:%d" % (scheme, host, port)
    return "%s://%s" % (scheme, host)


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
            thread = getattr(_CHANNEL, "thread", None)
            if thread is None or thread.is_alive():
                return _CHANNEL, True, (
                    f"already listening on 127.0.0.1:{_CHANNEL.port}")
            try:
                _CHANNEL.stop()
            except Exception:
                pass
            _CHANNEL = None
        from .browser_host_channel import BrowserHostChannel
        channel = BrowserHostChannel()
        ok, message = channel.start()
        if ok:
            set_pinned_tab_id(None)
        if ok:
            _CHANNEL = channel
            _register_session_end()
        return channel, ok, message


def extension_probe():
    """The route probe registered with ``click_anywhere``.
    Returns ``(available, reason)``. The route is live only
    when the channel is up AND the extension has handshaken
    (a queued command with no extension listening would sit
    in /events until it timed out — an honest "not connected
    yet" beats a silent wait). Tier 5 C-H9: the handshake is
    cleared on disconnect, and a rendezvous file whose VYUK
    pid is dead also reads as dead — either way the probe
    fails fast instead of reporting a dead route live."""
    channel = _CHANNEL
    if channel is None or channel.server is None:
        return False, (
            "the extension route is unavailable — the browser "
            "host channel is not running (start VYUK and connect "
            "the browser add-on)")
    try:
        from .browser_host_channel import rendezvous_path
        rendezvous = rendezvous_path()
        if not rendezvous.exists():
            return False, (
                "the extension route is unavailable — no browser "
                "rendezvous file yet (start VYUK and connect the "
                "browser add-on)")
        try:
            import json
            record = json.loads(rendezvous.read_text(
                encoding="utf-8"))
            if not isinstance(record, dict) \
                    or record.get("pid") != os.getpid() \
                    or record.get("port") != channel.port \
                    or not channel.token \
                    or record.get("token") != channel.token:
                return False, (
                    "the extension route is unavailable — the "
                    "browser rendezvous file does not match the "
                    "running channel (restart VYUK and connect "
                    "the browser add-on again)")
            pid = record.get("pid")
        except Exception:  # noqa: BLE001 — unreadable: dead
            return False, (
                "the extension route is unavailable — the browser "
                "rendezvous file cannot be read")
        if not _pid_alive(pid):
            return False, (
                "the extension route is unavailable — VYUK's "
                "browser host process is gone (restart VYUK and "
                "connect the browser add-on again)")
    except Exception:  # noqa: BLE001 — rendezvous unreadable: dead
        return False, (
            "the extension route is unavailable — the browser "
            "rendezvous file cannot be read")
    if channel.last_handshake_at is None:
        return False, (
            "the browser add-on has not connected yet — add the "
            "VYUK add-on in your browser and tap 'Connect to VYUK'")
    link_live = getattr(channel, "link_live", None)
    if callable(link_live) and not link_live():
        return False, (
            "the browser add-on link has gone quiet - the "
            "add-on or its host may have closed; tap 'Connect "
            "to VYUK' in the add-on again")
    return True, ""


def register_extension_route():
    """Register the extension probe with ``click_anywhere``
    (idempotent). Returns True when the probe is registered.
    Tier 5 C-L11: the dual-import trap is resolved by
    preferring the module the running app already imported
    (``sys.modules``) — the first importable copy used to win,
    and the live app's module could never get the probe. The
    fallback import order is kept only when neither copy is
    loaded yet, and the winning module is named in the probe
    registration record for diagnosis."""
    with _PROBE_LOCK:
        return _register_extension_route_locked()


def _register_extension_route_locked():
    global _PROBE_REGISTERED
    if _PROBE_REGISTERED:
        return True
    import sys
    module = None
    for name in ("voice_assistant.core.click_anywhere_tool",
                 "core.click_anywhere_tool"):
        module = sys.modules.get(name)
        if module is not None:
            break
    if module is None:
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


def begin_browser_goal(goal=None):
    """Start a browser goal (Tier 5 C-H9): record the live goal
    on the channel (so the extension's alarm clearer answers
    "keep" instead of disconnecting ~1 minute after connect)
    and tell the extension via a goal-start command. ``goal``
    is a dict (``{"state": "running", "scope": ...}``); when
    omitted, a minimal running goal is recorded. Returns the
    goal record. Idempotent while a goal is already live. The
    check-and-record runs under the channel lock, serialised
    against end_browser_goal/end_browser_session, so two
    concurrent begins record one goal and one goal-start, and
    a begin never records a goal on a channel a session end
    just stopped."""
    if goal is not None and not isinstance(goal, dict):
        return None
    for _attempt in range(2):
        channel, ok, _message = ensure_channel()
        if not ok:
            return None
        with _CHANNEL_LOCK:
            if _CHANNEL is not None and _CHANNEL is not channel:
                continue
            existing = channel.get_goal()
            if existing is not None:
                if existing.get("state") == "paused":
                    existing["state"] = "running"
                    existing["last_activity_at"] = time.time()
                    if not channel.set_goal(existing):
                        return None
                    channel.queue_command(
                        {"v": 1, "kind": "goal-start"})
                    return channel.get_goal()
                channel.touch_goal()
                existing = channel.get_goal()
                if existing is not None and (
                        "started_at" not in existing
                        or "last_activity_at" not in existing):
                    existing.setdefault("started_at", time.time())
                    existing.setdefault(
                        "last_activity_at", existing["started_at"])
                    if not channel.set_goal(existing):
                        return None
                return channel.get_goal()
            record = dict(goal or {})
            record.setdefault("state", "running")
            for field in ("started_at", "last_activity_at",
                          "updated_at"):
                value = record.get(field)
                if isinstance(value, bool) or not isinstance(
                        value, (int, float)) or value != value \
                        or value in (float("inf"), float("-inf")):
                    record[field] = time.time()
            if not channel.set_goal(record):
                return None
            channel.queue_command({"v": 1, "kind": "goal-start"})
            return channel.get_goal()
    return None


def end_browser_goal():
    """End the browser goal (Tier 5 C-H9): tell the extension
    via a goal-end command (it clears its wake alarm and
    disconnects) and clear the channel goal — which also drains
    any commands the ended goal queued (C-L7). Called on
    in-app session disconnect by the window, and on app exit by
    :func:`end_browser_session` (registered with ``atexit`` when
    the channel first starts), so a goal never outlives the
    session that began it. The record clears first (which
    drains the ended goal's queued commands) and goal-end is
    queued after, or the drain would eat the goal-end itself."""
    with _CHANNEL_LOCK:
        channel = _CHANNEL
        if channel is None or channel.server is None:
            return False
        channel.set_goal(None)
        channel.queue_command({"v": 1, "kind": "goal-end"})
        set_pinned_tab_id(None)
        return True


def end_browser_session():
    with _CHANNEL_LOCK:
        set_pinned_tab_id(None)
        ended = end_browser_goal()
        channel = _CHANNEL
        if channel is not None:
            channel.stop()
        return ended


def _register_session_end():
    global _SESSION_END_REGISTERED
    if _SESSION_END_REGISTERED:
        return
    _SESSION_END_REGISTERED = True
    atexit.register(end_browser_session)


def request_observation(timeout=_OBSERVE_TIMEOUT_S):
    """The observation PRODUCER (Tier 5 C-H8): queue one
    ``observe`` command for the extension and wait for the
    observation it posts back (the channel stores it — the
    consumer). The command carries the pinned tab when one is
    known; otherwise the extension observes the active tab
    (background.js falls back to it). Returns
    ``(observation_dict_or_None, error_or_None)``; the
    observation carries ``observations`` (the flat
    frames[].elements list), ``observation_pass_id`` and the
    ``tabId`` it was taken on, which pins the next acts (M4)."""
    channel, ok, message = ensure_channel()
    if not ok:
        return None, f"browser host channel is not running ({message})"
    if isinstance(timeout, bool) or not isinstance(
            timeout, (int, float)) or timeout != timeout \
            or timeout in (float("inf"), float("-inf")) \
            or timeout <= 0:
        return None, "the observe timeout was not usable - nothing was observed"
    timeout = min(float(timeout), 300.0)
    try:
        denied = _denied_origins()
    except Exception:
        return None, (
            "the browser denylist could not be read - nothing "
            "was observed")
    pass_id = "obs-%d-%s" % (int(time.time() * 1000), secrets.token_hex(4))
    command = {"v": 1, "kind": "observe",
               "observation_pass_id": pass_id,
               "denied_origins": denied}
    pinned = get_pinned_tab_id()
    if pinned is not None:
        command["target"] = {"tabId": pinned}
    # The observe command goes out FIRST, then the goal-start:
    # a host polling /events once must receive the observe, not
    # the goal-start ahead of it (the goal record is set by
    # begin_browser_goal either way, and the alarm clearer reads
    # the record, not the command order).
    if channel.queue_command(command) is False:
        return None, "browser host channel is not running (stopped)"
    begin_browser_goal()
    started = time.monotonic()
    observation = channel.wait_for_observation(
        pass_id=pass_id, timeout=timeout)
    if observation is None:
        cancel = getattr(channel, "cancel_observe_command", None)
        if callable(cancel):
            cancel(pass_id)
        hosts = getattr(channel, "hosts_connected", None)
        if time.monotonic() - started < timeout \
                and callable(hosts) and not hosts():
            return None, (
                "the browser link was lost while observing - "
                "nothing was observed")
        return None, (
            f"the browser add-on did not answer the observe "
            f"command in {timeout:g}s - it may be off, or the tab "
            f"closed; nothing was observed")
    if observation.get("error"):
        set_pinned_tab_id(None)
        error = _clean_echo(observation["error"]) or (
            "the browser add-on reported an error - "
            "nothing was observed")
        if observation.get("tab_closed") is True:
            error += " - ask again to look at the current tab"
        return None, error
    tab_id = observation.get("tabId")
    if isinstance(tab_id, bool) or not isinstance(tab_id, int) \
            or tab_id <= 0:
        set_pinned_tab_id(None)
        return None, (
            "the browser add-on answered without a usable tab "
            "- nothing was used; ask again to look at the "
            "current tab")
    if pinned is not None and tab_id != pinned:
        set_pinned_tab_id(None)
        return None, (
            "the browser add-on answered for a different tab "
            "than the one observed - nothing was used; ask "
            "again to look at the current tab")
    if tab_id is not None:
        origin = None
        records = observation.get("observations")
        if isinstance(records, list):
            for record in records:
                if not isinstance(record, dict):
                    continue
                if record.get("frame_id") == 0:
                    origin = _origin_of_url(record.get("url"))
                    break
            if origin is None and len(records) == 1 and isinstance(
                    records[0], dict) and not records[0].get("frames"):
                origin = _origin_of_url(records[0].get("url"))
        set_pinned_tab_id(tab_id, origin)
    return observation, None


def ensure_browser_extension():
    """The startup/install wiring, in order: register the
    native host (best-effort, Windows-only — on Linux it
    reports Windows-only and the channel still starts, so the
    route can be exercised without a browser), start the
    channel, register the probe. Returns a status dict; nothing
    here raises. Tier 5 C-H6: the registration resolves the
    extension id(s) from the shipped config + dev manifest key
    (never an empty allowed_origins) instead of calling with
    no id."""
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
    failure, not a silent queue.

    Tier 5 C-H9: an act implies a live browser goal — when no
    goal is recorded yet, one is started first, so the
    extension's alarm clearer answers "keep" instead of
    disconnecting a minute after connect. Tier 5 C-M4: the
    pinned tab (from the last observation) rides on the
    command as ``target.tabId`` when the caller did not name
    a tab, so the act lands on the observed tab. The act is
    queued before the goal-start so a host polling /events
    once receives the act first. On timeout the queued act is
    withdrawn when it was never dispatched, which is the only
    case that may claim nothing was done."""
    channel, ok, message = ensure_channel()
    if not ok:
        return {"ok": False,
                "error": f"browser host channel is not running ({message})"}
    if isinstance(timeout, bool) or not isinstance(
            timeout, (int, float)) or timeout != timeout \
            or timeout in (float("inf"), float("-inf")) \
            or timeout <= 0:
        return {"ok": False,
                "error": "the act timeout was not usable - nothing was done"}
    timeout = min(float(timeout), 300.0)
    if not isinstance(command, dict):
        return {"ok": False,
                "error": "the browser command was not usable - nothing was done"}
    cmd = dict(command)
    if cmd.get("target") is not None and not isinstance(
            cmd.get("target"), (dict, str)):
        return {"ok": False,
                "error": "the browser command target was not usable - nothing was done"}
    try:
        denied = _denied_origins()
    except Exception:
        return {"ok": False,
                "error": ("the browser denylist could not be read - "
                          "nothing was done")}
    caller_denied = cmd.get("denied_origins")
    merged_denied = list(denied)
    if isinstance(caller_denied, list):
        from .denylist import _normalise_domain
        for entry in caller_denied[:1000]:
            norm = _normalise_domain(entry) \
                if isinstance(entry, str) else ""
            if norm and norm not in merged_denied:
                merged_denied.append(norm)
    cmd["denied_origins"] = merged_denied
    action = str(cmd.get("action") or "").strip().lower()
    pinned_origin = get_pinned_tab_origin()
    cmd.pop("expected_origin", None)
    if pinned_origin and action not in ("navigate", "request-permission"):
        cmd["expected_origin"] = pinned_origin
    cmd["v"] = 1
    cmd["kind"] = "act"
    pinned = get_pinned_tab_id()
    if pinned is not None:
        named = []
        target0 = cmd.get("target")
        if isinstance(target0, dict) and target0.get("tabId") is not None:
            named.append(target0.get("tabId"))
        if cmd.get("tabId") is not None:
            named.append(cmd.get("tabId"))
        if any(isinstance(tab, bool)
               or not isinstance(tab, int) or tab != pinned
               for tab in named):
            return {"ok": False,
                    "error": ("the command named a different tab "
                              "than the one observed - nothing "
                              "was done")}
        target = cmd.get("target")
        if target is None:
            cmd["target"] = {"tabId": pinned}
        elif isinstance(target, dict):
            merged = dict(target)
            merged.setdefault("tabId", pinned)
            cmd["target"] = merged
        else:
            # A string target (e.g. request-permission's host)
            # stays intact; the tab rides top-level instead.
            cmd["tabId"] = pinned
    command_id = secrets.token_hex(8)
    cmd["command_id"] = command_id
    if channel.queue_act_command(cmd) is False:
        return {"ok": False,
                "error": ("the browser host channel refused the "
                          "command - nothing was done")}
    begin_browser_goal()
    started = time.monotonic()
    result = channel.wait_for_act_result(command_id, timeout=timeout)
    if result is None:
        cancel = getattr(channel, "cancel_act_command", None)
        withdrawn = bool(cancel(command_id)) if callable(cancel) \
            else False
        hosts = getattr(channel, "hosts_connected", None)
        if time.monotonic() - started < timeout \
                and callable(hosts) and not hosts():
            if withdrawn:
                return {"ok": False,
                        "error": ("the browser link was lost before "
                                  "the command was sent; nothing "
                                  "was done")}
            return {"ok": False,
                    "error": ("the browser link was lost after the "
                              "command was sent, so it may still "
                              "have been carried out")}
        if withdrawn:
            return {"ok": False,
                    "error": (f"the browser add-on did not answer in "
                              f"{timeout:g}s - it may be off, or the "
                              f"tab closed; nothing was done")}
        return {"ok": False,
                "error": (f"the browser add-on did not answer in "
                          f"{timeout:g}s - the command had already "
                          f"been sent to it, so it may still have "
                          f"been carried out")}
    if not isinstance(result, dict):
        return {"ok": False,
                "error": "the browser add-on answered oddly - "
                         "nothing was confirmed done"}
    if result.get("tab_closed") is True \
            or result.get("tab_changed") is True:
        set_pinned_tab_id(None)
    if result.get("ok") is not True:
        cleaned = dict(result)
        cleaned["ok"] = False
        cleaned["error"] = _clean_echo(result.get("error")) or (
            "the browser add-on did not confirm the act - "
            "nothing was confirmed done")
        return cleaned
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


def store_listing_ready(browser="chrome"):
    """True only when a store listing for ``browser`` is known
    to exist: a store-assigned id is configured for Chrome or
    Edge. The Firefox gecko id is known before submission, so
    it never proves an AMO listing exists. Never raises."""
    browser = str(browser or "chrome").lower()
    if browser not in ("chrome", "edge"):
        return False
    try:
        from .extension_ids import load_store_ids

        return bool(load_store_ids().get(browser))
    except Exception:
        return False


def bundled_extension_dir():
    """The shipped browser_extension folder as a string, for
    the load-unpacked path while no store listing exists.
    Empty string when it cannot be found. Never raises."""
    try:
        from .extension_ids import _manifest_path

        folder = _manifest_path().parent
        return str(folder) if folder.is_dir() else ""
    except Exception:
        return ""


def bundled_extension_manifest():
    """The shipped extension manifest.json as a string, for
    the Firefox pre-store path: no signed .xpi ships, so
    Firefox loads the unpacked copy as a temporary add-on
    from this exact file. Empty string when it cannot be
    found. Never raises."""
    try:
        from .extension_ids import _manifest_path

        manifest = _manifest_path()
        return str(manifest) if manifest.is_file() else ""
    except Exception:
        return ""


def store_url(browser="chrome"):
    """The store page for the VYUK add-on in ``browser``.
    Edge/AMO use slugs, so those URLs are final once the
    listing exists. Chrome's URL needs the store-assigned id
    (Tier 5 C-L46): until one is configured in
    ``browser_extension/extension_ids.json`` the Chrome URL is
    the store SEARCH page, not a dead ``/detail/`` URL with no
    id; once published it is the real detail URL with the id."""
    browser = str(browser or "chrome").lower()
    if browser == "chrome":
        try:
            from .extension_ids import load_store_ids
            chrome_id = load_store_ids().get("chrome")
        except Exception:  # noqa: BLE001 — unreadable: search page
            chrome_id = None
        if chrome_id:
            return ("https://chromewebstore.google.com/detail/"
                    f"vyuk-browser-bridge/{chrome_id}")
        return ("https://chromewebstore.google.com/search/"
                "vyuk-browser-bridge")
    return STORE_URLS.get(browser, STORE_URLS["chrome"])


def request_site_grant(host_or_url):
    """Record the user's yes for a site AND tell the extension
    to ask the browser for that origin (the browser-side grant
    is what ``chrome.permissions`` enforces; the stored grant
    is what VYUK's scope layer enforces). Returns the stored
    grants dict. Raises :class:`ValueError` for an unusable or
    denylisted host.

    Tier 5 C-M14: the stored grant is recorded ONLY after the
    browser confirms the origin. When the extension cannot be
    reached, or it reports the origin was not granted, nothing
    is stored — the old code stored the grant first and kept
    it even on a browser-side denial, so ``site_scope`` said
    "full" while the extension refused every act."""
    from .site_grants import grant_site, validate_grantable
    host = validate_grantable(host_or_url)
    # Ask the browser for the origin; only a confirmed grant
    # is stored.
    confirmed = False
    try:
        result = send_act_command(
            {"action": "request-permission",
             "target": host,
             "command_id": secrets.token_hex(8)},
            timeout=10.0)
        confirmed = bool(
            isinstance(result, dict) and result.get("ok") is True)
        if confirmed:
            reported = result.get("origin")
            origin = _origin_of_url(reported) \
                if isinstance(reported, str) else None
            if origin is None:
                confirmed = False
            else:
                from urllib.parse import urlparse
                if (urlparse(origin).hostname or "").lower() != host:
                    confirmed = False
    except Exception:  # noqa: BLE001 — unreachable: not granted
        confirmed = False
    if not confirmed:
        return {}
    return grant_site(host_or_url)
