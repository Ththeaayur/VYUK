"""
Desktop & personalisation skills for VYUK (v5.4, Pack A) — a second
desktop pack alongside core/skills_plus.py: wallpaper, dark mode,
keep-awake, virtual desktops, Settings pages, clipboard clearing and
toast notifications.

Same rules as the other packs: plain functions returning
human-readable strings; every platform-specific dependency (winreg,
ctypes, PowerShell) is reached lazily and guarded with try/except,
so this module imports cleanly on any OS — on non-Windows systems
the Windows-only skills return a clear fallback string instead of
crashing. Effects are verified where Windows lets VYUK verify them
(dark mode is read back after writing; the wallpaper write is
confirmed in the registry) and reported as *sent*, never *done*,
where Windows gives no confirmation (virtual-desktop shortcuts).
The toast builder treats its title/message as hostile input: both
are XML-escaped for the toast payload and quote-doubled for the
PowerShell string, because a notification is an injection surface
like any other.

Wiring: the parent (core/funnel/tools_registry.py) calls register_all(registry) — this
module never touches the registry singleton itself.
"""

import hashlib
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from .plain_errors import plain_error_text

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _is_windows() -> bool:
    return sys.platform.startswith("win")


_NOT_WINDOWS = "this system is not Windows, so nothing was changed."


def _run(args: list[str], timeout: int = 30) -> tuple[int, str, str]:
    """Run a command, capturing output. Returns (returncode, stdout, stderr);
    returncode is -1 when the command could not be started at all and -2 on
    timeout, with the reason in stderr. Never raises.
    B-21: stdin is /dev/null, so a prompting child fails visibly
    instead of hanging until the timeout."""
    kwargs: dict = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": timeout,
        "stdin": subprocess.DEVNULL,
    }
    if _is_windows():
        kwargs["creationflags"] = 0x08000000  # CREATE_NO_WINDOW — no console flash
    try:
        completed = subprocess.run(args, **kwargs)
        return completed.returncode, completed.stdout or "", completed.stderr or ""
    except FileNotFoundError:
        return -1, "", f"{args[0]} was not found on this PC."
    except subprocess.TimeoutExpired:
        return -2, "", f"{args[0]} took longer than {timeout} seconds and was stopped."
    except Exception as e:  # noqa: BLE001
        return -1, "", str(e)


def _tail(text: str, limit: int = 400) -> str:
    """The last few meaningful lines of a command's output, for honest reports."""
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    out = "\n".join(lines[-4:])
    return out[:limit]


# ---------------------------------------------------------------------------
# WALLPAPER — HKCU\Control Panel\Desktop + SystemParametersInfoW
# ---------------------------------------------------------------------------

# style -> (WallpaperStyle, TileWallpaper) registry strings, the values
# Windows itself writes for each Desktop background style.
_WALLPAPER_STYLES = {
    "fill": ("10", "0"),
    "fit": ("6", "0"),
    "stretch": ("2", "0"),
    "tile": ("0", "1"),
    "center": ("0", "0"),
    "span": ("22", "0"),
}

_DESKTOP_KEY = r"Control Panel\Desktop"
_SPI_SETDESKWALLPAPER = 20
_SPIF_SENDCHANGE = 0x01 | 0x02  # SPIF_UPDATEINIFILE | SPIF_SENDWININICHANGE


