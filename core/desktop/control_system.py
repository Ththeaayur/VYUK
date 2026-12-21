"""control_system concern extracted from core/control.py (refactor Phase 1 step 4). Behaviour identical; every name here stays importable from core/control."""

import ctypes
import hashlib
import math
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from .control_base import (_DATA_DIR, _is_windows, _routed_backend, _truncate, _input_blocked)


def _termination_outcome(psutil_mod, proc_labels):
    """Verify terminated processes actually exited (H16).

    proc_labels is a list of (proc, label). Returns (exited_labels,
    still_running_labels), or None when no verification seam exists
    (psutil without wait_procs AND processes without is_running) —
    callers then keep the legacy "Sent terminate" wording rather
    than claiming an exit nobody checked. Never raises."""
    procs = [p for p, _label in proc_labels]
    if not procs:
        return None
    wait_procs = getattr(psutil_mod, "wait_procs", None)
    if callable(wait_procs):
        try:
            gone, _alive = wait_procs(procs, timeout=2)
            gone_ids = {id(p) for p in gone}
            exited = [lbl for p, lbl in proc_labels if id(p) in gone_ids]
            still = [lbl for p, lbl in proc_labels if id(p) not in gone_ids]
            return exited, still
        except Exception:  # noqa: BLE001 — unverifiable via wait_procs
            return None
    try:
        if not all(hasattr(p, "is_running") for p in procs):
            return None
        import time

        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline:
            if not any(p.is_running() for p in procs):
                break
            time.sleep(0.1)
        exited = [lbl for p, lbl in proc_labels if not p.is_running()]
        still = [lbl for p, lbl in proc_labels if p.is_running()]
        return exited, still
    except Exception:  # noqa: BLE001
        return None


def close_application(name: str, confirm: bool = False) -> str:
    """Terminate processes whose name matches exactly. Requires
    confirm=true. Terminate ends the process directly; it does
    not ask the app to save, so unsaved work may be lost."""
    _backend = _routed_backend()  # v5.50 (items 41/42)
    if _backend is not None:
        return _backend.close_application(name, confirm=confirm)
    if not isinstance(name, str) or not name.strip():
        return "No application name given."
    if confirm is not True:
        return (
            f"Blocked by VYUK's trust layer: closing '{name}' needs confirmation. "
            "Say yes to confirm it in VYUK's window. Closing ends "
            "the process directly, so unsaved work in it may be "
            "lost — to let the app ask about saving first, close "
            "its window instead."
        )
    try:
        import psutil
    except ImportError:
        return "Closing applications isn't available in this build of VYUK — the process part didn't make it into the package."
    needle = str(name).strip().lower()
    # Tier 5 M3: never terminate VYUK itself. Own pid is always
    # excluded; a process whose name is VYUK's own executable
    # name (vyuk.exe / the frozen host) is excluded too — except
    # when VYUK runs under a generic interpreter host
    # (python.exe), where only the own pid is excluded, so other
    # Python processes stay closable.
    own_pid = os.getpid()
    try:
        own_name = psutil.Process(own_pid).name().lower()
    except Exception:  # noqa: BLE001 — own name unreadable: pid guard still applies
        own_name = ""
    own_exe = own_name if own_name.startswith("vyuk") else ""
    terminated = []
    terminated_procs = []  # (proc, label) — for the H16 exit check
    failures = []
    scan_errors = []
    matched = 0
    skipped_self = 0
    try:
        for proc in psutil.process_iter(["pid", "name"]):
            try:
                pname = (proc.info.get("name") or "")
                pid = proc.info.get("pid")
                # Tier 5 M3: exact name / stem only — the old
                # substring match made "close note" kill Notepad
                # AND OneNote, and "close code" kill anything
                # with "code" in its name.
                stem = pname.lower()
                if stem.endswith(".exe"):
                    stem = stem[:-4]
                if pname.lower() != needle and stem != needle:
                    continue
                if pid == own_pid or (own_exe and pname.lower() == own_exe):
                    skipped_self += 1
                    continue
                matched += 1
                label = f"{pname} (pid {proc.info.get('pid')})"
                try:
                    proc.terminate()
                except Exception as e:  # noqa: BLE001 — AccessDenied / NoSuchProcess
                    failures.append(f"{label}: {e}")
                else:
                    terminated.append(label)
                    terminated_procs.append((proc, label))
            except Exception as e:  # noqa: BLE001 — process vanished or is inaccessible
                scan_errors.append(str(e))
    except Exception as e:  # noqa: BLE001
        return f"Could not scan processes: {e}"
    if not terminated:
        if matched:
            detail = "; ".join(failures) if failures else "termination failed without a reported error"
            privilege_note = (
                " The app may be running with higher privileges than VYUK"
                if any("denied" in failure.lower() or "access" in failure.lower()
                       for failure in failures)
                else ""
            )
            return (f"{matched} running process(es) matched '{name}', but none could be closed: "
                    f"{detail}.{privilege_note}")
        if scan_errors:
            return (f"No inspectable running process matched '{name}', but "
                    f"{len(scan_errors)} process(es) could not be inspected while scanning, "
                    "so that result may be incomplete.")
        if skipped_self:
            return (f"No running process matched '{name}' — the only "
                    "match was VYUK itself, which is never closed "
                    "this way.")
        return f"No running process matched '{name}'."
    result = f"Sent terminate to {len(terminated)} process(es): " + ", ".join(terminated)
    # H16: terminate is a request — verify the exits before the
    # receipt is allowed to read as "closed".
    outcome = _termination_outcome(psutil, terminated_procs)
    if outcome is not None:
        exited, still = outcome
        if still:
            result += (" Still running after the terminate request: "
                       + ", ".join(still) + " — they did not exit.")
            if exited:
                result += f" Confirmed exited: {', '.join(exited)}."
        else:
            result += (f" Confirmed closed: all {len(terminated_procs)} "
                       "process(es) exited.")
    if skipped_self:
        result += (" (VYUK's own process matched too and was left "
                   "running.)")
    if failures:
        result += (f". {len(failures)} matched process(es) could not be closed: "
                   + "; ".join(failures))
    if scan_errors:
        result += (f". {len(scan_errors)} other process(es) could not be inspected "
                   "while scanning.")
    return result


_MEDIA_VK = {
    "play_pause": 0xB3, "play": 0xB3, "pause": 0xB3,
    "next": 0xB0, "previous": 0xB1, "prev": 0xB1, "stop": 0xB2,
}


def _active_player_count():
    try:
        from .. import skills_media

        sessions, err = skills_media._audio_sessions()
        if err or not sessions:
            return None
        count = 0
        for session in sessions:
            if getattr(session, "SimpleAudioVolume", None) is None:
                continue
            try:
                if isinstance(session.State, bool):
                    continue
                if int(session.State) != 1:
                    continue
                if isinstance(session.ProcessId, bool):
                    continue
                if int(session.ProcessId) == 0:
                    continue
            except Exception:
                continue
            count += 1
        return count
    except Exception:
        return None


