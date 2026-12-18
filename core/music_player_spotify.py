from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote, quote_plus

# INTENTIONAL (music_player split B8): _local_tracks reads
# the shared audio-extension set from the evidence module;
# browser/control imports stay function-local (verbatim).
from .music_player_evidence import _AUDIO_EXTS

# ------------------------------------------------------------ rung 1
def _spotify_installed() -> bool:
    if sys.platform == "darwin":
        # macOS: the App Store / .dmg install lives in /Applications.
        return (Path("/Applications/Spotify.app").is_dir()
                or shutil.which("Spotify") is not None
                or shutil.which("spotify") is not None)
    if sys.platform != "win32":
        return False
    if shutil.which("Spotify.exe") or shutil.which("spotify"):
        return True
    candidates = [
        Path(os.environ.get("APPDATA", "")) / "Spotify" / "Spotify.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft"
        / "WindowsApps" / "Spotify.exe",
        Path(os.environ.get("ProgramFiles", "")) / "Spotify"
        / "Spotify.exe",
    ]
    return any(p.is_file() for p in candidates if str(p.parent) != ".")


def _record_music_egress(destination: str, what: str,
                         purpose: str, ok: bool) -> None:
    try:
        from . import record_family as _rf

        if _rf.tool_egress_covers(destination, what):
            return
        _rf.record_egress_quiet(
            destination, what,
            purpose=purpose + ("" if ok else
                               "; the attempt did not succeed"))
    except Exception:
        pass


def _launch_spotify(uri: str) -> bool:
    """App-protocol launch semantics (v5.46 discipline: a
    launch, not a navigation). macOS `open` handles spotify:
    URIs the same way os.startfile does on Windows."""
    search = str(uri or "").startswith("spotify:search:")
    if sys.platform == "darwin":
        try:
            proc = subprocess.run(["open", uri],
                                  capture_output=True, timeout=30)
            ok = proc.returncode == 0
        except Exception:  # noqa: BLE001
            ok = False
    else:
        try:
            os.startfile(uri)  # type: ignore[attr-defined]  # Windows
            ok = True
        except Exception:  # noqa: BLE001
            ok = False
    _record_music_egress(
        "spotify",
        "search-query" if search else "app-request",
        "to play music in the Spotify app", ok)
    return ok


def _media_play() -> None:
    try:
        from .desktop import control  # Phase 3 D4a: control hub moved to core/desktop/

        control.media_control("play_pause")
    except Exception:  # noqa: BLE001
        pass


def _stop_current_playback() -> bool:
    """Best-effort stop of whatever is playing now (the
    single-source guard, v6.2.x field fix): sends the media
    stop key, which reaches the active media session
    whatever the source (Spotify app, browser MediaSession,
    local player). Only sends when an audio session exists,
    so a quiet machine gets no stray key; never raises.
    Returns True when a stop was sent. Never kills an app
    or closes a tab — the source is stopped, not removed,
    and the new play starts afterwards."""
    try:
        from .music_player_evidence import _playback_evidence

        if not _playback_evidence():
            return False
        # Canonical seam (control_system defines
        # media_control; core.desktop.control only re-exports
        # it): read it fresh here so a test patch on the
        # defining module intercepts the call — patching the
        # re-export hub would not (dual-binding trap).
        from .desktop.control_system import media_control

        media_control("stop")
        return True
    except Exception:  # noqa: BLE001
        return False


# ------------------------------------------------------------ rung 2/3
# v5.57.1 (item 5): the YouTube Music rung used to goto the
# search page and click the first result immediately — racing
# page render, so a slow render read as a failed rung. It now
# waits, bounded, for results to render, and dismisses a
# consent/cookie dialog first when one is present. A click
# that never lands returns None (fallthrough to the next rung)
# instead of claiming an unconfirmed play on a page where
# nothing was clicked.
_YTM_RESULT_SELECTORS = (
    "ytmusic-responsive-list-item-renderer >> nth=0",
    "ytmusic-card >> nth=0",
    "ytmusic-thumbnail-renderer >> nth=0",
)
_YTM_WAIT_ATTEMPTS = 6
_YTM_WAIT_SECONDS = 1.0
# Consent buttons, privacy-first order: rejecting keeps the
# least tracking; accepting is the fallback when no Reject
# button is offered. Text-matched (markup-independent).
_YTM_CONSENT_TEXTS = ("Reject all", "Accept all")


def _ytm_dismiss_consent(browser) -> None:
    """Best-effort consent-dialog dismissal. Any outcome other
    than a click is ignored: absence is the common case, a
    no-guess multi-match answer must never block the rung, and
    a login wall is the main click's terminal to report."""
    for text in _YTM_CONSENT_TEXTS:
        try:
            clicked = browser.browser_click(text, by="text")
        except Exception:  # noqa: BLE001 — dismissal is best-effort
            return
        if isinstance(clicked, str) and clicked.startswith("Clicked"):
            return