def set_wallpaper(path: str, style: str = "fill",
                  monitor: str | None = None) -> str | dict:
    """Set the desktop wallpaper image and how it fills the screen.

    ``monitor`` is None (the legacy path: one image on ALL
    monitors via SPI) or a monitor selector (``"primary"``,
    ``"left"``, ``"second monitor"``, a device name, or
    ``"all"`` — resolved against the CURRENT monitor table).
    A per-monitor set goes through IDesktopWallpaper and saves
    that monitor's previous first. The style is GLOBAL Windows
    state (one style for all monitors) and is written for the
    whole desktop either way. When the per-monitor API is
    unavailable the set falls back to SPI on all monitors and
    the reply says so.

    B1 (2026-11-06): every failure of the set itself returns a
    funnel-shaped failure dict, never a plain string — the
    funnel used to carry each of these as {"status":
    "success"}, so a routine recorded SUCCESS for a wallpaper
    that was never set. The message text is unchanged; only the
    envelope changes. Argument validation (non-Windows host,
    unknown style, empty path) keeps its plain-string reply.
    """
    if not _is_windows():
        return f"Setting the wallpaper needs Windows — {_NOT_WINDOWS}"
    if style is not None and not isinstance(style, str):
        return ("Unknown wallpaper style: "
                f"'{style}'. Use one of: {', '.join(sorted(_WALLPAPER_STYLES))}.")
    wanted_style = (style or "fill").strip().lower()
    if wanted_style not in _WALLPAPER_STYLES:
        return ("Unknown wallpaper style: "
                f"'{style}'. Use one of: {', '.join(sorted(_WALLPAPER_STYLES))}.")
    if path is not None and not isinstance(path, (str, Path)):
        return "Setting the wallpaper needs the path of an image file."
    raw = str(path or "").strip()
    if not raw:
        return "Setting the wallpaper needs the path of an image file."
    image = Path(raw).expanduser()
    if not image.is_file():
        from .funnel import tool_result as _tr  # B1: failure shape
        return _tr.failure_result(
            _tr.WALLPAPER_NOT_SET_KIND,
            f"That wallpaper file doesn't exist: {raw}")
    if image.suffix.lower() not in (
            ".bmp", ".jpg", ".jpeg", ".png", ".gif", ".webp",
            ".tif", ".tiff", ".heic", ".avif"):
        from .funnel import tool_result as _tr
        return _tr.failure_result(
            _tr.WALLPAPER_NOT_SET_KIND,
            f"That file does not look like a wallpaper image: {raw} "
            "- Windows wallpaper needs an image file such as a "
            "JPG, PNG or BMP, so nothing was changed.")
    try:
        image = image.resolve()
    except OSError:
        image = image.absolute()
    from . import wallpaper as _wallpaper  # lazy: stdlib-only module
    from .funnel import tool_result as _tr  # B1: failure shape

    if monitor is not None:
        # Per-monitor (R4): the style is global, so it is written
        # first exactly as the legacy path writes it; the image set
        # (save-previous + SetWallpaper + read-back, or the honest
        # SPI fallback) is the shared seam in core/wallpaper.py.
        # B-12: the old code left the new style in the registry
        # when the image set then failed — a partial change. The
        # previous style values are read first and restored on
        # failure, so a failed set leaves nothing changed.
        style_value, tile_value = _WALLPAPER_STYLES[wanted_style]
        try:
            import winreg

            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER,
                                    _DESKTOP_KEY) as key:
                try:
                    prev_style, _t = winreg.QueryValueEx(
                        key, "WallpaperStyle")
                except OSError:
                    prev_style = None
                try:
                    prev_tile, _t = winreg.QueryValueEx(
                        key, "TileWallpaper")
                except OSError:
                    prev_tile = None
                winreg.SetValueEx(key, "WallpaperStyle", 0,
                                  winreg.REG_SZ, style_value)
                winreg.SetValueEx(key, "TileWallpaper", 0,
                                  winreg.REG_SZ, tile_value)
        except OSError as e:
            return _tr.failure_result(
                _tr.WALLPAPER_NOT_SET_KIND,
                f"Could not save the wallpaper style in the registry: {e}")
        result = _wallpaper.set_wallpaper_for_monitors(
            str(image), monitor)
        if not result.get("applied"):
            try:
                import winreg

                with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER,
                                        _DESKTOP_KEY) as key:
                    if prev_style is not None:
                        winreg.SetValueEx(key, "WallpaperStyle", 0,
                                          winreg.REG_SZ, prev_style)
                    if prev_tile is not None:
                        winreg.SetValueEx(key, "TileWallpaper", 0,
                                          winreg.REG_SZ, prev_tile)
            except OSError:
                pass  # best-effort restore; the failure below is
                # what the user acts on
            return _tr.failure_result(
                _tr.WALLPAPER_NOT_SET_KIND,
                f"Wallpaper not set: {result.get('reason', '')} "
                "(the previous wallpaper style was restored).")
        label = result.get("monitor") or str(monitor)
        suffix = (" (Per-monitor wallpaper was unavailable, so "
                  "this set ALL monitors instead.)"
                  if result.get("fell_back") else "")
        return (f"Wallpaper set to '{image}' on {label} "
                f"(style: {wanted_style}).{suffix}")
    # Revert batch (2026-11-05): one shared save-previous seam —
    # no wallpaper change without a recorded previous. The save
    # runs before any registry write; on failure nothing changes.
    saved = _wallpaper.save_previous_wallpaper()
    if not saved["saved"]:
        return _tr.failure_result(
            _tr.WALLPAPER_NOT_SET_KIND,
            "Could not save the current wallpaper before "
            "changing it (%s), so the desktop was left "
            "unchanged." % saved["reason"])
    import winreg

    style_value, tile_value = _WALLPAPER_STYLES[wanted_style]
    prev_style = prev_tile = None
    try:
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, _DESKTOP_KEY) as key:
            try:
                prev_style, _t = winreg.QueryValueEx(key, "WallpaperStyle")
            except OSError:
                prev_style = None
            try:
                prev_tile, _t = winreg.QueryValueEx(key, "TileWallpaper")
            except OSError:
                prev_tile = None
            winreg.SetValueEx(key, "WallpaperStyle", 0, winreg.REG_SZ, style_value)
            winreg.SetValueEx(key, "TileWallpaper", 0, winreg.REG_SZ, tile_value)
    except OSError as e:
        try:
            with winreg.CreateKeyEx(
                    winreg.HKEY_CURRENT_USER, _DESKTOP_KEY) as key:
                if prev_style is not None:
                    winreg.SetValueEx(key, "WallpaperStyle", 0,
                                      winreg.REG_SZ, prev_style)
                if prev_tile is not None:
                    winreg.SetValueEx(key, "TileWallpaper", 0,
                                      winreg.REG_SZ, prev_tile)
        except OSError:
            pass
        return _tr.failure_result(
            _tr.WALLPAPER_NOT_SET_KIND,
            f"Could not save the wallpaper style in the registry: {e}")

    def _restore_style():
        try:
            with winreg.CreateKeyEx(
                    winreg.HKEY_CURRENT_USER, _DESKTOP_KEY) as key:
                if prev_style is not None:
                    winreg.SetValueEx(key, "WallpaperStyle", 0,
                                      winreg.REG_SZ, prev_style)
                if prev_tile is not None:
                    winreg.SetValueEx(key, "TileWallpaper", 0,
                                      winreg.REG_SZ, prev_tile)
            return True
        except OSError:
            return False

    import ctypes

    try:
        ok = ctypes.windll.user32.SystemParametersInfoW(
            _SPI_SETDESKWALLPAPER, 0, str(image), _SPIF_SENDCHANGE)
    except Exception as e:  # noqa: BLE001
        _restore_style()
        return _tr.failure_result(
            _tr.WALLPAPER_NOT_SET_KIND,
            f"Windows could not apply the wallpaper: {plain_error_text(e)} "
            "(the previous wallpaper style was restored).")
    if not ok:
        _restore_style()
        return _tr.failure_result(
            _tr.WALLPAPER_NOT_SET_KIND,
            "Windows refused the new wallpaper (SystemParametersInfo "
            "reported failure), so the desktop was left unchanged "
            "and the previous wallpaper style was restored.")
    # SPIF_UPDATEINIFILE makes Windows persist the choice in the same
    # Desktop key's Wallpaper value — read it back as confirmation.
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _DESKTOP_KEY) as key:
            current, _t = winreg.QueryValueEx(key, "Wallpaper")
    except OSError:
        current = ""
    if str(current).lower() != str(image).lower():
        return _tr.failure_result(
            _tr.WALLPAPER_NOT_SET_KIND,
            f"Windows accepted the wallpaper change for '{image}', but the "
            f"saved desktop setting now reads '{current or '(empty)'}' "
            "instead — check the desktop to see what actually applied.")
    return f"Wallpaper set to '{image}' (style: {wanted_style})."