def media_control(action: str) -> str:
    """Media keys: play_pause/next/previous/stop."""
    if not isinstance(action, str):
        return ("Unknown media action. Use one of: "
                "play_pause, next, previous, stop.")
    action = action.strip().lower().replace("-", "_").replace(" ", "_")
    if action == "resume":
        action = "play"
    if action not in _MEDIA_VK:
        return f"Unknown media action: '{action}'. Use one of: play_pause, next, previous, stop."
    # H12: a media key is still a dispatched hand — it stops when
    # the failsafe trips, like the other hands in this module.
    blocked = _input_blocked()
    if blocked:
        return blocked
    if not _is_windows():
        return "Media keys via virtual-key codes are only available on Windows — this system is not Windows."
    try:
        # GAPS-17: was two deprecated keybd_event calls — the last
        # input dispatch in the tree outside the shared hub. A
        # media key is a plain VK down/up, exactly what the hub's
        # _sendinput_key sends; same wire events, same failsafe
        # check above, same unverified outcome below.
        from .cursor_input import _sendinput_key

        vk = _MEDIA_VK[action]
        # Tier 5 L37(b): _sendinput_key returns False when the OS
        # did not accept the event — the old code ignored the
        # return and reported "sent" on a refused key.
        if not _sendinput_key(vk):
            return (f"Media action '{action}' was not sent — the "
                    "system refused the media key press.")
        if not _sendinput_key(vk, key_up=True):
            return (f"Media action '{action}' was only half sent — "
                    "the key-down was accepted but the key-up was "
                    "refused by the system.")
        # R1b: the key was sent; no OS read-back exists for whether
        # any app acted on it — mark it honestly unverified.
        from .. import tool_outcome as _outcome  # R1b: seam wiring

        note = ""
        if action in ("play", "pause", "play_pause"):
            note = (" Play and pause are the same toggle key, so "
                    "this pauses what is playing or resumes what "
                    "is paused.")
        players = _active_player_count()
        if players == 0:
            note += (" No app is currently playing audio, so "
                     "there may be nothing for the key to steer.")
        elif players is not None and players > 1:
            note += (f" {players} apps have active audio; Windows "
                     "routes the key to one of them, and VYUK "
                     "cannot tell which.")
        return _outcome.unverified(
            "Media action sent: %s (sent - whether any app acted on "
            "it was not confirmed.)%s" % (action, note),
            "no OS read-back exists for a sent media key")
    except Exception as e:  # noqa: BLE001
        return f"Media control failed: {e}"


def set_brightness(level: int):
    """Set screen brightness 0-100 via Windows WMI (PowerShell). Guarded elsewhere.

    H7: WmiSetBrightness reports failure through its RETURN VALUE,
    not the process exit code, and it is a known silent no-op on
    many external/DDC monitors — so the method's result is emitted
    and parsed, and the level in effect is read back via
    WmiMonitorBrightness before anything is claimed.

    D-14: the WMI attempt returns a tool_outcome Outcome (verified
    only on a matching read-back, failed when WMI or the read-back
    contradicts the claim, unverified when nothing could be read
    back) instead of a success sentence callers have to match by
    prose. Argument validation and the non-Windows refusal stay
    plain strings, like speak_text's refusals; the messages are
    unchanged, and an Outcome formats and compares as its message,
    so string-based callers keep working."""
    from .. import tool_outcome as _outcome
    from ..number_parse import parse_whole_number

    level = parse_whole_number(level)
    if level is None:
        return "Brightness level must be a whole number between 0 and 100."
    requested = level
    level = max(0, min(100, level))
    clamp_note = ""
    if level != requested:
        clamp_note = f" (asked for {requested} — clamped to {level})"
    if not _is_windows():
        return "Brightness control requires Windows (WMI monitor methods) — this system is not Windows, so brightness was not changed."
    try:
        # Tier 5 L37(d): $m may be a COLLECTION of monitor-method
        # objects on a multi-monitor machine — calling
        # WmiSetBrightness on the collection applies to the first
        # monitor only (or fails opaquely). Iterate explicitly so
        # every monitor is set and every return value is checked.
        ps_cmd = (
            "$m = @(Get-WmiObject -Namespace root/WMI -Class "
            "WmiMonitorBrightnessMethods); "
            "foreach ($mon in $m) { "
            f"$r = $mon.WmiSetBrightness(1,{level}); "
            '"RESULT=$r" } '
            "$all = @(Get-WmiObject -Namespace root/WMI -Class "
            "WmiMonitorBrightness); "
            'foreach ($one in $all) { "CURRENT=$($one.CurrentBrightness)" }'
        )
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_cmd],
            capture_output=True, text=True, timeout=15,
        )
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip()
            return _outcome.failed(
                f"Could not set brightness via WMI: {_truncate(detail, 300)}",
                "WMI call failed")
        out = proc.stdout or ""
        values = [int(v) for v in re.findall(r"RESULT=(-?[0-9]+)", out)]
        if not values:
            return _outcome.failed(
                "Could not set brightness: Windows reported no "
                "monitor brightness controls on this PC, so nothing "
                "was changed." + clamp_note,
                "no WmiMonitorBrightnessMethods instances")
        set_result = next((v for v in values if v != 0), 0)
        currents = [int(v) for v in re.findall(r"CURRENT=(-?[0-9]+)", out)]
        current = currents[0] if currents else None
        if set_result != 0:
            msg = ("Could not set brightness: WmiSetBrightness reported "
                   f"failure (returned {set_result}).")
            if current is not None:
                msg += f" The brightness currently in effect is {current}%."
            return _outcome.failed(
                msg + clamp_note,
                "WmiSetBrightness returned %s" % set_result)
        if currents:
            if len(currents) >= len(values) and all(
                    c == level for c in currents):
                return _outcome.verified(
                    f"Brightness set to {level}% - read back from "
                    f"{'the monitor' if len(currents) == 1 else 'every monitor'} "
                    f"and confirmed at {level}%.{clamp_note}",
                    "brightness reads back at %s%% on %d monitor(s)"
                    % (level, len(currents)))
            if all(c == level for c in currents):
                return _outcome.unverified(
                    f"Brightness set to {level}% (WMI reported success "
                    f"and {len(currents)} of {len(values)} monitor(s) "
                    "read back at that level; the rest could not be "
                    f"read back to confirm).{clamp_note}",
                    "partial brightness read-back")
            shown = ", ".join(f"{c}%" for c in currents)
            return _outcome.failed(
                f"Brightness was asked to be {level}% and WMI reported "
                f"success, but the monitor(s) read back {shown} - the "
                "change may not have applied (many external monitors "
                f"ignore WMI brightness).{clamp_note}",
                "read-back %s, asked %s%%" % (shown, level))
        return _outcome.unverified(
            f"Brightness set to {level}% (WMI reported success; the "
            f"level could not be read back to confirm).{clamp_note}",
            "no brightness read-back available")
    except Exception as e:  # noqa: BLE001
        return _outcome.failed(
            f"Could not set brightness: {e}", str(e))