def _ytm_play(query: str) -> str | None:
    try:
        from . import browser

        url = ("https://music.youtube.com/search?q="
               + quote_plus(query)) if query else \
            "https://music.youtube.com/"
        opened = browser.browser_control("goto", url=url)
        _record_music_egress(
            "youtube", "search-query",
            "to play music on YouTube Music in your browser",
            isinstance(opened, str) and not opened.startswith(
                ("Error", "Couldn't", "needs-user-login")))
        if not isinstance(opened, str) or \
                opened.startswith(("Error", "needs-user-login")):
            return None
        if opened.startswith("Couldn't"):
            return None
        _ytm_dismiss_consent(browser)
        landed = False
        for _attempt in range(_YTM_WAIT_ATTEMPTS):
            for selector in _YTM_RESULT_SELECTORS:
                clicked = browser.browser_click(
                    selector, by="selector")
                if isinstance(clicked, str) and \
                        clicked.startswith("needs-user-login"):
                    return clicked
                if isinstance(clicked, str) and \
                        clicked.startswith("Clicked"):
                    landed = True
                    break
            if landed:
                break
            try:
                browser.browser_control("wait",
                                        seconds=_YTM_WAIT_SECONDS)
            except Exception:
                pass
        if not landed:
            return None
        return "ytm"
    except Exception:
        return None


_SPOTIFY_WEB_WAIT_ATTEMPTS = 3
_SPOTIFY_WEB_RESULT_SELECTORS = (
    '[data-testid="tracklist-row"] >> nth=0',
    '[data-testid="card"] a >> nth=0',
)


def _spotify_web_play(query: str) -> str | None:
    try:
        from . import browser

        url = ("https://open.spotify.com/search/" + quote(query)) \
            if query else "https://open.spotify.com/"
        opened = browser.browser_control("goto", url=url)
        _record_music_egress(
            "spotify", "search-query",
            "to play music on Spotify in your browser",
            isinstance(opened, str) and not opened.startswith(
                ("Error", "Couldn't", "needs-user-login")))
        if not isinstance(opened, str) or \
                opened.startswith(("Error", "Couldn't")):
            return None
        if opened.startswith("needs-user-login"):
            return opened
        for _attempt in range(_SPOTIFY_WEB_WAIT_ATTEMPTS):
            for selector in _SPOTIFY_WEB_RESULT_SELECTORS:
                clicked = browser.browser_click(
                    selector, by="selector")
                if isinstance(clicked, str) and \
                        clicked.startswith("needs-user-login"):
                    return clicked
                if isinstance(clicked, str) and \
                        clicked.startswith("Clicked"):
                    return "spotify-web"
            try:
                browser.browser_control("wait", seconds=1.0)
            except Exception:
                pass
        return None
    except Exception:
        return None


# ------------------------------------------------------------ rung 4
_LOCAL_TRACK_CAP = 5000
_LOCAL_SCAN_CAP = 30000


def _local_tracks() -> list[Path]:
    home = Path.home()
    roots = [
        home / "Music",
        home / "OneDrive" / "Music",
        home / "Downloads",
    ]
    found: list[Path] = []
    seen_paths = set()
    seen_copies = set()
    scanned = 0
    for root in roots:
        if not root.is_dir() or root.is_symlink():
            continue
        root_found: list[Path] = []
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(
                d for d in dirnames
                if not d.startswith(".")
                and not (Path(dirpath) / d).is_symlink())
            for name in sorted(filenames):
                scanned += 1
                if scanned > _LOCAL_SCAN_CAP:
                    break
                if name.startswith("."):
                    continue
                p = Path(dirpath) / name
                if p.suffix.lower() not in _AUDIO_EXTS:
                    continue
                if p.is_symlink():
                    continue
                try:
                    size = p.stat().st_size
                except OSError:
                    continue
                if size <= 0:
                    continue
                path_key = str(p).lower()
                copy_key = (p.stem.lower(), p.suffix.lower(), size)
                if path_key in seen_paths or copy_key in seen_copies:
                    continue
                seen_paths.add(path_key)
                seen_copies.add(copy_key)
                root_found.append(p)
            if scanned > _LOCAL_SCAN_CAP:
                break
        found.extend(sorted(root_found))
        if len(found) >= _LOCAL_TRACK_CAP:
            return found[:_LOCAL_TRACK_CAP]
    return found


# T11 (field check 2026-11-17): the opener is a launcher, not the
# player — it normally exits at once (0 = handed off) or fails
# fast (non-zero = no handler; xdg-open exits 3 when no default
# audio player is registered). A launcher that execs the player
# stays alive instead, so still-running after this bounded wait
# also counts as opened. Waiting at most this long keeps a
# failing open from ever reading as a success.
_OPEN_LOCAL_WAIT_SECONDS = 2.0


def _open_local(path: Path) -> bool:
    try:
        if sys.platform == "win32":
            os.startfile(str(path))  # type: ignore[attr-defined]
            return True
        if sys.platform == "darwin":
            proc = subprocess.Popen(
                ["open", str(path)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            proc = subprocess.Popen(
                ["xdg-open", str(path)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            return proc.wait(timeout=_OPEN_LOCAL_WAIT_SECONDS) == 0
        except subprocess.TimeoutExpired:
            return True
    except Exception:  # noqa: BLE001
        return False