# ---------------------------------------------------------------------------
# DARK MODE — HKCU ...\Themes\Personalize
# ---------------------------------------------------------------------------

_PERSONALIZE_KEY = (
    r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize")


def _read_theme_value(name: str) -> int | None:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _PERSONALIZE_KEY) as key:
            data, _t = winreg.QueryValueEx(key, name)
    except OSError:
        return None
    if isinstance(data, bool) or not isinstance(data, int):
        return None
    return data if data in (0, 1) else None


def _read_light_theme() -> int | None:
    return _read_theme_value("AppsUseLightTheme")


def toggle_dark_mode(mode: str = "toggle") -> str:
    """Switch Windows + apps between dark and light themes."""
    if mode is None:
        wanted = "toggle"
    elif isinstance(mode, str):
        wanted = mode.strip().lower() or "toggle"
    else:
        wanted = ""
    if wanted not in ("dark", "light", "toggle"):
        return f"Unknown mode: '{mode}'. Use one of: dark, light, toggle."
    if not _is_windows():
        return f"Dark mode is a Windows theme setting — {_NOT_WINDOWS}"
    current = _read_light_theme()
    current_system = _read_theme_value("SystemUsesLightTheme")
    if wanted == "toggle":
        target_light = 0 if (current if current is not None else 1) == 1 else 1
    else:
        target_light = 1 if wanted == "light" else 0
    import winreg

    def _write_theme(apps, system):
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, _PERSONALIZE_KEY) as key:
            if apps is not None:
                winreg.SetValueEx(key, "AppsUseLightTheme", 0,
                                  winreg.REG_DWORD, apps)
            if system is not None:
                winreg.SetValueEx(key, "SystemUsesLightTheme", 0,
                                  winreg.REG_DWORD, system)

    try:
        _write_theme(target_light, target_light)
    except OSError as e:
        try:
            _write_theme(current, current_system)
        except OSError:
            pass
        return (f"Could not change the theme setting: {plain_error_text(e)} "
                "The previous theme values were put back where "
                "they could be read.")
    after = _read_light_theme()
    after_system = _read_theme_value("SystemUsesLightTheme")
    if after is None or after_system is None:
        return ("The theme values were written, but VYUK could not read "
                "both settings back to confirm the result.")
    if after != target_light or after_system != target_light:
        try:
            _write_theme(current, current_system)
            revert_note = " The previous theme values were put back."
        except OSError:
            revert_note = (" VYUK also tried to put the previous "
                           "theme values back, but that failed too.")
        return (f"The theme was asked to switch, but the settings read "
                f"apps {'light' if after == 1 else 'dark'} and Windows "
                f"{'light' if after_system == 1 else 'dark'} - the "
                f"change did not fully take effect.{revert_note}")
    return ("Light mode is now on (apps and Windows chrome follow it). "
            if after == 1 else
            "Dark mode is now on (apps and Windows chrome follow it).")


# ---------------------------------------------------------------------------
# KEEP AWAKE — SetThreadExecutionState from a dedicated daemon thread
# ---------------------------------------------------------------------------

_ES_CONTINUOUS = 0x80000000
_ES_SYSTEM_REQUIRED = 0x00000001
_ES_DISPLAY_REQUIRED = 0x00000002
_AWAKE_FLAGS = _ES_CONTINUOUS | _ES_SYSTEM_REQUIRED | _ES_DISPLAY_REQUIRED

# Module-level keep-awake state: {active, until (epoch seconds or
# None for "until stopped"), thread, stop (threading.Event),
# applied (did the last SetThreadExecutionState assert actually
# take? True/False once the awake thread has reported, None until
# it does — keep_awake must never claim ON over a refused request)}.
_awake: dict = {"active": False, "until": None, "thread": None,
                "stop": None, "applied": None}


def _apply_execution_state(flags: int) -> bool:
    """One SetThreadExecutionState call. Windows-only by nature;
    returns False (never raises) anywhere it cannot be made. Split
    out so tests can record the calls instead of making them."""
    if not _is_windows():
        return False
    try:
        import ctypes

        return bool(ctypes.windll.kernel32.SetThreadExecutionState(flags))
    except Exception:  # noqa: BLE001
        return False


def _awake_loop(stop_event: threading.Event, until: float | None) -> None:
    """Thread body: assert the awake flags, re-assert every 30 s so
    the request survives, and clear them on the way out.
    SetThreadExecutionState is per-thread, so the asserting thread
    must be the one that stays alive — and the one that clears.
    Every assert's result is recorded in _awake["applied"] so the
    caller can tell a held request from a refused one."""
    _awake["applied"] = _apply_execution_state(_AWAKE_FLAGS)
    while not stop_event.is_set():
        if until is not None:
            remaining = until - time.time()
            if remaining <= 0:
                break
            wait_s = min(30.0, remaining)
        else:
            wait_s = 30.0
        if stop_event.wait(wait_s):
            break
        _awake["applied"] = _apply_execution_state(_AWAKE_FLAGS)
    _apply_execution_state(_ES_CONTINUOUS)  # release the requirement
    _awake["active"] = False
    _awake["until"] = None


def _engage_awake(minutes: int = 0) -> None:
    """Start (or re-arm) keep-awake. Pure state + thread management —
    the platform effect lives in _apply_execution_state, which is
    why this is exercisable off-Windows in tests."""
    _release_awake()
    until = time.time() + minutes * 60 if minutes and minutes > 0 else None
    stop_event = threading.Event()
    thread = threading.Thread(
        target=_awake_loop, args=(stop_event, until),
        name="nova-keep-awake", daemon=True)
    _awake.update({"active": True, "until": until,
                   "thread": thread, "stop": stop_event, "applied": None})
    thread.start()