def power_control(action: str, confirm: bool = False) -> str:
    """Power actions: shutdown/restart (require confirm=true) and sleep."""
    action = action.strip().lower() if isinstance(action, str) else ""
    if action not in ("shutdown", "restart", "sleep"):
        return f"Unknown power action: '{action}'. Use one of: shutdown, restart, sleep."
    if action in ("shutdown", "restart") and confirm is not True:
        return (
            f"Blocked by VYUK's trust layer: '{action}' needs confirmation. "
            "Say yes to confirm it in VYUK's window if you really mean it."
        )
    if action == "sleep":
        if not _is_windows():
            return "Sleep via SetSuspendState is only available on Windows — this system is not Windows."
        try:
            import ctypes

            # ForceCritical=False (v4.4): the old call forced the
            # suspend without letting applications save state, and
            # ignored the result. Check the BOOL: a refused suspend
            # must be reported as refused, never as "going to sleep".
            ok = ctypes.windll.PowrProf.SetSuspendState(False, False, False)
            if not ok:
                return "Could not put the system to sleep: the system refused the suspend request."
            return "System is going to sleep."
        except Exception as e:  # noqa: BLE001
            return f"Could not put the system to sleep: {e}"
    # shutdown / restart (confirm already checked)
    try:
        if _is_windows():
            flag = "/s" if action == "shutdown" else "/r"
            proc = subprocess.run(["shutdown", flag, "/t", "5"], capture_output=True, text=True, timeout=10)
        else:
            flag = "-h" if action == "shutdown" else "-r"
            proc = subprocess.run(["shutdown", flag, "+1"], capture_output=True, text=True, timeout=10)
        if proc.returncode != 0:
            # v4.4: a failed schedule (e.g. no privilege) was reported
            # as "scheduled" — assert only what the OS confirmed.
            detail = (proc.stderr or proc.stdout or "").strip()
            suffix = f": {detail}" if detail else ""
            return f"Could not {action}: the system command failed (exit code {proc.returncode}){suffix}"
        cancel_note = " with 'shutdown /a'" if _is_windows() else ""
        return (f"{action.capitalize()} scheduled (short delay so it "
                f"can be cancelled{cancel_note}).")
    except Exception as e:  # noqa: BLE001
        return f"Could not {action}: {e}"


def _clipboard_preview_text(text: str) -> str:
    cleaned = "".join(
        ch for ch in text
        if not (ord(ch) < 32 or 0x7F <= ord(ch) <= 0x9F
                or 0x202A <= ord(ch) <= 0x202E
                or 0x2066 <= ord(ch) <= 0x2069
                or ord(ch) in (0x200B, 0x200C, 0x200D, 0xFEFF)))
    return " ".join(cleaned.split())


def _clipboard_error_text(error) -> str:
    return _clipboard_preview_text(
        " ".join(str(error).split()))[:200]


def write_clipboard(text: str, exclude_history: bool = False) -> str:
    if text is None:
        return "Nothing to copy: no text was given."
    if not isinstance(text, str):
        return ("Nothing to copy: the text must be given as "
                "text, so your clipboard was left unchanged.")
    exclude_history = exclude_history is True
    if not text:
        return ("Nothing to copy: the text is empty, so your "
                "clipboard was left unchanged.")
    if "\x00" in text or any(
            0xD800 <= ord(ch) <= 0xDFFF for ch in text):
        return ("Nothing to copy: the text contains a NUL or "
                "broken character, which would cut the copied "
                "text short, so your clipboard was left "
                "unchanged.")
    if len(text) > 1000000:
        return (f"Nothing was copied: {len(text)} characters is "
                "over the 1000000-character clipboard cap. "
                "Copy it in smaller pieces or save it to a file.")
    collapsed = _clipboard_preview_text(text[:400])
    try:
        from ..confirm_gate import _looks_like_secret
        from ..distribution_hardening import (
            _contains_secret_shaped, _scrub_text)

        scrubbed = _scrub_text(collapsed)
        secret_shaped = bool(
            _looks_like_secret(text)) or _contains_secret_shaped(text)
        collapsed = scrubbed
    except Exception:
        secret_shaped = True
        collapsed = ""
    history_note = ""
    placed_excluded = False
    if secret_shaped or exclude_history:
        try:
            from .desktop_clipboard import (
                clipboard_backend_active,
                place_text_excluding_history)

            if _is_windows() or clipboard_backend_active():
                placed, excluded = place_text_excluding_history(text)
                if not placed:
                    return ("Could not write to the clipboard: the "
                            "text could not be placed "
                            "with clipboard-history exclusion, so "
                            "nothing was copied.")
                placed_excluded = True
                history_note = (
                    " It was kept out of clipboard history and "
                    "cloud clipboard sync." if excluded else
                    " The history-exclusion flag could not be set, "
                    "so it may be in clipboard history and cloud "
                    "clipboard sync.")
            elif exclude_history or secret_shaped:
                history_note = (
                    " Clipboard-history exclusion is not available "
                    "on this system, so it may be in clipboard "
                    "history and cloud clipboard sync.")
        except Exception as e:
            return ("Could not write to the clipboard: "
                    f"{_clipboard_error_text(e)}")
    if not placed_excluded:
        try:
            import pyperclip

            pyperclip.copy(text)
        except ImportError:
            return "Clipboard writing isn't available in this build of VYUK \u2014 the clipboard part didn't make it into the package."
        except Exception as e:
            return ("Could not write to the clipboard: "
                    f"{_clipboard_error_text(e)}")
    current = None
    read_back = False
    try:
        if placed_excluded:
            from .desktop_clipboard import read_clipboard_text_prefix

            current = read_clipboard_text_prefix(len(text) + 1)
        else:
            import pyperclip

            current = pyperclip.paste()
        read_back = isinstance(current, str)
    except Exception:
        read_back = False
    if read_back and current != text:
        return (
            "The copy did not stick: after writing, the clipboard holds "
            f"different content ({len(current)} character(s) instead of "
            f"{len(text)}) \u2014 another app may have changed it, so the "
            "text was NOT copied."
        )
    preview = collapsed[:60]
    if preview and (secret_shaped or exclude_history):
        suffix = " (preview hidden \u2014 it looks like a secret)"
    elif preview:
        tail = "\u2026" if len(collapsed) > 60 or len(text) > 400 else ""
        suffix = f": '{preview}{tail}'"
    else:
        suffix = ""
    if not read_back:
        return (f"Copied {len(text)} character(s) to the clipboard"
                f"{suffix}, but the clipboard could not be read "
                "back to confirm it stayed there."
                f"{history_note}")
    return (f"Copied {len(text)} character(s) to the clipboard"
            f"{suffix}.{history_note}")


# Tier 5 M4: extensions os.startfile() / xdg-open would EXECUTE
# rather than open — code, not a document.
_EXECUTABLE_SUFFIXES = frozenset({
    ".exe", ".bat", ".cmd", ".ps1", ".psm1", ".vbs", ".vbe", ".js",
    ".jse", ".wsf", ".wsh", ".msi", ".com", ".scr", ".lnk", ".hta",
    ".py", ".pyw", ".jar", ".reg", ".msc", ".cpl", ".msix", ".url",
    ".appref-ms", ".scf",
})