def _release_awake() -> None:
    """Stop keep-awake if it is on; harmless when it is already off."""
    stop_event = _awake.get("stop")
    thread = _awake.get("thread")
    if stop_event is not None:
        stop_event.set()
    if thread is not None and thread.is_alive():
        thread.join(timeout=2.0)
    _awake.update({"active": False, "until": None, "thread": None,
                   "stop": None, "applied": None})


def _awake_status() -> dict:
    """{active, remaining_seconds} — reconciles a thread that ended
    on its own (deadline reached) with the stored state."""
    thread = _awake.get("thread")
    if _awake.get("active") and thread is not None and not thread.is_alive():
        _awake.update({"active": False, "until": None,
                       "thread": None, "stop": None, "applied": None})
    remaining = None
    if _awake.get("active") and _awake.get("until") is not None:
        remaining = max(0, int(_awake["until"] - time.time()))
    return {"active": bool(_awake.get("active")), "remaining": remaining}


def keep_awake(action: str = "status", minutes: int = 0) -> str:
    """Stop this PC sleeping (and blanking its screen) for a while."""
    if action is None:
        act = "status"
    elif isinstance(action, str):
        act = action.strip().lower() or "status"
    else:
        act = ""
    if act not in ("start", "stop", "status"):
        return f"Unknown keep-awake action: '{action}'. Use one of: start, stop, status."
    if act == "start":
        if not _is_windows():
            return f"Keep-awake uses a Windows power API — {_NOT_WINDOWS}"
        from .number_parse import parse_whole_number

        mins = parse_whole_number(0 if minutes is None else minutes)
        if mins is None:
            return "Keep-awake minutes must be a whole number (0 = until you say stop)."
        if mins < 0:
            return "Keep-awake minutes can't be negative (0 = until you say stop)."
        if mins > 10080:
            return ("Keep-awake minutes are capped at 10080 (7 days); "
                    "use 0 to keep the PC awake until you say stop.")
        _engage_awake(mins)
        # The awake thread asserts immediately; give it a moment to
        # report whether Windows actually accepted the request. A
        # refused assert must never be reported as ON (audit m3).
        deadline = time.time() + 2.0
        while _awake.get("applied") is None and time.time() < deadline:
            time.sleep(0.02)
        if _awake.get("applied") is False:
            _release_awake()
            return ("Couldn't keep the PC awake — the system refused "
                    "the request (SetThreadExecutionState reported "
                    "failure), so nothing is holding this PC awake and "
                    "it will still sleep on its normal schedule.")
        if _awake.get("applied") is None:
            # B-08: the old code fell through to "Keep-awake is ON"
            # when the assert never reported at all (thread slow /
            # never started). A timed-out assert is unconfirmed,
            # never ON — release the half-started request and say so.
            _release_awake()
            return ("Couldn't confirm keep-awake engaged — the "
                    "request was sent but Windows never reported "
                    "back within 2 seconds, so nothing is holding "
                    "this PC awake as far as VYUK can tell. Try "
                    "again.")
        if mins > 0:
            return (f"Keep-awake is ON for {mins} minute(s): this PC won't sleep "
                    "or blank its screen. It lasts while VYUK is running and "
                    "ends early if you say stop.")
        return ("Keep-awake is ON until you say stop: this PC won't sleep or "
                "blank its screen. It lasts while VYUK is running.")
    if act == "stop":
        was_active = _awake_status()["active"]
        _release_awake()
        if was_active:
            return ("Keep-awake is OFF — this PC will sleep and blank its "
                    "screen on its normal schedule again.")
        return "Keep-awake wasn't on, so nothing changed."
    status = _awake_status()
    if not status["active"]:
        return ("Keep-awake is off — this PC sleeps and blanks its screen on "
                "its normal schedule.")
    if _awake.get("applied") is False:
        return ("Keep-awake was switched on, but Windows refused the "
                "request (SetThreadExecutionState reported failure), "
                "so it is NOT actually holding this PC awake — it will "
                "still sleep on its normal schedule.")
    if status["remaining"] is not None:
        return (f"Keep-awake is ON, with about {status['remaining'] // 60 + 1} "
                "minute(s) left. It lasts while VYUK is running.")
    return ("Keep-awake is ON until you say stop. "
            "It lasts while VYUK is running.")


# ---------------------------------------------------------------------------
# VIRTUAL DESKTOPS — Win+Ctrl+arrow / Win+Ctrl+D, best-effort status
# ---------------------------------------------------------------------------

_VK_LWIN = 0x5B
_VK_CONTROL = 0x11
_VK_LEFT = 0x25
_VK_RIGHT = 0x27
_VK_D = 0x44
_KEYEVENTF_KEYUP = 0x0002

_VD_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\VirtualDesktops"


def _send_desktop_chord(key_code: int) -> None:
    """Win+Ctrl+<key>: modifiers down first, released last, so the
    chord reads exactly like the physical keystrokes.

    GAPS-17: was six deprecated keybd_event calls — the last
    input dispatch outside the shared hub. Same wire events
    (down LWIN, down CTRL, down key, up key, up CTRL, up LWIN),
    same order, through the hub's _sendinput_key."""
    from .desktop.cursor_input import _sendinput_key

    _sendinput_key(_VK_LWIN)
    _sendinput_key(_VK_CONTROL)
    _sendinput_key(key_code)
    _sendinput_key(key_code, key_up=True)
    _sendinput_key(_VK_CONTROL, key_up=True)
    _sendinput_key(_VK_LWIN, key_up=True)


def _virtual_desktop_status() -> str:
    """Best-effort desktop count from the (undocumented) registry
    state; the honest fallback whenever anything can't be read."""
    fallback = ("Windows doesn't officially expose virtual-desktop state, "
                "so I can't reliably say how many desktops there are or "
                "which one is active — switching and creating with "
                "next/previous/create still work.")
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _VD_KEY) as key:
            count = 0
            index = 0
            while True:
                try:
                    _name, data, _t = winreg.EnumValue(key, index)
                except OSError:
                    break
                index += 1
                if isinstance(data, (bytes, bytearray)) and len(data) == 16:
                    count += 1
        if count == 0:
            return fallback
    except OSError:
        return fallback
    current_note = ""
    try:
        import ctypes

        session_id = ctypes.c_ulong(0)
        ctypes.windll.kernel32.ProcessIdToSessionId(
            os.getpid(), ctypes.byref(session_id))
        session_key = (
            r"Software\Microsoft\Windows\CurrentVersion\Explorer"
            rf"\SessionInfo\{session_id.value}\VirtualDesktops")
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, session_key) as key:
            data, _t = winreg.QueryValueEx(key, "CurrentVirtualDesktop")
        if isinstance(data, (bytes, bytearray)) and len(data) == 16:
            current_note = " The active desktop's id is recorded by Windows."
    except Exception:  # noqa: BLE001
        current_note = ""
    noun = "desktop" if count == 1 else "desktops"
    return (f"Windows' desktop bookkeeping shows {count} virtual {noun}."
            + current_note
            + " (This state is undocumented — treat the count as "
              "best-effort, not guaranteed.)")


def virtual_desktop(action: str) -> str:
    """Move between Windows virtual desktops, create one, or report."""
    if not _is_windows():
        return f"Virtual desktops are a Windows feature — {_NOT_WINDOWS}"
    act = (action or "").strip().lower()
    if act not in ("next", "previous", "create", "status"):
        return (f"Unknown virtual desktop action: '{action}'. "
                "Use one of: next, previous, create, status.")
    if act == "status":
        return _virtual_desktop_status()
    # Failsafe (audit M4): these chords are synthetic keystrokes, so
    # they honour the same kill-switch as every other input hand —
    # while the failsafe is tripped, ZERO key events are sent.
    from .desktop.control import _input_blocked  # Phase 3 D4a: control hub moved to core/desktop/

    blocked = _input_blocked()
    if blocked is not None:
        return blocked
    key_code, label = {
        "next": (_VK_RIGHT, "Win+Ctrl+Right — one desktop to the right"),
        "previous": (_VK_LEFT, "Win+Ctrl+Left — one desktop to the left"),
        "create": (_VK_D, "Win+Ctrl+D — a new desktop"),
    }[act]
    try:
        _send_desktop_chord(key_code)
    except Exception as e:  # noqa: BLE001
        return f"Could not send the virtual-desktop shortcut: {e}"
    return (f"Sent the {label} shortcut. Windows gives no confirmation "
            "back for desktop switches, so check the screen to see the "
            "result.")


# ---------------------------------------------------------------------------
# SETTINGS PAGES — ms-settings: URIs
# ---------------------------------------------------------------------------

_SETTINGS_PAGES = {
    "home": "ms-settings:",
    "bluetooth": "ms-settings:bluetooth",
    "wifi": "ms-settings:network-wifi",
    "network": "ms-settings:network",
    "display": "ms-settings:display",
    "sound": "ms-settings:sound",
    "apps": "ms-settings:appsfeatures",
    "personalization": "ms-settings:personalization",
    "update": "ms-settings:windowsupdate",
    "battery": "ms-settings:batterysaver",
    "storage": "ms-settings:storagesense",
    "privacy": "ms-settings:privacy",
    "accounts": "ms-settings:yourinfo",
    "time": "ms-settings:dateandtime",
    "gaming": "ms-settings:gaming-gamebar",
    "accessibility": "ms-settings:easeofaccess",
    "startup": "ms-settings:startupapps",
    "notifications": "ms-settings:notifications",
    "defaultapps": "ms-settings:defaultapps",
}


def open_settings_page(page: str = "home") -> str:
    """Open one of the Windows Settings pages."""
    if not _is_windows():
        return f"Windows Settings only exists on Windows — {_NOT_WINDOWS}"
    wanted = (page or "home").strip().lower()
    if wanted not in _SETTINGS_PAGES:
        return ("Unknown Settings page: "
                f"'{page}'. Use one of: {', '.join(sorted(_SETTINGS_PAGES))}.")
    uri = _SETTINGS_PAGES[wanted]
    try:
        os.startfile(uri)  # noqa: S606 — a fixed ms-settings: URI from the map
    except Exception as e:  # noqa: BLE001
        return f"Could not open Settings at '{uri}': {e}"
    # R1b: the page was launched; no read-back exists for whether
    # it rendered — mark it honestly unverified.
    from . import tool_outcome as _outcome  # R1b: seam wiring

    return _outcome.unverified(
        "Opened Windows Settings → %s (%s). (Launch requested — "
        "whether the page rendered was not confirmed.)"
        % (wanted, uri),
        "no read-back exists for a launched Settings page")


# ---------------------------------------------------------------------------
# CLIPBOARD — clear it via the Win32 clipboard API
# ---------------------------------------------------------------------------