def open_path(path: str, confirm: bool = False) -> str:
    """Open a file or folder with the OS default application.

    Executable / script paths need confirm=true: os.startfile()
    RUNS code, it does not just open a document, and the old
    code ran it with no confirmation at all (unlike run_command's
    trust layer)."""
    if not path or not str(path).strip():
        return "No path given."
    target = Path(str(path)).expanduser()
    if not target.exists():
        return f"Path not found: {target}"
    judged_name = target.name.split(":", 1)[0].rstrip(". ").lower()
    judged_suffix = ("." + judged_name.rpartition(".")[2]
                     if "." in judged_name else "")
    if judged_suffix in _EXECUTABLE_SUFFIXES and confirm is not True:
        return (
            "Blocked by VYUK's trust layer: opening "
            f"'{target}' would RUN it ({judged_suffix} is executable), "
            "not just open a document. If you really mean to run it, "
            "say yes to confirm it in VYUK's window."
        )
    try:
        # R1b: the launch was requested; no read-back exists for
        # whether the app opened it — mark it honestly unverified.
        from .. import tool_outcome as _outcome  # R1b: seam wiring

        if _is_windows():
            import os

            os.startfile(str(target))  # noqa: S606 — Windows-only API
            return _outcome.unverified(
                "Opened %s. (Launch requested — whether the app "
                "opened it was not confirmed.)" % target,
                "no read-back exists for a launched file")
        opener = "open" if sys.platform == "darwin" else "xdg-open"
        if shutil.which(opener) is None:
            return f"Could not open {target}: no '{opener}' available on this system."
        subprocess.Popen([opener, str(target)])
        return _outcome.unverified(
            "Opened %s. (Launch requested — whether the app opened "
            "it was not confirmed.)" % target,
            "no read-back exists for a launched file")
    except Exception as e:  # noqa: BLE001
        return f"Could not open {target}: {e}"


def _capture_screen_bytes(include_cursor: bool = False,
                          full_screen: bool = False):
    """Return (jpeg_bytes, mime) via vision_manager, or raise."""
    from .vision import vision_manager  # Phase 3 D4c: vision now in core/desktop/; D2b interim closed

    if include_cursor or full_screen:
        return vision_manager.capture_screen(
            include_cursor=bool(include_cursor),
            full_screen=bool(full_screen))
    result = vision_manager.capture_screen()
    if isinstance(result, tuple):
        return result[0], result[1] if len(result) > 1 else "image/jpeg"
    return result, "image/jpeg"


def _capture_screen_frame(include_cursor: bool = False,
                          full_screen: bool = False):
    """(jpeg_bytes, mime, rect): rect is (x, y, width, height) in
    true virtual-desktop pixels for the frame just captured, or
    None when the capture geometry cannot be certified. The sent
    image may be downscaled and may be a crop, so its pixel size
    alone never says where a tap on it lands."""
    from .vision import vision_manager

    data, mime = _capture_screen_bytes(
        include_cursor=include_cursor, full_screen=full_screen)
    rect = None
    try:
        info = vision_manager.last_capture_info() or {}
        if info.get("cropped"):
            rect = (int(info["crop_left"]), int(info["crop_top"]),
                    int(info["crop_width"]), int(info["crop_height"]))
        else:
            width = int(info["screen_width"])
            height = int(info["screen_height"])
            bounds = info.get("virtual_bounds")
            if bounds is not None and len(bounds) == 4:
                ox, oy = int(bounds[0]), int(bounds[1])
            else:
                ox, oy = 0, 0
            rect = (ox, oy, width, height)
        if rect[2] <= 0 or rect[3] <= 0:
            rect = None
    except (KeyError, TypeError, ValueError):
        rect = None
    return data, mime, rect


def take_screenshot(save_path: str = "", delay_seconds: float = 0,
                    include_cursor: bool = False) -> str:
    """Capture the screen. Saves to save_path if given, else notes
    it was captured for viewing. delay_seconds waits first (menus
    and hover states survive); include_cursor marks the cursor's
    position with an arrow in the image."""
    _backend = _routed_backend()  # v5.50 (items 41/42)
    if _backend is not None:
        return _backend.take_screenshot(
            save_path=save_path, delay_seconds=delay_seconds,
            include_cursor=include_cursor)
    try:
        delay = max(0.0, min(float(delay_seconds or 0), 10.0))
    except (TypeError, ValueError):
        delay = 0.0
    waited = ""
    if delay > 0:
        import time as _time

        _time.sleep(delay)
        waited = f" after waiting {delay:g} second(s)"
    cursor_note = ""
    try:
        data, mime = _capture_screen_bytes(include_cursor=bool(include_cursor))
        if include_cursor:
            cursor_note = (" (the cursor's position is marked with "
                           "an arrow)")
    except Exception as e:  # noqa: BLE001
        return (
            f"Could not capture a screenshot: {e}. "
            "Screen capture needs a display — it is unavailable on a headless system."
        )
    if not data:
        return "Screenshot capture returned no data."
    if save_path:
        try:
            dest = Path(str(save_path)).expanduser()
            # Tier 5 L37(c): never silently overwrite an existing
            # file — cf. M15 download_file. The capture is kept in
            # memory; nothing is written.
            if dest.exists():
                return (f"Screenshot was captured ({len(data)} bytes) "
                        f"but NOT saved: {dest} already exists. "
                        "Choose a different save path so the "
                        "existing file is not overwritten.")
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
            return (f"Screenshot saved to {dest} ({len(data)} bytes, {mime})"
                    f"{waited}{cursor_note}.")
        except Exception as e:  # noqa: BLE001
            return f"Screenshot was captured ({len(data)} bytes) but could not be saved: {e}"
    return (f"Screenshot captured for the assistant to view "
            f"({len(data)} bytes, {mime}){waited}{cursor_note}.")


def get_active_window() -> str:
    """Title of the foreground window. Windows only, guarded elsewhere."""
    _backend = _routed_backend()  # v5.50 (items 41/42)
    if _backend is not None:
        return _backend.get_active_window()
    if not _is_windows():
        return "Active-window detection is only available on Windows — this system is not Windows."
    try:
        import ctypes

        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return "No foreground window found."
        length = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value or "(untitled window)"
        return f"Active window: {title}"
    except Exception as e:  # noqa: BLE001
        return f"Could not read the active window: {e}"


# ------------------------------------------------------------------
# Process integrity level / UIPI pre-flight (Phase 9a, plan §2c).
#
# The honest answer to "why did the game ignore me?": a game
# running as Administrator silently drops input from a
# non-elevated VYUK (User Interface Privilege Isolation), and
# nothing in the tree could even see why — no integrity reader
# existed anywhere in core/. These are the only functions that
# read an integrity level. They are pure Win32 (ctypes,
# GetTokenInformation) behind one injectable ``system`` seam,
# so the diagnosis logic is testable headless with a fake
# system and the real Win32 surface is one small class.
# ------------------------------------------------------------------

#: Mandatory integrity RIDs (Win32 TOKEN_MANDATORY_LABEL).
_INTEGRITY_RID_NAMES = {
    0x0000: "untrusted",
    0x1000: "low",
    0x2000: "medium",
    0x3000: "high",
    0x4000: "system",
}
#: High and above count as elevated (an Administrator game).
_INTEGRITY_ELEVATED_RID = 0x3000