def clear_clipboard():
    """Empty the clipboard so whatever was copied is gone.

    R1a (tools loopholes, seam pass 2): the result is an Outcome —
    the empty claim was already verified in-handler by counting
    the formats left (verify-after-act #38); the seam now carries
    that verdict in the audited dict instead of a bare string.
    Refusal returns stay plain strings.
    """
    from . import tool_outcome as _outcome  # R1a: seam wiring

    try:
        from .desktop.desktop_clipboard import (
            clear_clipboard_formats, clipboard_backend_active,
            clipboard_format_kinds)

        if clipboard_backend_active():
            if not clear_clipboard_formats():
                return ("Could not clear the clipboard, so its "
                        "contents are unchanged.")
            kinds = clipboard_format_kinds()
            if kinds is None:
                return _outcome.unverified(
                    "The clipboard was cleared, but it could "
                    "not be read back to confirm it stayed "
                    "empty, so check before pasting.",
                    "clipboard unreadable after the clear")
            if kinds != {"empty"}:
                return _outcome.failed(
                    "The clipboard was cleared, but content is "
                    "present again already — another app may have "
                    "re-populated it, so check before pasting.",
                    "clipboard not empty after the clear")
            return _outcome.verified(
                "Clipboard cleared \u2014 verified empty (no formats "
                "remain on it). Earlier copies already in clipboard "
                "history (Win+V) or cloud clipboard sync are not "
                "removed by clearing the current clipboard.",
                "0 clipboard formats remain")
    except Exception:
        try:
            from .desktop.desktop_clipboard import (
                clipboard_backend_active)

            if clipboard_backend_active():
                return ("Could not clear the clipboard, so its "
                        "contents may be unchanged.")
        except Exception:
            pass
    if not _is_windows():
        return f"Clearing the clipboard this way needs Windows — {_NOT_WINDOWS}"
    import ctypes

    user32 = ctypes.windll.user32
    try:
        opened = user32.OpenClipboard(None)
    except Exception:
        opened = None
    if opened is not True and not (
            isinstance(opened, int)
            and not isinstance(opened, bool) and opened != 0):
        return ("Could not open the clipboard — another app is holding it "
                "right now, so nothing was cleared. Try again in a moment.")
    try:
        emptied = user32.EmptyClipboard()
        if emptied is not True and not (
                isinstance(emptied, int)
                and not isinstance(emptied, bool) and emptied != 0):
            return "Windows refused to empty the clipboard, so its contents are unchanged."
        remaining = user32.CountClipboardFormats()
        if isinstance(remaining, bool) \
                or not isinstance(remaining, int) or remaining < 0:
            return _outcome.unverified(
                "Windows emptied the clipboard, but the formats "
                "left on it could not be counted to confirm it "
                "stayed empty.",
                "format count unreadable after the clear")
    except Exception:
        return ("Could not clear the clipboard, so its contents "
                "may be unchanged. Try again in a moment.")
    finally:
        try:
            user32.CloseClipboard()
        except Exception:
            pass
    if remaining:
        return _outcome.failed(
            f"Windows emptied the clipboard, but {remaining} "
            "format(s) are present again already — another app "
            "may have re-populated it, so check before pasting.",
            "%d format(s) present after the clear" % remaining)
    return _outcome.verified(
        "Clipboard cleared \u2014 verified empty (no formats remain "
        "on it). Earlier copies already in clipboard history "
        "(Win+V) or cloud clipboard sync are not removed by "
        "clearing the current clipboard.",
        "0 clipboard formats remain")


# ---------------------------------------------------------------------------
# TOAST NOTIFICATIONS — PowerShell + Windows.UI.Notifications
# ---------------------------------------------------------------------------


def _xml_escape(text: str) -> str:
    """Escape text for XML content — & first, or the escapes themselves
    get escaped."""
    return (text.replace("&", "&amp;")
                .replace("<", "&lt;")
                .replace(">", "&gt;")
                .replace('"', "&quot;")
                .replace("'", "&apos;"))


def _ps_single_quote(text: str) -> str:
    """Make text safe inside a single-quoted PowerShell string by
    doubling every single quote (PowerShell's only escape there)."""
    return text.replace("'", "''")


def _build_toast_command(title: str, message: str) -> str:
    """Build the PowerShell command that shows a toast. Pure function.

    Defence in depth on an injection surface: the title/message are
    XML-escaped for the toast payload FIRST, then the whole payload
    is quote-doubled for its single-quoted PowerShell string — either
    layer alone would hold; both are applied so neither has to."""
    xml = ('<toast><visual><binding template="ToastGeneric">'
           f"<text>{_xml_escape(title)}</text>"
           f"<text>{_xml_escape(message)}</text>"
           "</binding></visual></toast>")
    payload = _ps_single_quote(xml)
    return (
        "$ErrorActionPreference = 'Stop'; "
        "[Windows.UI.Notifications.ToastNotificationManager, "
        "Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null; "
        "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom, "
        "ContentType = WindowsRuntime] | Out-Null; "
        "$xml = New-Object Windows.Data.Xml.Dom.XmlDocument; "
        f"$xml.LoadXml('{payload}'); "
        "$toast = New-Object Windows.UI.Notifications.ToastNotification $xml; "
        "[Windows.UI.Notifications.ToastNotificationManager]"
        "::CreateToastNotifier('VYUK').Show($toast)")


# #28: tags are VYUK's own grouping key — WinRT toasts
# offer a script no replace-by-tag API, so a same-tag show is
# recorded here and the result says plainly that it
# supersedes the earlier one (Windows may still list both
# in the Action Center).
_ACTIVE_TAGS: dict = {}
_ACTIVE_TAGS_LOCK = threading.Lock()
_MAX_ACTIVE_TAGS = 50  # B-36: the tag store only ever grew


def _remember_tag(tag_key: str, heading: str, body: str) -> None:
    """Record a shown toast's tag, capping the store at
    _MAX_ACTIVE_TAGS entries — the old code let the module-level
    dict grow without bound, one entry per tagged notification.
    The oldest tag is dropped first (dicts keep insertion order)."""
    with _ACTIVE_TAGS_LOCK:
        earlier = _ACTIVE_TAGS.get(tag_key)
        while len(_ACTIVE_TAGS) >= _MAX_ACTIVE_TAGS and tag_key not in _ACTIVE_TAGS:
            _ACTIVE_TAGS.pop(next(iter(_ACTIVE_TAGS)))
        _ACTIVE_TAGS[tag_key] = (heading, body)
        return earlier


_MAX_TOAST_TITLE = 120
_MAX_TOAST_MESSAGE = 500
_TOAST_DEDUPE_SECONDS = 60.0
_TOAST_FLOOD_LIMIT = 6
_TOAST_FLOOD_WINDOW = 60.0
_RECENT_TOASTS: dict = {}
_RECENT_TOAST_TIMES: list = []


_TOAST_FORMAT_CHARS = frozenset(
    "\u00ad\u061c\u180e\u200b\u200c\u200d\u200e\u200f"
    "\u202a\u202b\u202c\u202d\u202e\u2060\u2066\u2067"
    "\u2068\u2069\u206a\u206b\u206c\u206d\u206e\u206f\ufeff")
_MAX_TOAST_INPUT_CHARS = 20000


def _clean_toast_text(value, limit):
    if value is None:
        return "", False
    if isinstance(value, bool) or isinstance(
            value, (list, tuple, dict, set, frozenset, bytes,
                    bytearray)):
        return "", False
    if isinstance(value, float) and (
            value != value or value in (float("inf"), float("-inf"))):
        return "", False
    if not isinstance(value, (str, int, float)):
        return "", False
    if isinstance(value, int) and abs(value) > 10 ** 18:
        return "", False
    text = value if isinstance(value, str) else str(value)
    raw_cut = len(text) > _MAX_TOAST_INPUT_CHARS
    if raw_cut:
        text = text[:_MAX_TOAST_INPUT_CHARS]
    text = "".join(ch for ch in text
                   if ch not in _TOAST_FORMAT_CHARS
                   and not 0xe0000 <= ord(ch) <= 0xe007f
                   and (ch in "\t\n\r"
                        or ord(ch) >= 0x20
                        and not 0x7f <= ord(ch) <= 0x9f))
    text = text.encode("utf-8", "replace").decode("utf-8")
    text = " ".join(text.split())
    if len(text) > limit:
        return text[:limit - 1].rstrip() + "…", True
    return text, raw_cut


def _notify_quiet_gate():
    try:
        try:
            from .w7_wiring_daily import notify_allowed
        except Exception:
            from voice_assistant.core.w7_wiring_daily import notify_allowed
        allowed, reason = notify_allowed()
    except Exception:
        return False, ("quiet hours could not be checked, so "
                       "the notification was held rather than "
                       "risk breaking them.")
    if allowed is not True:
        clean_reason = _clean_toast_text(reason, 200)[0] \
            if isinstance(reason, str) else ""
        return False, clean_reason or "quiet hours are on."
    return True, ""


def _valid_toast_now(now):
    if isinstance(now, bool) or not isinstance(
            now, (int, float)) or now != now \
            or now in (float("inf"), float("-inf")):
        return None
    try:
        return float(now)
    except (OverflowError, ValueError):
        return None


def _prune_toast_history(now):
    stale = [k for k, at in _RECENT_TOASTS.items()
             if _valid_toast_now(at) is None
             or not 0 <= now - at < _TOAST_DEDUPE_SECONDS]
    for k in stale:
        del _RECENT_TOASTS[k]
    _RECENT_TOAST_TIMES[:] = [
        at for at in _RECENT_TOAST_TIMES
        if _valid_toast_now(at) is not None
        and 0 <= now - at < _TOAST_FLOOD_WINDOW]


def _toast_flood_check(key, now):
    now = _valid_toast_now(now)
    if now is None:
        return "flood"
    with _ACTIVE_TAGS_LOCK:
        _prune_toast_history(now)
        if key in _RECENT_TOASTS:
            return "duplicate"
        if len(_RECENT_TOAST_TIMES) >= _TOAST_FLOOD_LIMIT:
            return "flood"
        return ""


def _toast_record_shown(key, now):
    now = _valid_toast_now(now)
    if now is None:
        return
    with _ACTIVE_TAGS_LOCK:
        _prune_toast_history(now)
        _RECENT_TOASTS[key] = now
        _RECENT_TOAST_TIMES.append(now)
        del _RECENT_TOAST_TIMES[:-100]
        while len(_RECENT_TOASTS) > 100:
            _RECENT_TOASTS.pop(next(iter(_RECENT_TOASTS)))


def _toast_reserve(key, now):
    now = _valid_toast_now(now)
    if now is None:
        return "flood"
    with _ACTIVE_TAGS_LOCK:
        _prune_toast_history(now)
        if key in _RECENT_TOASTS:
            return "duplicate"
        if len(_RECENT_TOAST_TIMES) >= _TOAST_FLOOD_LIMIT:
            return "flood"
        _RECENT_TOASTS[key] = now
        _RECENT_TOAST_TIMES.append(now)
        del _RECENT_TOAST_TIMES[:-100]
        while len(_RECENT_TOASTS) > 100:
            _RECENT_TOASTS.pop(next(iter(_RECENT_TOASTS)))
        return ""


def _toast_release(key, now):
    with _ACTIVE_TAGS_LOCK:
        if _RECENT_TOASTS.get(key) != now:
            return
        del _RECENT_TOASTS[key]
        if now in _RECENT_TOAST_TIMES:
            _RECENT_TOAST_TIMES.remove(now)


def notify_user(title: str, message: str, tag: str = "") -> str:
    """Show a Windows toast notification from VYUK"""
    if not _is_windows():
        return f"Toast notifications need Windows — {_NOT_WINDOWS}"
    heading, title_cut = _clean_toast_text(title, _MAX_TOAST_TITLE)
    body, body_cut = _clean_toast_text(message, _MAX_TOAST_MESSAGE)
    if not heading or not body:
        return "A notification needs both a title and a message."
    allowed, reason = _notify_quiet_gate()
    if not allowed:
        return ("The notification was held, not shown: "
                + (reason or "quiet hours are on."))
    tag_full, _tag_full_cut = _clean_toast_text(tag, _MAX_TOAST_INPUT_CHARS)
    tag_display, tag_cut = _clean_toast_text(tag, 64)
    tag_display = tag_display.lower()
    tag_key = (hashlib.sha256(
        tag_full.lower().encode("utf-8")).hexdigest()
        if tag_full else "")
    now = time.monotonic()
    flood = _toast_reserve((heading, body, tag_display, tag_key), now)
    if flood == "duplicate":
        return (f"Notification not shown again: '{heading}' was "
                "already shown in the last minute.")
    if flood == "flood":
        return ("Notification held: six notifications were already "
                "shown in the last minute, so this one was not "
                "added to the flood.")
    command = _build_toast_command(heading, body)
    rc, out, err = _run(
        ["powershell", "-NoProfile", "-Command", command], timeout=30)
    if rc != 0:
        _toast_release((heading, body, tag_display, tag_key), now)
        detail = _clean_toast_text(_tail(err or out), 400)[0]
        return ("The notification could not be shown"
                + (f": {detail}" if detail else
                   f" (PowerShell exited with code {rc})."))
    cut_note = ("Long text was shortened to fit. "
                if title_cut or body_cut else "")
    if tag_cut:
        cut_note += "The tag was shortened in this report. "
    # R1b: the toast was shown per the API; no read-back exists for
    # whether the user saw it — mark it honestly unverified.
    from . import tool_outcome as _outcome  # R1b: seam wiring

    if tag_key:
        earlier = _remember_tag(tag_key, heading, body)
        if earlier is not None:
            return _outcome.unverified(
                f"Notification shown: '{heading}' — it replaces "
                f"the earlier '{earlier[0]}' notification with "
                f"the tag '{tag_display}' (Windows may still list "
                "both in the Action Center). " + cut_note
                + "(Shown — whether you "
                "saw it was not confirmed.)",
                "no read-back exists for whether the user saw the toast")
        return _outcome.unverified(
            f"Notification shown: '{heading}' (tagged '{tag_display}'). "
            + cut_note +
            "(Shown — whether you saw it was not confirmed.)",
            "no read-back exists for whether the user saw the toast")
    return _outcome.unverified(
        f"Notification shown: '{heading}'. " + cut_note
        + "(Shown — whether you saw "
        "it was not confirmed.)",
        "no read-back exists for whether the user saw the toast")


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------