def integrity_name(rid: int) -> str:
    """Name for a mandatory integrity RID ('medium', 'high',
    ...). An unlisted RID is named with its value, never
    forced into a known bucket."""
    try:
        rid = int(rid)
    except (TypeError, ValueError):
        return f"unknown ({rid!r})"
    return _INTEGRITY_RID_NAMES.get(rid, f"unknown (0x{rid:04x})")


class _SID_AND_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("Sid", ctypes.c_void_p),
                ("Attributes", ctypes.c_uint32)]


class _TOKEN_MANDATORY_LABEL(ctypes.Structure):
    _fields_ = [("Label", _SID_AND_ATTRIBUTES)]


class _WindowsIntegritySystem:
    """The Win32 calls behind the integrity check. One seam so
    tests can inject a fake system; constructed lazily, Windows
    only — importing this module never touches ctypes.windll.
    The integrity RID is the SID's LAST sub-authority."""

    def __init__(self):
        from ctypes import wintypes

        self._wintypes = wintypes
        self._advapi32 = ctypes.windll.advapi32
        self._kernel32 = ctypes.windll.kernel32
        advapi32 = self._advapi32
        kernel32 = self._kernel32
        kernel32.OpenProcess.argtypes = [
            wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetCurrentProcess.argtypes = []
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        advapi32.OpenProcessToken.argtypes = [
            wintypes.HANDLE, wintypes.DWORD,
            ctypes.POINTER(wintypes.HANDLE)]
        advapi32.OpenProcessToken.restype = wintypes.BOOL
        advapi32.GetTokenInformation.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID,
            wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
        advapi32.GetTokenInformation.restype = wintypes.BOOL
        advapi32.GetSidSubAuthorityCount.argtypes = [wintypes.LPVOID]
        advapi32.GetSidSubAuthorityCount.restype = ctypes.POINTER(
            wintypes.BYTE)
        advapi32.GetSidSubAuthority.argtypes = [
            wintypes.LPVOID, wintypes.DWORD]
        advapi32.GetSidSubAuthority.restype = ctypes.POINTER(
            wintypes.DWORD)

    def _error(self, what: str) -> str:
        code = ctypes.GetLastError()
        if code == 5:
            detail = "access denied"
        elif code:
            detail = f"Windows error {code}"
        else:
            detail = "no error detail reported"
        return f"{what} ({detail})"

    def current_process(self):
        # A pseudo-handle: valid for token calls, must NEVER be
        # passed to CloseHandle.
        return self._kernel32.GetCurrentProcess()

    def open_process(self, pid: int):
        handle = self._kernel32.OpenProcess(
            0x0400, False, int(pid))  # PROCESS_QUERY_INFORMATION
        if not handle:
            raise OSError(self._error(
                f"could not open process {pid}"))
        return handle

    def open_process_token(self, handle):
        token = self._wintypes.HANDLE()
        if not self._advapi32.OpenProcessToken(
                handle, 0x0008, ctypes.byref(token)):  # TOKEN_QUERY
            raise OSError(self._error(
                "could not open the process token"))
        return token.value

    def token_integrity_rid(self, token) -> int:
        advapi32 = self._advapi32
        needed = self._wintypes.DWORD(0)
        # First call: learn the buffer size (it is expected to
        # fail with ERROR_INSUFFICIENT_BUFFER).
        advapi32.GetTokenInformation(
            token, 25, None, 0, ctypes.byref(needed))
        if not needed.value:
            raise OSError(self._error(
                "could not read the process token: it has no "
                "integrity level"))
        buf = ctypes.create_string_buffer(needed.value)
        if not advapi32.GetTokenInformation(
                token, 25, buf, needed.value,
                ctypes.byref(needed)):
            raise OSError(self._error(
                "could not read the process token's integrity "
                "level"))
        label = _TOKEN_MANDATORY_LABEL.from_buffer(buf)
        sid = label.Label.Sid
        if not sid:
            raise OSError(
                "the process token has no integrity SID.")
        count_ptr = advapi32.GetSidSubAuthorityCount(sid)
        if not count_ptr:
            raise OSError(self._error(
                "could not read the integrity SID"))
        count = count_ptr.contents.value
        if count == 0:
            raise OSError(
                "the integrity SID has no sub-authorities.")
        rid_ptr = advapi32.GetSidSubAuthority(sid, count - 1)
        if not rid_ptr:
            raise OSError(self._error(
                "could not read the integrity level from the SID"))
        return int(rid_ptr.contents.value)

    def close(self, handle):
        if handle:
            self._kernel32.CloseHandle(handle)


def get_process_integrity_level(pid=None, *, system=None) -> dict:
    """A process's mandatory integrity level.

    ``pid`` None means this process. Returns ``{"ok": True,
    "pid": int, "integrity": "low"|"medium"|"high"|...,
    "rid": int, "elevated": bool}`` — or ``{"ok": False,
    "reason": str}`` when the level cannot be read (not
    Windows, no such process, access denied). Never raises.
    ``system`` is the injectable Win32 seam (tests pass a fake);
    production leaves it None.
    """
    if system is None:
        if not _is_windows():
            return {
                "ok": False,
                "reason": (
                    "process integrity levels are a Windows (UIPI) "
                    "concept — this system is not Windows, so the "
                    "level cannot be read."),
            }
        try:
            system = _WindowsIntegritySystem()
        except Exception as exc:  # noqa: BLE001 — Win32 surface
            return {"ok": False,
                    "reason": f"integrity check unavailable: {exc}"}
    if pid is None:
        import os

        pid = os.getpid()
        try:
            handle = system.current_process()
        except OSError as exc:
            return {"ok": False, "reason": str(exc)}
        close_handle = False  # a pseudo-handle: never CloseHandle
    else:
        if isinstance(pid, bool) or not isinstance(pid, int) \
                or pid < 0:
            return {"ok": False,
                    "reason": f"pid must be a non-negative integer "
                              f"(got {pid!r})."}
        try:
            handle = system.open_process(pid)
        except OSError as exc:
            return {"ok": False, "reason": str(exc)}
        close_handle = True
    token = None
    try:
        try:
            token = system.open_process_token(handle)
        except OSError as exc:
            return {"ok": False, "reason": str(exc)}
        try:
            rid = system.token_integrity_rid(token)
        except OSError as exc:
            return {"ok": False, "reason": str(exc)}
    finally:
        for owned in (token, handle if close_handle else None):
            if owned:
                try:
                    system.close(owned)
                except Exception:  # noqa: BLE001 — close is
                    pass  # best-effort; the read already happened
    rid = int(rid)
    return {"ok": True, "pid": pid,
            "integrity": integrity_name(rid), "rid": rid,
            "elevated": rid >= _INTEGRITY_ELEVATED_RID}


def diagnose_input_blocked(pid, *, system=None, own_pid=None) -> dict:
    """Will Windows UIPI silently drop VYUK's input to ``pid``?

    Returns ``{"blocked": bool, "checked": bool, "reason": str,
    "target": {...}|None, "own": {...}|None}``. ``blocked``
    is True exactly when the target runs at a HIGHER integrity
    level than VYUK — a lower-integrity process's SendInput
    never reaches a higher-integrity window, and Windows
    reports no error for it. When either level cannot be read,
    ``checked`` is False and ``blocked`` is True: fail closed
    — the session refuses to start blind rather than spend
    moves the game will silently ignore. The reason is the
    pre-flight refusal line, verbatim-ready.

    M3 (Mac catch-up): UIPI does not exist on macOS, so a
    darwin host with no injected ``system`` returns
    ``blocked=False, checked=True`` here instead of the
    unreadable-level refusal — macOS gates input per call
    through the Accessibility trust check (the backend's
    undeliverable sentence), not through process integrity
    levels, so there is no higher-integrity wall for a game to
    hide behind. Any other non-Windows host (Linux) keeps the
    fail-closed refusal below — there is no Mac input engine
    there to gate through. A test that injects a fake
    ``system`` still runs the Windows comparison below.
    """
    if system is None and not _is_windows():
        try:
            from ..platform import get_backend as _get_backend

            _darwin = _get_backend()
        except Exception:  # noqa: BLE001 — no backend: fail closed
            _darwin = None
        if _darwin is not None and getattr(
                _darwin, "name", "") == "darwin":
            return {
                "blocked": False, "checked": True,
                "reason": (
                    "process integrity levels are a Windows (UIPI) "
                    "concept — macOS has no UIPI, so no game can sit "
                    "above VYUK's integrity and silently drop its "
                    "input; input is gated per call by the macOS "
                    "Accessibility trust check instead."),
                "target": None,
                "own": None,
            }
    target = get_process_integrity_level(pid, system=system)
    own = get_process_integrity_level(own_pid, system=system)
    if not target["ok"]:
        return {
            "blocked": True, "checked": False,
            "reason": (
                "could not read the game's integrity level "
                f"({target['reason']}) — starting blind risks "
                "input the game silently ignores, so the session "
                "refuses to start."),
            "target": None,
            "own": own if own["ok"] else None,
        }
    if not own["ok"]:
        return {
            "blocked": True, "checked": False,
            "reason": (
                "could not read VYUK's own integrity level "
                f"({own['reason']}) — without it the game cannot "
                "be proven reachable, so the session refuses to "
                "start."),
            "target": target,
            "own": None,
        }
    if target["rid"] > own["rid"]:
        return {
            "blocked": True, "checked": True,
            "reason": (
                f"the game is running as Administrator "
                f"({target['integrity']} integrity) and VYUK is not "
                f"({own['integrity']}) — Windows (UIPI) silently "
                "drops input from a lower-integrity process, so "
                "the game would ignore every click and key. "
                "Restart the game without elevation, or run VYUK "
                "elevated."),
            "target": target,
            "own": own,
        }
    return {
        "blocked": False, "checked": True,
        "reason": (
            f"the game runs at {target['integrity']} integrity "
            f"and VYUK runs at {own['integrity']} — input is not "
            "blocked by UIPI."),
        "target": target,
        "own": own,
    }


OCR_UPSCALE = 2

OCR_CLICK_MIN_CONF = 30.0


_OCR_BINARISE_THRESHOLD = 160


def _capture_native_image(full_screen: bool = False,
                          allow_one_task_ask: bool = False):
    """(PIL Image, meta) at native resolution via the vision
    manager — the patchable seam for every OCR capture (tests fake
    vision.capture_native_image, never a display). NG-2: the
    one-task ask rides along only when the caller passes it (the
    voice OCR read's first attempt); the E7 fallback never asks."""
    from .vision import vision_manager  # Phase 3 D4c: vision now in core/desktop/; D2b interim closed

    # NG-2: the new keyword is passed ONLY when a voice read opts
    # in, so test fakes of the (full_screen) seam keep working.
    if allow_one_task_ask:
        return vision_manager.capture_native_image(
            full_screen=full_screen, allow_one_task_ask=True)
    return vision_manager.capture_native_image(
        full_screen=full_screen)


def _prepare_ocr_image(image):
    """(prepared_image, scale): greyscale, x2 upscale, light
    binarisation (v5.44, E2b). The returned scale is the EXACT
    factor the prepared image is larger than the native frame by
    (prepared.width / native.width), so word boxes divide back to
    native pixels with no ratio quantisation."""
    from PIL import Image

    src = image.convert("L")
    width, height = src.size
    upscaled = src.resize(
        (max(1, width * OCR_UPSCALE), max(1, height * OCR_UPSCALE)),
        Image.Resampling.LANCZOS)
    prepared = upscaled.point(
        lambda p: 255 if p >= _OCR_BINARISE_THRESHOLD else 0)
    scale = (prepared.width / width) if width else float(OCR_UPSCALE)
    return prepared, scale


def _ocr_lang_config():
    """(config, lang, note) for one OCR call, from local_assets'
    resolver (v5.44, E2c/d)."""
    from ..voice import local_assets  # Phase 3 V2: local_assets moved to core/voice/ (D2b: level .., file now in core/desktop/)

    return local_assets.ocr_tesseract_config()


#: Phase 10a (D7): in-memory OCR-result caches, keyed by
#: (language, Tesseract config, crop origin, image size/mode,
#: sha256 of the native pixels). Same pixels + same engine
#: settings -> same words, so a repeated read of an unchanged
#: screen never pays for Tesseract twice. Bounded (8 entries,
#: oldest evicted), in-memory only, dropped at session end —
#: the same lifetime rule as screen_watch's in-RAM baseline.
#: The language/config are part of the key, so a language
#: change can never serve words read under the old one.
_OCR_CACHE_MAX = 8
_OCR_WORDS_CACHE: dict = {}
_OCR_TEXT_CACHE: dict = {}


def _ocr_frame_fingerprint(image, meta, lang, config):
    """Cache key for one OCR read, or None when the image
    cannot be fingerprinted (then the read simply runs
    uncached). The sha256 is over the native pixels — a
    thumbnail hash could conflate two genuinely different
    screens, a full-pixel hash cannot."""
    try:
        digest = hashlib.sha256(image.tobytes()).hexdigest()
    except Exception:  # noqa: BLE001 — unhashable image: no cache
        return None
    try:
        origin_x = int((meta or {}).get("crop_left") or 0)
        origin_y = int((meta or {}).get("crop_top") or 0)
        size = tuple(image.size)
        mode = str(image.mode)
    except Exception:  # noqa: BLE001 — odd image: no cache
        return None
    return (lang, config, origin_x, origin_y, size, mode, digest)


def _cache_store(cache: dict, key, value):
    if key is None:
        return
    if len(cache) >= _OCR_CACHE_MAX:
        cache.pop(next(iter(cache)), None)
    cache[key] = value


def _foreground_title_for_fallback():
    """The real foreground title, or None when it cannot be
    known. Only an ``"Active window: ..."`` title counts as
    known — the headless refusal strings
    ("... only available on Windows", "Could not read ...")
    are not a window, and treating them as one would suppress
    the fallback everywhere off-Windows."""
    try:
        title = get_active_window()
    except Exception:  # noqa: BLE001 — a broken probe is unknown
        return None
    if isinstance(title, str) and title.startswith("Active window: "):
        return title
    return None


def _should_fallback(title_before, title_now) -> bool:
    """Phase 10a (D7/I8): take the E7 full-screen fallback only
    when the crop might have been the wrong window. The
    fallback is suppressed ONLY when both titles are known
    and equal — the same window was in front for both reads,
    so an empty crop means genuinely no text, not a wrong
    window. When either title is unknown, or they differ, the
    old behaviour (fall back) is kept."""
    if title_before is None or title_now is None:
        return True
    return title_before != title_now


def _ocr_image_string(image, pytesseract):
    """(text, note, cached): image_to_string over the prepared
    image with the resolved language + explicit config.
    ``cached`` is True when the text came from the D7 OCR
    cache instead of Tesseract."""
    config, lang, note = _ocr_lang_config()
    key = _ocr_frame_fingerprint(image, None, lang, config)
    if key is not None and key in _OCR_TEXT_CACHE:
        return _OCR_TEXT_CACHE[key], note, True
    prepared, _scale = _prepare_ocr_image(image)
    text = pytesseract.image_to_string(prepared, lang=lang,
                                       config=config)
    text = (text or "").strip()
    _cache_store(_OCR_TEXT_CACHE, key, text)
    return text, note, False


def _ocr_image_words(image, meta, pytesseract, Output):
    """(words, note, cached): image_to_data over the prepared
    image; each word is {text, left, top, right, bottom, width,
    height} in TRUE screen pixels — the OCR box divided by the
    exact upscale factor and offset by the capture's crop
    origin, so a box OCR found inside the foreground window
    names the screen point it is actually at. ``cached`` is
    True when the words came from the D7 OCR cache instead of
    Tesseract."""
    config, lang, note = _ocr_lang_config()
    key = _ocr_frame_fingerprint(image, meta, lang, config)
    if key is not None and key in _OCR_WORDS_CACHE:
        return [dict(w) for w in _OCR_WORDS_CACHE[key]], note, True
    prepared, scale = _prepare_ocr_image(image)
    data = pytesseract.image_to_data(
        prepared, lang=lang, config=config, output_type=Output.DICT)
    try:
        origin_x = int((meta or {}).get("crop_left") or 0)
        origin_y = int((meta or {}).get("crop_top") or 0)
    except (TypeError, ValueError, OverflowError):
        origin_x, origin_y = 0, 0
    try:
        image_w, image_h = int(image.width), int(image.height)
    except (TypeError, ValueError, OverflowError, AttributeError):
        image_w, image_h = 0, 0
    words = []
    for i, raw in enumerate(data.get("text", [])):
        word = (raw or "").strip() if isinstance(raw, str) else ""
        if not word:
            continue
        raw_conf = None
        try:
            raw_conf = data["conf"][i]
        except (TypeError, KeyError, IndexError):
            raw_conf = None
        if isinstance(raw_conf, bool):
            continue
        try:
            conf = float(raw_conf)
        except (TypeError, ValueError, OverflowError):
            continue
        if not math.isfinite(conf) or conf < 0 or conf > 100:
            continue
        try:
            left_f = float(data["left"][i]) / scale
            top_f = float(data["top"][i]) / scale
            right_f = (float(data["left"][i])
                       + float(data["width"][i])) / scale
            bottom_f = (float(data["top"][i])
                        + float(data["height"][i])) / scale
        except (TypeError, ValueError, KeyError, IndexError,
                OverflowError):
            continue
        if not all(math.isfinite(v) for v in
                   (left_f, top_f, right_f, bottom_f)):
            continue
        if right_f <= left_f or bottom_f <= top_f:
            continue
        centre_x = (left_f + right_f) / 2
        centre_y = (top_f + bottom_f) / 2
        if image_w > 0 and not 0 <= centre_x < image_w:
            continue
        if image_h > 0 and not 0 <= centre_y < image_h:
            continue
        left, top = origin_x + round(left_f), origin_y + round(top_f)
        right = origin_x + round(right_f)
        bottom = origin_y + round(bottom_f)
        if right <= left or bottom <= top:
            continue
        words.append({
            "text": word.lower(), "left": left, "top": top,
            "right": right, "bottom": bottom,
            "width": right - left, "height": bottom - top,
            "conf": conf,
        })
    _cache_store(_OCR_WORDS_CACHE, key,
                 [dict(w) for w in words])
    return words, note, False


def _ocr_captures(full_screen: bool = False):
    """Yield (image, meta) capture attempts for one OCR read: the
    requested capture first (the foreground crop by default), then
    — only when that capture WAS a crop — a full-screen capture.
    The caller takes the second attempt only when the first's OCR
    yield is empty (v5.44, E7: the fallback lives where the yield
    is known)."""
    image, meta = _capture_native_image(
        full_screen=full_screen, allow_one_task_ask=True)
    yield image, meta
    if not full_screen and (meta or {}).get("cropped"):
        # NG-2: the E7 fallback is a SECOND capture — it neither
        # reuses the grant (one grant is one capture) nor asks
        # again. A denylisted foreground still blocks it, and the
        # caller reports that honestly.
        image2, meta2 = _capture_native_image(full_screen=True)
        yield image2, meta2


def ocr_words_native(full_screen: bool = False):
    """(words, error, meta): native-resolution OCR word boxes for
    the screen (v5.44, E2e), with the E7 crop -> full-screen
    fallback when a cropped capture yields no words. `error` is
    None whenever OCR ran (words may still be [] — genuinely no
    readable words); otherwise it is the honest line to return."""
    try:
        import pytesseract
        from pytesseract import Output
    except ImportError:
        return None, ("Text reading isn't available in this build of "
                      "VYUK — the OCR part didn't make it into the "
                      "package."), None
    except Exception as e:  # noqa: BLE001
        return None, (f"OCR is unavailable on this PC: pytesseract "
                      f"could not be loaded ({e})."), None
    from ..voice import local_assets  # Phase 3 V2: local_assets moved to core/voice/ (D2b: level .., file now in core/desktop/)

    if not local_assets.configure_pytesseract(pytesseract):
        return None, local_assets.tesseract_missing_reason(), None
    # Phase 10a (D9/D7): per-stage timings travel in the
    # returned meta, and the E7 fallback is narrowed — it runs
    # only when the crop might have been the wrong window
    # (foreground title changed, or unknown).
    title_before = _foreground_title_for_fallback()
    capture_started = time.monotonic()
    try:
        attempts = _ocr_captures(full_screen=full_screen)
        image, meta = next(attempts)
    except Exception as e:  # noqa: BLE001
        return None, (f"Could not capture the screen to read its "
                      f"text: {e}. Screen capture needs a display — "
                      "it is unavailable on a headless system."), None
    capture_ms = (time.monotonic() - capture_started) * 1000.0
    ocr_ms = 0.0
    cached = False
    attempts_made = 1
    fell_back = False
    while True:
        ocr_started = time.monotonic()
        try:
            words, _note, was_cached = _ocr_image_words(
                image, meta, pytesseract, Output)
        except Exception as e:  # noqa: BLE001
            return None, f"OCR failed: {e}", meta
        ocr_ms += (time.monotonic() - ocr_started) * 1000.0
        cached = cached or was_cached
        out_meta = dict(meta or {})
        out_meta["timings"] = {
            "capture_ms": round(capture_ms, 1),
            "ocr_ms": round(ocr_ms, 1),
            "cached": cached,
            "attempts": attempts_made,
            "fell_back": fell_back,
        }
        if words or not (meta or {}).get("cropped"):
            return words, None, out_meta
        if not _should_fallback(
                title_before, _foreground_title_for_fallback()):
            return words, None, out_meta
        try:
            capture_started = time.monotonic()
            image, meta = next(attempts)
            capture_ms += (time.monotonic() - capture_started) \
                * 1000.0
        except StopIteration:
            return words, None, out_meta
        except Exception as e:  # noqa: BLE001
            return None, (f"Could not capture the screen to read its "
                          f"text: {e}. Screen capture needs a "
                          "display — it is unavailable on a headless "
                          "system."), meta
        attempts_made += 1
        fell_back = True


def ocr_screen() -> str:
    """Capture the screen and extract visible text with Tesseract OCR, if installed."""
    try:
        import pytesseract
    except ImportError:
        return "Text reading isn't available in this build of VYUK — the OCR part didn't make it into the package."
    except Exception as e:  # noqa: BLE001
        return f"Text reading couldn't start: the OCR library failed to load ({e})."
    from ..voice import local_assets  # Phase 3 V2: local_assets moved to core/voice/ (D2b: level .., file now in core/desktop/)

    if not local_assets.configure_pytesseract(pytesseract):
        return local_assets.tesseract_missing_reason()
    notes: list[str] = []
    text = ""
    fell_back = False
    # Phase 10a (D7/I8): the E7 fallback is narrowed — it runs
    # only when the crop might have been the wrong window
    # (foreground title changed, or unknown).
    title_before = _foreground_title_for_fallback()
    try:
        attempts = _ocr_captures()
        image, meta = next(attempts)
    except Exception as e:  # noqa: BLE001
        return f"Could not capture the screen for OCR: {e}"
    while True:
        try:
            text, note, _cached = _ocr_image_string(image, pytesseract)
        except Exception as e:  # noqa: BLE001
            return f"OCR failed (is the Tesseract binary installed and on PATH?): {e}"
        if note and note not in notes:
            notes.append(note)
        if text or not (meta or {}).get("cropped"):
            break
        if not _should_fallback(
                title_before, _foreground_title_for_fallback()):
            break
        # E7 fallback, at the seam where the yield is known: the
        # foreground crop read as empty, so read the whole screen.
        try:
            image, meta = next(attempts)
        except StopIteration:
            break
        except Exception as e:  # noqa: BLE001
            return f"Could not capture the screen for OCR: {e}"
        fell_back = True
    tail: list[str] = []
    if fell_back and text:
        tail.append("The focused window held no readable text, so "
                    "I read the whole screen instead.")
    tail.extend(notes)
    suffix = (" " + " ".join(tail)) if tail else ""
    if not text:
        return "OCR ran, but no readable text was found on screen." + suffix
    # v5.70 (Life Admin, LA-2): S-6 content denylist on the raw OCR
    # text — an Aadhaar/OTP match REFUSES, never redact-and-continue.
    # Fail-closed: if the check itself cannot run, OCR reports that
    # honestly instead of emitting unchecked screen text.
    try:
        from .. import capture_guard  # Phase 3 D2b: capture_guard stays flat in core/

        refusal = capture_guard.check_text(text)
    except Exception:  # noqa: BLE001 — fail-closed, see below
        refusal = "refusal-check-unavailable"
    if refusal is not None:
        if refusal == "refusal-check-unavailable":
            return ("OCR held back: the sensitive-content safety "
                    "check could not run, so no screen text is "
                    "emitted.")
        return refusal
    wrapped = _truncate(text, 1500)
    try:
        # v5.3 (H2): screen text is untrusted content — envelope
        # + injection screen, like every other external source.
        from .. import injection  # Phase 3 D2b: injection stays flat in core/

        wrapped = injection.wrap_untrusted("screen text", wrapped)
    except Exception:  # noqa: BLE001 — wrapping must never break OCR
        pass
    return "On-screen text:\n" + wrapped + suffix


def get_activity_log(lines: int = 20, contains: str = "") -> str:
    """Return the last N lines of VYUK's tool activity log,
    optionally only the lines containing a word.

    Phase 18 §1 (D-LED-5): the output ends with the privacy
    ledger — "what left my machine" in plain sentences (words,
    screenshots, mail, calendar) — so the voice question "what
    left my machine today?" is answerable through this tool,
    with no new tool and no census change. The ledger section
    respects the same `contains` filter as the log lines; when
    the chain holds no egress entries, no section is appended
    (a missing ledger is healthy, not an error to report). The
    section never raises: a broken chain leaves the log lines
    standing."""
    try:
        lines = int(lines)
    except (TypeError, ValueError):
        lines = 20
    lines = max(1, min(lines, 200))
    log_path = _DATA_DIR / "activity.log"
    if not log_path.exists():
        return "No activity logged yet — data/activity.log does not exist."
    # Tier 5 L37(a): tail-read with a 1 MiB cap instead of
    # reading the whole log into memory — an unbounded log
    # (months of tool activity) is exactly the file that grows.
    # Counts below describe the tail read, never the whole file;
    # when the file is larger than the window the reply says so.
    _LOG_TAIL_BYTES = 1024 * 1024
    try:
        size = log_path.stat().st_size
        with open(log_path, "rb") as fh:
            if size > _LOG_TAIL_BYTES:
                fh.seek(size - _LOG_TAIL_BYTES)
            raw = fh.read()
        all_lines = raw.decode("utf-8", errors="replace").splitlines()
        if size > _LOG_TAIL_BYTES and all_lines:
            all_lines = all_lines[1:]  # first line may be partial
    except Exception as e:  # noqa: BLE001
        return f"Could not read the activity log: {e}"
    if not all_lines:
        # The old empty-log answer stands; the ledger section
        # below still applies when the chain holds entries.
        empty_body = "Activity log is empty."
    else:
        empty_body = ""
    needle = str(contains or "").strip()
    if needle:
        matches = [ln for ln in all_lines
                   if needle.lower() in ln.lower()]
    else:
        matches = all_lines
    ledger_lines: list[str] = []
    try:
        from .. import record_family as _rf

        for entry in _rf.ledger_entries(limit=5):
            sentence = _rf.ledger_entry_sentence(entry)
            if not sentence:
                continue
            if needle and needle.lower() not in sentence.lower():
                continue
            ledger_lines.append(sentence)
    except Exception:  # noqa: BLE001 — a broken ledger never
        ledger_lines = []  # breaks the activity log
    if needle and not matches and not ledger_lines:
        if not all_lines:
            # The old empty-log answer stands when there is
            # nothing at all — log or ledger — to match.
            return "Activity log is empty."
        return (f"No activity log lines contain '{needle}' "
                f"(the log has {len(all_lines)} line(s)).")
    if empty_body:
        body = empty_body
    elif not needle:
        tail = all_lines[-lines:]
        body = (f"Last {len(tail)} activity log line(s):\n"
                + "\n".join(tail))
    else:
        tail = matches[-lines:]
        body = (f"Last {len(tail)} of {len(matches)} activity log "
                f"line(s) containing '{needle}':\n"
                + "\n".join(tail))
    if ledger_lines:
        body += ("\nWhat left this machine (privacy ledger):\n"
                 + "\n".join(ledger_lines))
    return body