def register_all(registry) -> None:
    """Register every Desktop & Personalisation (Pack A) tool on a
    ToolRegistry-like object."""
    registry.register(
        name="set_wallpaper",
        description="Set the Windows desktop wallpaper to an image file, choosing how it fills the screen: fill (default, crops to fit), fit (whole picture, bars if needed), stretch, tile, center, or span (across monitors). The style is saved in the registry and the change is verified by reading the saved setting back. Optional monitor names ONE screen (primary, left, right, second monitor, a device name like DISPLAY2, or all) — without it the image is set on all monitors at once; with it, only that screen changes and the others are left exactly as they are. The style is global Windows state and applies to the whole desktop either way.",
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Full path of the image file, e.g. 'C:\\Users\\me\\Pictures\\beach.jpg'"},
                "style": {"type": "string", "enum": ["fill", "fit", "stretch", "tile", "center", "span"], "description": "How the picture fills the screen (default fill)"},
                "monitor": {"type": "string", "description": "Optional: which screen to change — 'primary', 'left', 'right', 'second monitor', a device name like 'DISPLAY2', or 'all'. Without it the image is set on all monitors at once."},
            },
            "required": ["path"],
        },
        handler=set_wallpaper,
    )
    registry.register(
        name="toggle_dark_mode",
        description="Switch Windows' theme between dark and light — both the system chrome and apps that follow the system setting. mode is 'dark', 'light' or 'toggle' (default: flip whichever is on now). The result is the mode read back from the registry after the change.",
        parameters={
            "type": "object",
            "properties": {
                "mode": {"type": "string", "enum": ["dark", "light", "toggle"], "description": "'dark', 'light' or 'toggle' (default toggle)"},
            },
            "required": [],
        },
        handler=toggle_dark_mode,
    )
    registry.register(
        name="keep_awake",
        description="Keep this PC awake — no sleeping and no screen blanking — while VYUK is running. action 'start' turns it on (optionally for a number of minutes, 0 = until stopped), 'stop' turns it off, 'status' (default) reports whether it's on and how long is left.",
        parameters={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["start", "stop", "status"], "description": "'start', 'stop' or 'status' (default status)"},
                "minutes": {"type": "integer", "description": "For 'start': how long to stay awake, in minutes (0 = until stopped)"},
            },
            "required": [],
        },
        handler=keep_awake,
    )
    registry.register(
        name="virtual_desktop",
        description="Work with Windows virtual desktops (Task View desktops): 'next' and 'previous' send the Win+Ctrl+arrow shortcuts, 'create' sends Win+Ctrl+D for a new desktop. Windows gives no confirmation for switches. 'status' reports the desktop count from Windows' own bookkeeping, which is undocumented and best-effort.",
        parameters={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["next", "previous", "create", "status"], "description": "'next', 'previous', 'create' or 'status'"},
            },
            "required": ["action"],
        },
        handler=virtual_desktop,
    )
    registry.register(
        name="open_settings_page",
        description="Open a Windows Settings page by name: home, bluetooth, wifi, network, display, sound, apps, personalization, update, battery, storage, privacy, accounts, time, gaming, accessibility, startup, notifications or defaultapps. It only opens the page — dedicated toggles live in tools like toggle_dark_mode and set_screen_timeout.",
        parameters={
            "type": "object",
            "properties": {
                "page": {"type": "string", "enum": ["home", "bluetooth", "wifi", "network", "display", "sound", "apps", "personalization", "update", "battery", "storage", "privacy", "accounts", "time", "gaming", "accessibility", "startup", "notifications", "defaultapps"], "description": "Which Settings page to open (default home)"},
            },
            "required": [],
        },
        handler=open_settings_page,
    )
    registry.register(
        name="clear_clipboard",
        description="Clear the clipboard, so whatever was last copied (text, image, files) is gone and pasting does nothing until something new is copied. The result verifies the clipboard is actually empty afterwards.",
        parameters={"type": "object", "properties": {}, "required": []},
        handler=clear_clipboard,
    )
    registry.register(
        name="notify_user",
        description="Show a Windows toast notification with a title and a message — for getting the user's attention when they're not looking at VYUK The result only claims the notification showed when Windows accepted it. Pass the same tag on a later call to mark the new notification as replacing the earlier one with that tag.",
        parameters={
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Notification heading, e.g. 'Download finished'"},
                "message": {"type": "string", "description": "Notification body text"},
                "tag": {"type": "string", "description": "Optional grouping tag, e.g. 'download': a later call with the same tag is reported as replacing the earlier notification"},
            },
            "required": ["title", "message"],
        },
        handler=notify_user,
    )
